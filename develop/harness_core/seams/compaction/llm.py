"""[Service Provider] 用模型摘要一段對話。

跟 ``plugins/auto_title.py`` 同一個手法：**直接呼叫 ``ctx.llm``，不開 turn、不開
step、不給工具。** 摘要是「關於這段對話」的事，不是「這段對話裡發生的事」——讓它變成
一個 step 會污染 turn/step 的帳，而那份帳正是壓縮自己切邊界的依據。

⚠️ 跟命名不同的是**失敗不能吞掉**。沒有名字只是不方便；摘要失敗卻當作成功，會把一整段
歷史換成一則沒有內容的訊息——那是不可逆的資訊損失（對模型而言；log 裡原文還在）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ...core.context import Context, plugin
from ...core.conversation import LlmRequest, TextDelta
from ...core.message import Message, text_message
from .types import CompactionError, Compactor

PROMPT = """以上是一段還在進行中的對話的前半部。請寫一份**交接摘要**，讓接手的人不必
讀原文就能接著做下去。

必須保留：
- 使用者原本要達成什麼（用他自己的說法，不要改寫成你的理解）
- 已經確定的事實與數字（檔名、路徑、參數、查到的結果）
- 已經做過什麼、結果是什麼（成功與失敗都要）
- 還沒做完的事，以及下一步原本打算怎麼做
- 使用者明確表示過的偏好與否決

可以丟掉：
- 寒暄、確認、重複的內容
- 工具輸出的原文（留結論就好）
- 你自己的推理過程

用條列，不要開場白，不要說「這段對話」。直接寫內容。用對話中使用的語言。"""

MAX_SUMMARY_TOKENS = 2000
"""摘要本身的上限。

摘要如果跟原文一樣長就沒有壓縮到——而且它會**永久**留在 surface 上，比原文更貴。
"""


@dataclass(frozen=True, slots=True)
class LlmCompactionConfig:
    """摘要要用哪個模型。"""

    provider: str | None = None
    """留空就用發起的 agent 那條路由。

    指定一條便宜的模型很誘人，但摘要品質直接決定壓縮後對話還能不能繼續——這裡省下來
    的錢會在「模型忘記使用者要什麼」的時候加倍付回去。
    """
    model: str | None = None
    max_tokens: int = MAX_SUMMARY_TOKENS


class LlmCompactor(Compactor):
    """叫模型寫一份交接摘要。"""

    def __init__(self, ctx: Context, settings: LlmCompactionConfig) -> None:
        self._ctx = ctx
        self._settings = settings

    async def summarize(self, messages: Sequence[Message], *, agent: Any = None) -> str:
        if not messages:
            raise CompactionError("沒有訊息可以摘要")
        provider, model = self._route(agent)
        if not provider or not model:
            raise CompactionError("沒有可用的 LLM 路由，無法摘要")

        request = LlmRequest(
            provider=provider,
            model=model,
            messages=(*messages, text_message(PROMPT, id="compaction-prompt")),
            # 沒有 system、沒有工具——摘要不需要人格，也不該有能力。
            max_tokens=self._settings.max_tokens,
        )
        text = ""
        async for chunk in self._ctx.llm.stream(request):
            if isinstance(chunk, TextDelta):
                text += chunk.text
        summary = text.strip()
        if not summary:
            # 空摘要看起來像成功，但它會把一整段歷史換成一則沒有內容的訊息。
            raise CompactionError("模型回了空的摘要")
        return summary

    def _route(self, agent: Any) -> tuple[str, str]:
        options = getattr(agent, "options", None)
        provider = self._settings.provider or getattr(options, "provider", "")
        model = self._settings.model or getattr(options, "model", "")
        return provider or "", model or ""


@plugin("llm")
def llm_compaction_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`LlmCompactor` 發布到 ``ctx.compaction``。

    :param ctx: 這個插件的 context。
    :param config: :class:`LlmCompactionConfig`。
    """
    settings = config if isinstance(config, LlmCompactionConfig) else _coerce(config)
    ctx.provide("compaction", LlmCompactor(ctx, settings))


def _coerce(config: Any) -> LlmCompactionConfig:
    settings = config or {}
    return LlmCompactionConfig(
        provider=settings.get("provider"),
        model=settings.get("model"),
        max_tokens=int(settings.get("max_tokens", MAX_SUMMARY_TOKENS)),
    )


__all__ = [
    "MAX_SUMMARY_TOKENS",
    "PROMPT",
    "LlmCompactionConfig",
    "LlmCompactor",
    "llm_compaction_plugin",
]
