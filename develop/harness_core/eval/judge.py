"""LLM 評審：回答這個回答**對不對**。

比對（`compare.py`）只做篩選——它答得了「工具序列變了嗎」，答不了「這個數字算錯了
嗎」。實測就卡在這裡：同一題跑五次，五次的工具路徑幾乎一樣，**錯的是算術與回答完整
性**（`rerun-design.md` §13）。那個維度只能由一個會讀中文的東西來判。

## ⚠️ 判準必須是人寫的

這是整個檔案最重要的一件事。**模型不知道 4.37% 是對的**——沒有判準的話，它會很有說服
力地說「這個回答結構清晰、資料完整」，然後給一個看起來很專業的通過。

所以評審有兩種模式，強度差很多：

| 模式 | 需要什麼 | 答得了什麼 |
|---|---|---|
| **對判準評分**（`--rubric`） | 人寫的期望要點 | 「這次**對不對**」——真正的成功率 |
| **兩份並排比較** | 什麼都不用 | 「新版本有沒有比較差」——退步偵測 |

沒有判準時**不要假裝在量正確率**。所以並排模式的輸出是 `better/same/worse`，不是
`pass/fail`——兩個看起來都很好的錯答案，並排比較會回 `same`。

## ⚠️ 評審自己也會出錯

它是同一種東西做的。三個防線：

1. **一次只評一個 turn**——把整場丟進去，評審自己的注意力會散掉，而且它會開始評「整體
   體驗」而不是這一題。
2. **輸出結構化 + 剖析失敗就大聲失敗**——一個「大概算通過吧」的自然語言回覆，會被
   當成通過。
3. **理由是必填的**，而且會印出來給人看。評審講不出理由的通過，跟沒評一樣。

`--repeat N` 配上判準之後，才會出現那個原本想要的數字：**十次裡有幾次答對**。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from ..core.conversation import LlmRequest, TextDelta
from ..core.message import text_message

MAX_JUDGE_TOKENS = 600
"""評審只要回一個判定加一段理由。給太多額度它會開始寫作文。"""

MAX_REPLY_CHARS = 6000
"""送去評的回答上限。太長的回答本身就是問題，但那要由判準去講，不是把評審撐爆。"""


class JudgeError(RuntimeError):
    """評不了，或評審回了讀不懂的東西。"""


@dataclass(frozen=True, slots=True)
class Rubric:
    """一個 turn 的判準。**人寫的**。"""

    turn: int
    expect: str
    """要點，白話寫就好：「整月不良率 4.37%（405/9266），要附母數，要指出 8/8 與 8/10 異常」。"""


@dataclass(frozen=True, slots=True)
class Verdict:
    """評審對一個回答的判定。"""

    passed: bool
    reason: str
    missing: tuple[str, ...] = ()
    """判準裡沒被滿足的要點。**這一欄是修東西的人真正要看的**。"""


PROMPT = """你是一位嚴格的評審。判斷「實際回答」有沒有滿足「判準」。

規則：
- 只看判準列出的要點，不要因為回答寫得漂亮就給過。
- 數字算錯就是不通過，即使方法對。
- 判準要求的東西沒出現（例如沒給母數、沒回答被問的那個數字）就是不通過。
- 判準沒提到的東西不要扣分。

只回一個 JSON 物件，不要有其他文字：
{"passed": true 或 false, "missing": ["沒滿足的要點"], "reason": "一句話說明"}"""

COMPARE_PROMPT = """你是一位嚴格的評審。同一個問題有兩個回答，判斷「新的」比「舊的」好、
差不多、還是更差。

規則：
- 只比對這個問題該有的答案，不要偏好比較長或比較有結構的那個。
- 兩個都答錯就是「差不多」——你的工作是比較，不是挑一個比較好看的錯答案。

