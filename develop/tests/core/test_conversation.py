import pytest

from harness_core.core.conversation import (
    FinishChunk,
    LlmError,
    LlmFailure,
    MessageAssembler,
    TextDelta,
    ThinkingDelta,
    ToolCallDelta,
    UsageChunk,
    chunk_from_json,
)
from harness_core.core.ids import CallId
from harness_core.core.message import (
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolUseBlock,
)


# ── 組裝 ────────────────────────────────────────────────────────────────


def test_把文字碎片拼起來():
    a = MessageAssembler("deepseek", "v4")
    for text in ("我", "先", "讀"):
        a.feed(TextDelta(text=text))

    message = a.build()

    assert message.text == "我先讀"
    assert (message.provider, message.model) == ("deepseek", "v4")


def test_把分次送來的工具參數接回去():
    a = MessageAssembler("deepseek", "v4")
    a.feed(ToolCallDelta(index=0, call_id=CallId("c1"), name="read", arguments_delta='{"pa'))
    a.feed(ToolCallDelta(index=0, arguments_delta='th":"a.py"}'))

    (block,) = a.build().content

    assert isinstance(block, ToolUseBlock)
    assert block.arguments == '{"path":"a.py"}'
    assert (block.call_id, block.name) == (CallId("c1"), "read")


def test_多個工具呼叫依_index_排序():
    a = MessageAssembler("deepseek", "v4")
    a.feed(ToolCallDelta(index=1, call_id=CallId("c2"), name="grep", arguments_delta="{}"))
    a.feed(ToolCallDelta(index=0, call_id=CallId("c1"), name="read", arguments_delta="{}"))

    names = [b.name for b in a.build().content if isinstance(b, ToolUseBlock)]

    assert names == ["read", "grep"]


def test_一則訊息可以同時有思考文字與工具呼叫():
    a = MessageAssembler("deepseek", "v4")
    a.feed(ThinkingDelta(text="先看結構"))
    a.feed(TextDelta(text="我看一下"))
    a.feed(ToolCallDelta(index=0, call_id=CallId("c1"), name="glob", arguments_delta="{}"))

    kinds = [type(b) for b in a.build().content]

    assert kinds == [ThinkingBlock, TextBlock, ToolUseBlock]


def test_空回應組出空訊息():
    a = MessageAssembler("deepseek", "v4")
    a.feed(UsageChunk(usage=TokenUsage(input=1203, output=0)))
    a.feed(FinishChunk(reason="max-tokens"))

    message = a.build()

    # 被截斷、什麼都沒吐——訊息仍要建出來保存 usage 與路由
    assert message.content == ()
    assert a.usage == TokenUsage(input=1203, output=0)
    assert a.finish_reason == "max-tokens"


def test_缺少_call_id_的工具碎片大聲失敗():
    a = MessageAssembler("deepseek", "v4")
    a.feed(ToolCallDelta(index=0, arguments_delta="{}"))

    with pytest.raises(LlmError) as exc:
        a.build()

    assert exc.value.code == "PROVIDER_ERROR"


# ── 碎片的往返 ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "chunk",
    [
        TextDelta(text="嗨"),
        ThinkingDelta(text="想想", signature="sig"),
        ToolCallDelta(index=0, call_id=CallId("c1"), name="read", arguments_delta="{}"),
        UsageChunk(usage=TokenUsage(input=10, output=20, cached_input=5)),
        FinishChunk(reason="tool-calls"),
    ],
)
def test_碎片可以無損往返(chunk):
    # log 存 chunk 是為了重播打字效果，所以必須讀得回來
    assert chunk_from_json(chunk.to_json()) == chunk


def test_未知的碎片型別大聲失敗():
    with pytest.raises(ValueError):
        chunk_from_json({"type": "沒見過的"})


# ── 失敗 ────────────────────────────────────────────────────────────────


def test_錯誤帶可序列化的事實():
    error = LlmError("RATE_LIMIT", "太多請求", provider="deepseek", retryable=True)

    # log 必須是無損 JSON，所以存事實不存 exception 物件
    assert error.failure == LlmFailure(
        code="RATE_LIMIT", message="太多請求", provider="deepseek", retryable=True
    )
    assert error.retryable
    assert error.failure.to_json()["code"] == "RATE_LIMIT"
