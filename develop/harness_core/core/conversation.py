"""模型對話的詞彙：請求、串流、組裝、失敗。

跟 :mod:`harness_core.core.message` 一樣是**中性格式**，不綁任何 provider。住在
``core`` 是因為 agent 迴圈需要這些型別來組請求、消費串流、分類失敗——但它拿服務是
靠 ``ctx.llm`` 這個 key，**不需要 import 註冊表的類別**。所以型別在 core、接縫在
``seams/llm``，依賴方向沒有反過來。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Union

from .ids import CallId
from .json_value import JsonValue
from .message import (
    AssistantMessage,
    ContentBlock,
    Message,
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolUseBlock,
)

# ── 模型可見的工具宣告 ──────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolSchema:
    """一個工具在模型眼中的樣子。

    刻意只有這三個欄位——執行函式、逾時、並行分類、UI 呈現器都是 host 端的事，
    **絕不可以流到 wire 上**。工具註冊表投影出這個型別時走白名單，不是黑名單。
    """

    name: str
    description: str
    parameters: dict[str, JsonValue]
    """JSON Schema。物件根節點。"""

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


# ── 一次模型請求 ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LlmRequest:
    """送給模型的一次完整請求。

    ``system`` 與 ``tools`` 跟 ``messages`` 一樣是**模型可見的**，所以它們也必須進
    log（``request/header`` 事件）——否則三個月後你不知道模型當時看得到哪些工具。
    """

    provider: str
    model: str
    messages: tuple[Message, ...]
    system: str | None = None
    tools: tuple[ToolSchema, ...] = ()
    max_tokens: int | None = None
    temperature: float | None = None
    parallel_tool_calls: bool = False
    reasoning: Literal["low", "medium", "high"] | None = None
    output_schema: dict[str, JsonValue] | None = None
    """要求 structured output 的 JSON Schema。"""


# ── 串流 ────────────────────────────────────────────────────────────────

FinishReason = Literal["stop", "tool-calls", "max-tokens", "content-filter", "error"]
"""模型為什麼停下來。``max-tokens`` 是被截斷，跟乾淨結束要分得出來。"""


@dataclass(frozen=True, slots=True)
class TextDelta:
    """一段文字碎片。"""

    text: str
    type: Literal["text-delta"] = "text-delta"

    def to_json(self) -> dict[str, JsonValue]:
        return {"type": "text-delta", "text": self.text}


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    """一段推理碎片。``signature`` 由部分 provider 要求原樣回傳。"""

    text: str
    signature: str | None = None
    type: Literal["thinking-delta"] = "thinking-delta"

    def to_json(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {"type": "thinking-delta", "text": self.text}
        if self.signature is not None:
            out["signature"] = self.signature
        return out


@dataclass(frozen=True, slots=True)
class ToolCallDelta:
    """一個工具呼叫的碎片。

    ``index`` 是這次回應裡第幾個工具呼叫——provider 靠它把分次送來的參數字串接回去。
    ``call_id`` 與 ``name`` 通常只出現在該工具的第一個碎片。
    """

    index: int
    arguments_delta: str = ""
    call_id: CallId | None = None
    name: str | None = None
    type: Literal["tool-call-delta"] = "tool-call-delta"

    def to_json(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {
            "type": "tool-call-delta",
            "index": self.index,
            "arguments_delta": self.arguments_delta,
        }
        if self.call_id is not None:
            out["call_id"] = str(self.call_id)
        if self.name is not None:
            out["name"] = self.name
        return out


@dataclass(frozen=True, slots=True)
class UsageChunk:
    """這次請求的 token 帳務。"""

    usage: TokenUsage
    type: Literal["usage"] = "usage"

    def to_json(self) -> dict[str, JsonValue]:
        return {"type": "usage", "usage": self.usage.to_json()}


@dataclass(frozen=True, slots=True)
class FinishChunk:
    """串流結束。"""

    reason: FinishReason
    type: Literal["finish"] = "finish"

    def to_json(self) -> dict[str, JsonValue]:
        return {"type": "finish", "reason": self.reason}


StreamChunk = Union[TextDelta, ThinkingDelta, ToolCallDelta, UsageChunk, FinishChunk]
"""串流回應的一個碎片。**可擴充**——處理時必須有 default 分支。"""


def chunk_from_json(data: dict[str, Any]) -> StreamChunk:
    """從 log 還原一個串流碎片（重播用）。

    :param data: 帶 ``type`` 判別標籤的 JSON 物件。
    :returns: 還原出的碎片。
    :raises ValueError: 標籤未知。
    """
    tag = data.get("type")
    if tag == "text-delta":
        return TextDelta(text=data["text"])
    if tag == "thinking-delta":
        return ThinkingDelta(text=data["text"], signature=data.get("signature"))
    if tag == "tool-call-delta":
        raw_id = data.get("call_id")
        return ToolCallDelta(
            index=data["index"],
            arguments_delta=data.get("arguments_delta", ""),
            call_id=CallId(raw_id) if raw_id is not None else None,
            name=data.get("name"),
        )
    if tag == "usage":
        return UsageChunk(usage=TokenUsage(**data["usage"]))
    if tag == "finish":
        return FinishChunk(reason=data["reason"])
    raise ValueError(f"未知的串流碎片型別 '{tag}'")


# ── 組裝 ────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _PendingToolCall:
    call_id: CallId | None = None
    name: str | None = None
    arguments: str = ""


class MessageAssembler:
    """把串流碎片拼成一則完整的 :class:`AssistantMessage`。

    **只在串流當下跑一次**，結果寫進 ``assistant/message`` 事件。之後永遠讀組裝好的
    結果，不重新組裝——因為組裝邏輯是程式碼、程式碼會改，現場組裝會讓三個月前的歷史
    跟著今天的程式碼一起變。已經發生的事要存成**結果**，不能存成**待計算的原料**。
    """

    __slots__ = ("_provider", "_model", "_text", "_thinking", "_calls", "_usage", "_finish")

    def __init__(self, provider: str, model: str) -> None:
        """
        :param provider: 產生這則回應的路由。
        :param model: 產生這則回應的模型。
        """
        self._provider = provider
        self._model = model
        self._text: list[str] = []
        self._thinking: list[tuple[str, str | None]] = []
        self._calls: dict[int, _PendingToolCall] = {}
        self._usage: TokenUsage | None = None
        self._finish: FinishReason | None = None

    def feed(self, chunk: StreamChunk) -> None:
        """吃進一個碎片。

        :param chunk: 剛收到的碎片。
        """
        if isinstance(chunk, TextDelta):
            self._text.append(chunk.text)
        elif isinstance(chunk, ThinkingDelta):
            self._thinking.append((chunk.text, chunk.signature))
        elif isinstance(chunk, ToolCallDelta):
            pending = self._calls.setdefault(chunk.index, _PendingToolCall())
            if chunk.call_id is not None:
                pending.call_id = chunk.call_id
            if chunk.name is not None:
                pending.name = chunk.name
            pending.arguments += chunk.arguments_delta
        elif isinstance(chunk, UsageChunk):
            self._usage = chunk.usage
        elif isinstance(chunk, FinishChunk):
            self._finish = chunk.reason
        # 可擴充的聯集：不認得的碎片型別由註冊它的插件自己處理。

    def build(self) -> AssistantMessage:
        """組出完整訊息。

        :returns: 組好的訊息。內容可能是空的（例如被 ``max-tokens`` 截斷），那仍然
            要寫進 log 來保存 usage 與路由，只是不進推導出的 history。
        """
        content: list[ContentBlock] = []
        for text, signature in self._thinking:
            content.append(ThinkingBlock(text=text, signature=signature))
        joined = "".join(self._text)
        if joined:
            content.append(TextBlock(text=joined))
        for index in sorted(self._calls):
            pending = self._calls[index]
            if pending.call_id is None or pending.name is None:
                raise LlmError(
                    "PROVIDER_ERROR",
                    f"第 {index} 個工具呼叫的碎片缺少 call_id 或 name",
                )
            content.append(
                ToolUseBlock(
                    call_id=pending.call_id,
                    name=pending.name,
                    arguments=pending.arguments,
                )
            )
        return AssistantMessage(
            content=tuple(content), provider=self._provider, model=self._model
        )

    @property
    def usage(self) -> TokenUsage | None:
        """provider 回報的 token 帳務，沒回報則為 ``None``。"""
        return self._usage

    @property
    def finish_reason(self) -> FinishReason | None:
        """串流的結束原因，沒收到 finish 碎片則為 ``None``。"""
        return self._finish


# ── 失敗 ────────────────────────────────────────────────────────────────

LlmErrorCode = Literal[
    "UNKNOWN_PROVIDER",
    "UNSUPPORTED_CAPABILITY",
    "MISSING_CREDENTIAL",
    "CONTEXT_OVERFLOW",
    "RATE_LIMIT",
    "TRANSPORT",
    "PROVIDER_ERROR",
]
"""模型請求的失敗分類。

