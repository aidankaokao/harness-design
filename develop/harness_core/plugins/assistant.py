"""介面上那個助手的自由問答。

## ⚠️ 它**不是**一個 agent

沒有工具、沒有 session、沒有 turn/step 迴圈——就是一次請求一次回答。理由跟
`auto_title.py` 一樣：**它不該有能力做任何事**。一個能回答「怎麼刪除對話」的東西，
不需要能刪除對話。

也因此它不進 session log：那份 log 是「這場對話發生過什麼」，助手回答的是「這個應用
怎麼用」，兩件事混在一起會讓重跑（`eval/`）拿到一堆不是使用者輸入的東西。

## ⚠️ 確定性的部分優先，模型只補它答不了的

前端的 `lib/assistant.ts` 已經處理了狀態提示與寫死的說明（`product-architecture.md` §9）。
這裡只負責「那份說明裡沒有的問題」，而且**答案要限定在給它的資料裡**：

* 給它應用的現況（有沒有路由、有哪些資料來源、權限模式…）
* 給它那份說明條目
* **明講「不知道就說不知道」**——這種助手最糟的失敗是編一個步驟出來，
  而使用者會照著做

沒有路由的時候這裡根本不會被呼叫（前端會顯示確定性的引導），所以「還沒設定 LLM」
這一題永遠不需要模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..core.context import Context, Service
from ..core.conversation import LlmError, LlmRequest, TextDelta
from ..core.message import text_message

MAX_ANSWER_TOKENS = 400
"""助手的回答要短。它是一個側邊的小視窗，不是對話框。"""

MAX_QUESTION_CHARS = 500

SYSTEM = """你是 harness 這個桌面應用裡的介面助手。

規則：
- 只根據下面提供的「說明」與「現況」回答。**「現況」裡列出來的東西可以直接講**
  （例如接了哪些資料來源、開了哪些技能）。
- 兩邊都沒提到的事就說你不知道，並建議使用者直接在對話框問（那裡的模型有工具，
  可以真的去看）。**不要猜。**
- 回答**兩三句話**就好，講操作步驟時用「設定 → LLM」這種路徑寫法。
- 不要編造功能、選單或按鈕。你答錯的代價是使用者照著做卻找不到那個東西。
- 用使用者的語言回答。"""


class AssistantError(RuntimeError):
    """答不出來。"""


@dataclass(frozen=True, slots=True)
class AssistantAnswer:
    """一次回答。"""

    text: str
    model: str = ""


class Assistant(Service):
    """用**使用者已經配好的那條路由**回答關於這個應用的問題。

    ⚠️ 刻意不自己選模型：多一條路由要多一份設定、多一把金鑰、多一個「為什麼這個也要
    設定」的疑問。助手的價值不值得那些。
    """

    name = "assistant"
    inject = ("llm",)

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)

    async def ask(
        self, question: str, *, facts: str = "", help_text: str = ""
    ) -> AssistantAnswer:
        """回答一個關於這個應用的問題。

        :param question: 使用者問的。
        :param facts: 應用的現況（前端組好的，因為它本來就有那些資料）。
        :param help_text: 那份寫死的說明。
        :returns: 回答。
        :raises AssistantError: 沒有可用的路由，或模型回了空的。
        """
        text = question.strip()[:MAX_QUESTION_CHARS]
        if not text:
            raise AssistantError("問題是空的")
        provider, model = self._route()

        body = f"{SYSTEM}\n\n【說明】\n{help_text}\n\n【現況】\n{facts}\n\n【問題】\n{text}"
        request = LlmRequest(
            provider=provider,
            model=model,
            # 沒有 system、沒有工具——這一條路由在這裡是被當成純函數用的。
            messages=(text_message(body, id="assistant"),),
            max_tokens=MAX_ANSWER_TOKENS,
        )
        answer = ""
        try:
            async for chunk in self.ctx.llm.stream(request):
                if isinstance(chunk, TextDelta):
                    answer += chunk.text
        except LlmError as exc:
            raise AssistantError(f"問不到：{exc}") from None
        if not answer.strip():
            raise AssistantError("模型回了空的")
        return AssistantAnswer(text=answer.strip(), model=model)

    def _route(self) -> tuple[str, str]:
        active = self.ctx.settings.active() if self.ctx.has("settings") else None
        if active is None:
            # 前端在沒有路由時就不會走到這裡（它有確定性的引導），所以這是「設定被
            # 改掉了」的情況——講清楚，不要回一句像模型回答的話。
            raise AssistantError("還沒有設定 LLM 路由")
        return active.name, active.model


def facts_of(ctx: Context) -> str:
    """把應用的現況攤成幾行字給助手看。

    **只放狀態，不放內容。** 對話的內容是使用者的資料，助手沒有理由看到它——而且那會
    讓一個「介面說明」的請求悄悄變成一次資料外送。

    :param ctx: 根 context。
    :returns: 幾行純文字。
    """
    lines: list[str] = []
    if ctx.has("settings"):
        active = ctx.settings.active()
        lines.append(f"使用中的 LLM 路由：{active.name}/{active.model}" if active else "還沒有 LLM 路由")
        sources = ctx.settings.datasources()
        lines.append(
            "已接的資料來源：" + "、".join(f"{one.name}（{one.kind}）" for one in sources)
            if sources
            else "還沒有接任何資料來源"
        )
        enabled = sorted(ctx.settings.enabled_skills())
        lines.append("開著的技能：" + "、".join(enabled) if enabled else "技能全部關著")
    if ctx.has("tools"):
        lines.append("模型可用的工具：" + "、".join(sorted(t.name for t in ctx.tools.schemas())))
    if ctx.has("sandbox"):
        lines.append(f"bash 的沙箱：{ctx.sandbox.description}")
    else:
        lines.append("bash 沒有沙箱（只有工作區邊界）")
    if ctx.has("world"):
        lines.append(f"工作區：{ctx.world.workspace_root}")
    return "\n".join(f"- {line}" for line in lines)


def help_text(entries: Sequence[dict[str, str]]) -> str:
    """把說明條目攤成純文字。

    :param entries: ``[{'question': ..., 'answer': ...}]``（前端送過來的那一份）。
    :returns: 給模型看的文字。
    """
    return "\n\n".join(
        f"Q: {one.get('question', '')}\nA: {one.get('answer', '')}" for one in entries
    )


__all__ = [
    "MAX_ANSWER_TOKENS",
    "Assistant",
    "AssistantAnswer",
    "AssistantError",
    "facts_of",
    "help_text",
]
