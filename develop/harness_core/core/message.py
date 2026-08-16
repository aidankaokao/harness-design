"""對話詞彙：Message、ContentBlock、TokenUsage。

**這是中性格式，不是任何 provider 的格式。** session log 只存這個；每個 LLM
adapter 負責跟自家 wire 格式雙向翻譯。所以同一段歷史可以送給任何 provider——
換模型不用轉換已經寫在磁碟上的歷史。

住在 ``core`` 而不是 ``seams/llm`` 是因為 ``core/session`` 需要它，而 core 不能
往下游 import。``seams/llm`` 擁有的是**接縫**（adapter 介面、能力宣告、串流），
不是詞彙。

``content`` 是**區塊列表**而不是字串，因為一則 assistant 訊息可以同時有思考、
文字、與多個工具呼叫。用字串就得另開欄位——那正是各家 provider 格式互不相容的
根源。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal, Union

from .ids import CallId, MessageId
from .json_value import JsonValue

# ── Content blocks ──────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TextBlock:
    """模型可見的純文字。"""

    text: str
    type: Literal["text"] = "text"

    def to_json(self) -> dict[str, JsonValue]:
        return {"type": "text", "text": self.text}


@dataclass(frozen=True, slots=True)
class ThinkingBlock:
    """模型的推理過程。部分 provider 要求原樣回傳 ``signature`` 才承認它。"""

    text: str
    signature: str | None = None
    type: Literal["thinking"] = "thinking"

    def to_json(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {"type": "thinking", "text": self.text}
        if self.signature is not None:
            out["signature"] = self.signature
        return out


@dataclass(frozen=True, slots=True)
class ToolUseBlock:
    """模型要求呼叫一個工具。

    ``arguments`` 是**未解析的 JSON 字串**，就是模型產生的樣子。不在這裡解析，是
    因為 log、稽核、UI 與實際執行必須看到同一份參數（見工具管線的「參數不可改寫」）。
    """

    call_id: CallId
    name: str
    arguments: str
    type: Literal["tool-use"] = "tool-use"

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "type": "tool-use",
            "call_id": str(self.call_id),
            "name": self.name,
            "arguments": self.arguments,
        }


@dataclass(frozen=True, slots=True)
class ToolResultBlock:
    """一次工具呼叫的模型可見結果。``call_id`` 把它跟 :class:`ToolUseBlock` 配對。"""

    call_id: CallId
    content: tuple["ContentBlock", ...]
    is_error: bool = False
    type: Literal["tool-result"] = "tool-result"

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "type": "tool-result",
            "call_id": str(self.call_id),
            "content": [b.to_json() for b in self.content],
            "is_error": self.is_error,
        }


ContentBlock = Union[TextBlock, ThinkingBlock, ToolUseBlock, ToolResultBlock]
"""模型可見內容的一個單元。**可擴充**——見 :func:`register_content_block`。"""


# ── 可擴充的區塊註冊表 ──────────────────────────────────────────────────

_BLOCK_DECODERS: dict[str, Callable[[dict[str, Any]], ContentBlock]] = {}


def register_content_block(
    tag: str, decoder: Callable[[dict[str, Any]], ContentBlock]
) -> None:
    """讓插件加入自己的 content block 型別。

    這是 TypeScript declaration merging 在 Python 的對應物：核心宣告基本型別，
    插件往同一個註冊表加東西，不必改核心。

    :param tag: 判別標籤，會存進 JSON 的 ``type`` 欄位。
    :param decoder: 從 JSON dict 建出區塊。
    :raises ValueError: 這個標籤已經被別的解碼器佔用。
    """
    existing = _BLOCK_DECODERS.get(tag)
    if existing is not None and existing is not decoder:
        raise ValueError(f"content block 標籤 '{tag}' 已經註冊過了")
    _BLOCK_DECODERS[tag] = decoder


def block_from_json(data: dict[str, Any]) -> ContentBlock:
    """從 JSON 還原一個 content block。

    :param data: 帶 ``type`` 判別標籤的 JSON 物件。
    :returns: 還原出的區塊。
    :raises ValueError: 標籤未知——**大聲失敗**，因為靜默丟棄一個區塊會改變模型
        看到的內容，而那是 log 必須能重建的東西。
    """
    tag = data.get("type")
    decoder = _BLOCK_DECODERS.get(tag) if isinstance(tag, str) else None
    if decoder is None:
        raise ValueError(f"未知的 content block 型別 '{tag}'")
    return decoder(data)


def _decode_text(d: dict[str, Any]) -> ContentBlock:
    return TextBlock(text=d["text"])


def _decode_thinking(d: dict[str, Any]) -> ContentBlock:
    return ThinkingBlock(text=d["text"], signature=d.get("signature"))


def _decode_tool_use(d: dict[str, Any]) -> ContentBlock:
    return ToolUseBlock(
        call_id=CallId(d["call_id"]), name=d["name"], arguments=d["arguments"]
    )


def _decode_tool_result(d: dict[str, Any]) -> ContentBlock:
    return ToolResultBlock(
        call_id=CallId(d["call_id"]),
        content=tuple(block_from_json(b) for b in d["content"]),
        is_error=bool(d.get("is_error", False)),
    )


register_content_block("text", _decode_text)
register_content_block("thinking", _decode_thinking)
register_content_block("tool-use", _decode_tool_use)
register_content_block("tool-result", _decode_tool_result)


# ── 訊息 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MessageSource:
    """一則 user-role 訊息是誰產生的。

    人類輸入、注入的 context、steering、goal 續行**投影方式完全相同**，靠這個欄位
    區分。``data`` 讓產生者掛自己的額外資料。
    """

    kind: str
    data: JsonValue = None

    def to_json(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {"kind": self.kind}
        if self.data is not None:
            out["data"] = self.data
        return out


USER_SOURCE = MessageSource("user")
"""人類直接輸入。"""


@dataclass(frozen=True, slots=True)
class UserMessage:
    """一則 user-role 訊息，帶身分與來源。"""

    id: MessageId
    content: tuple[ContentBlock, ...]
    source: MessageSource = USER_SOURCE
    role: Literal["user"] = "user"

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "role": "user",
            "id": str(self.id),
            "content": [b.to_json() for b in self.content],
            "source": self.source.to_json(),
        }

    @property
    def text(self) -> str:
        """把所有文字區塊串起來，方便 log 與測試閱讀。"""
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))


@dataclass(frozen=True, slots=True)
class AssistantMessage:
    """一則 assistant-role 訊息，帶產生它的路由。

    ``provider`` / ``model`` 一起存下來，因為同一個 session 可能中途換路由，而歷史
    必須記得每一則是誰產生的。
    """

    content: tuple[ContentBlock, ...]
    provider: str
    model: str
    role: Literal["assistant"] = "assistant"

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "role": "assistant",
            "content": [b.to_json() for b in self.content],
            "provider": self.provider,
            "model": self.model,
        }

    @property
    def text(self) -> str:
        """把所有文字區塊串起來。"""
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))


Message = Union[UserMessage, AssistantMessage]
"""模型看得到的一則訊息。用 ``role`` 判別。"""


def message_from_json(data: dict[str, Any]) -> Message:
    """從 JSON 還原一則訊息。

    :param data: 帶 ``role`` 判別標籤的 JSON 物件。
    :returns: 還原出的訊息。
    :raises ValueError: ``role`` 未知。
    """
    role = data.get("role")
    content = tuple(block_from_json(b) for b in data.get("content", ()))
    if role == "user":
        raw_source = data.get("source") or {"kind": "user"}
        return UserMessage(
            id=MessageId(data["id"]),
            content=content,
            source=MessageSource(kind=raw_source["kind"], data=raw_source.get("data")),
        )
    if role == "assistant":
        return AssistantMessage(
            content=content, provider=data["provider"], model=data["model"]
        )
    raise ValueError(f"未知的訊息 role '{role}'")


# ── Token 計量 ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """一次模型請求的 token 帳務。

    ``cached_input`` 分開記，因為快取命中通常只收 1/10 的錢——把它跟一般 input 混在
    一起就看不出快取有沒有生效。
    """

    input: int = 0
    output: int = 0
    cached_input: int = 0

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "input": self.input,
            "output": self.output,
            "cached_input": self.cached_input,
        }


def text_message(
    text: str, *, id: str, source: MessageSource = USER_SOURCE
) -> UserMessage:
    """建一則單一文字區塊的 user 訊息（最常見的情況）。

    :param text: 訊息內容。
    :param id: 訊息身分。
    :param source: 誰產生的；預設是人類輸入。
    :returns: 建好的訊息。
    """
    return UserMessage(id=MessageId(id), content=(TextBlock(text=text),), source=source)


__all__ = [
    "USER_SOURCE",
    "AssistantMessage",
    "ContentBlock",
    "Message",
    "MessageSource",
    "TextBlock",
    "ThinkingBlock",
    "TokenUsage",
    "ToolResultBlock",
    "ToolUseBlock",
    "UserMessage",
    "block_from_json",
    "message_from_json",
    "register_content_block",
    "text_message",
]