``CONTEXT_OVERFLOW`` 是壓縮插件唯一會接手的那一種；``RATE_LIMIT`` 與 ``TRANSPORT``
通常可重試；``UNSUPPORTED_CAPABILITY`` 是設定錯誤，重試沒有意義。
"""


@dataclass(frozen=True, slots=True)
class LlmFailure:
    """一次失敗的可序列化事實，會寫進 ``turn/end``。

    存事實而不是存 exception 物件，因為 log 必須是無損 JSON。
    """

    code: LlmErrorCode | str
    message: str
    provider: str | None = None
    retryable: bool = False

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "code": self.code,
            "message": self.message,
            "provider": self.provider,
            "retryable": self.retryable,
        }


class LlmError(Exception):
    """模型請求失敗。"""

    def __init__(
        self,
        code: LlmErrorCode | str,
        message: str,
        *,
        provider: str | None = None,
        retryable: bool = False,
    ) -> None:
        """
        :param code: 失敗分類。
        :param message: 人看的說明。
        :param provider: 出問題的路由。
        :param retryable: 重試是否有意義。
        """
        super().__init__(message)
        self.failure = LlmFailure(
            code=code, message=message, provider=provider, retryable=retryable
        )

    @property
    def code(self) -> str:
        """失敗分類。"""
        return self.failure.code

    @property
    def retryable(self) -> bool:
        """重試是否有意義。"""
        return self.failure.retryable


__all__ = [
    "FinishChunk",
    "FinishReason",
    "LlmError",
    "LlmErrorCode",
    "LlmFailure",
    "LlmRequest",
    "MessageAssembler",
    "StreamChunk",
    "TextDelta",
    "ThinkingDelta",
    "ToolCallDelta",
    "ToolSchema",
    "UsageChunk",
    "chunk_from_json",
]