只回一個 JSON 物件，不要有其他文字：
{"verdict": "better" 或 "same" 或 "worse", "reason": "一句話說明"}"""


class Judge:
    """拿一條 LLM 路由當評審。"""

    def __init__(
        self,
        ctx: Any,
        *,
        provider: str = "",
        model: str = "",
        max_tokens: int = MAX_JUDGE_TOKENS,
    ) -> None:
        """
        :param ctx: 已組好的 harness context（要有 ``ctx.llm``）。
        :param provider: 評審用哪條路由；留空用設定裡「使用中」的那條。
        :param model: 評審用哪個模型。

        ⚠️ **可以跟被評的模型不同，而且通常應該不同。** 同一個模型評自己的回答會偏
        向自己的寫法；更重要的是，被評的模型答錯的原因（例如加總加錯），評審是同一個
        模型的話很可能會照著錯一次。
        """
        self._ctx = ctx
        self._provider = provider
        self._model = model
        self._max_tokens = max_tokens

    async def grade(self, prompt: str, reply: str, expect: str) -> Verdict:
        """照判準評一個回答。

        :param prompt: 使用者當初問了什麼。
        :param reply: 這次的回答。
        :param expect: 判準（人寫的）。
        :returns: 判定。
        :raises JudgeError: 沒有路由、或評審回了讀不懂的東西。
        """
        payload = await self._ask(
            PROMPT,
            f"【問題】\n{prompt}\n\n【判準】\n{expect}\n\n【實際回答】\n{_clip(reply)}",
        )
        if "passed" not in payload:
            raise JudgeError(f"評審沒有給 passed：{payload}")
        reason = str(payload.get("reason") or "").strip()
        if not reason:
            # 講不出理由的通過，跟沒評一樣。
            raise JudgeError("評審沒有給理由")
        return Verdict(
            passed=bool(payload["passed"]),
            reason=reason,
            missing=tuple(str(x) for x in (payload.get("missing") or [])),
        )

    async def compare(self, prompt: str, before: str, after: str) -> tuple[str, str]:
        """並排比較兩個回答。

        :param prompt: 使用者當初問了什麼。
        :param before: 原始那場的回答。
        :param after: 這次的回答。
        :returns: ``(better|same|worse, 理由)``。
        :raises JudgeError: 沒有路由、或評審回了讀不懂的東西。
        """
        payload = await self._ask(
            COMPARE_PROMPT,
            f"【問題】\n{prompt}\n\n【舊的回答】\n{_clip(before)}\n\n"
            f"【新的回答】\n{_clip(after)}",
        )
        verdict = str(payload.get("verdict") or "").lower()
        if verdict not in ("better", "same", "worse"):
            raise JudgeError(f"評審給了看不懂的判定：{payload}")
        return verdict, str(payload.get("reason") or "").strip()

    # ── 內部 ────────────────────────────────────────────────────────────

    async def _ask(self, instruction: str, body: str) -> dict[str, Any]:
        provider, model = self._route()
        request = LlmRequest(
            provider=provider,
            model=model,
            # 指示放在使用者訊息裡而不是 system：評審沒有人格，也不需要 system prompt
            # ——這條路由是拿來當一個純函數用的。
            messages=(text_message(f"{instruction}\n\n{body}", id="judge"),),
            max_tokens=self._max_tokens,
        )
        text = ""
        async for chunk in self._ctx.llm.stream(request):
            if isinstance(chunk, TextDelta):
                text += chunk.text
        return _parse(text)

    def _route(self) -> tuple[str, str]:
        provider, model = self._provider, self._model
        if not (provider and model) and self._ctx.has("settings"):
            active = self._ctx.settings.active()
            if active:
                provider = provider or active.name
                model = model or active.model
        if not provider or not model:
            raise JudgeError("沒有可用的 LLM 路由，無法評審")
        return provider, model


def _parse(text: str) -> dict[str, Any]:
    """把評審的回覆讀成 JSON。

    ⚠️ **讀不出來就大聲失敗**，不要退回「看看有沒有出現『通過』兩個字」那種猜法——
    猜錯的方向永遠是把不通過猜成通過（因為理由裡一定會提到判準的字眼）。
    """
    stripped = text.strip()
    # 模型很愛包一層 ```json，這是唯一一種允許的容錯：它不影響語意。
    fenced = re.search(r"```(?:json)?\s*(.+?)\s*```", stripped, re.DOTALL)
    if fenced:
        stripped = fenced.group(1).strip()
    if not stripped:
        raise JudgeError("評審回了空的")
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise JudgeError(f"評審回的不是 JSON：{_clip(stripped, 200)}") from exc
    if not isinstance(payload, dict):
        raise JudgeError(f"評審回的不是物件：{_clip(stripped, 200)}")
    return payload


def load_rubrics(path: str | Path) -> dict[int, str]:
    """讀一份判準檔（JSON 陣列）。

    格式刻意很笨，因為**這份是人手寫的**::

        [
          {"turn": 1, "expect": "整月不良率 4.37%（405/9266），要附母數"},
          {"turn": 2, "expect": "要指出 8/8 與 8/10 是異常日"}
        ]

    :param path: 檔案路徑。
    :returns: ``{turn 編號: 判準}``。
    :raises JudgeError: 檔案讀不到、格式不對、或同一個 turn 寫了兩次（**大聲失敗**
        ——靜默取後面那筆的話，前面那條判準會安靜地不生效）。
    """
    file = Path(path)
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except OSError as exc:
        raise JudgeError(f"讀不到判準檔 {file}：{exc}") from None
    except json.JSONDecodeError as exc:
        raise JudgeError(f"判準檔 {file} 不是合法的 JSON：{exc}") from None
    if not isinstance(raw, list):
        raise JudgeError("判準檔的最外層要是一個陣列")

    out: dict[int, str] = {}
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict) or "turn" not in entry or "expect" not in entry:
            raise JudgeError(f"判準檔第 {index} 筆要有 turn 與 expect")
        turn = int(entry["turn"])
        if turn in out:
            raise JudgeError(f"判準檔裡 turn {turn} 出現了兩次")
        expect = str(entry["expect"]).strip()
        if not expect:
            raise JudgeError(f"turn {turn} 的判準是空的")
        out[turn] = expect
    if not out:
        raise JudgeError("判準檔是空的")
    return out


def rubrics_for(rubrics: dict[int, str], turns: Sequence[int]) -> dict[int, str]:
    """確認判準對得上實際的 turn。

    :param rubrics: 讀進來的判準。
    :param turns: 這場實際有的 turn 編號。
    :returns: 原樣的判準。
    :raises JudgeError: 判準指到不存在的 turn——**那表示判準檔跟 session 對不上**，
        而它的症狀會是「有幾題永遠沒被評到」，安靜到不會有人發現。
    """
    unknown = sorted(set(rubrics) - set(turns))
    if unknown:
        raise JudgeError(f"判準指到不存在的 turn：{unknown}（這場只有 {list(turns)}）")
    return rubrics


def _clip(text: str, limit: int = MAX_REPLY_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


__all__ = [
    "MAX_JUDGE_TOKENS",
    "Judge",
    "JudgeError",
    "Rubric",
    "Verdict",
    "load_rubrics",
    "rubrics_for",
]
