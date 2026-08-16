import pytest

from harness_core.core.ids import CallId, MessageId
from harness_core.core.message import (
    AssistantMessage,
    MessageSource,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    block_from_json,
    message_from_json,
    register_content_block,
    text_message,
)


def test_一則訊息可以同時有思考文字與多個工具呼叫():
    message = AssistantMessage(
        content=(
            ThinkingBlock(text="先看目錄結構"),
            TextBlock(text="我先看一下專案結構。"),
            ToolUseBlock(call_id=CallId("c1"), name="glob", arguments='{"p":"**/*.py"}'),
            ToolUseBlock(call_id=CallId("c2"), name="read", arguments='{"p":"README"}'),
        ),
        provider="deepseek",
        model="v4",
    )

    # 用字串表達不出來——那正是各家 provider 格式互不相容的根源
    assert len(message.content) == 4
    assert message.text == "我先看一下專案結構。"


def test_訊息可以無損往返():
    original = text_message("哈囉", id="m1", source=MessageSource("time-context"))

    restored = message_from_json(original.to_json())

    assert restored == original


def test_assistant_訊息保留路由():
    original = AssistantMessage(
        content=(TextBlock(text="好"),), provider="my-vllm", model="qwen3-32b"
    )

    restored = message_from_json(original.to_json())

    # 同一個 session 中途換路由時，歷史要記得每一則是誰產生的
    assert restored == original


def test_巢狀的工具結果區塊往返():
    block = ToolResultBlock(
        call_id=CallId("c1"), content=(TextBlock(text="輸出"),), is_error=True
    )

    restored = block_from_json(block.to_json())

    assert restored == block


def test_未知的區塊型別大聲失敗():
    with pytest.raises(ValueError) as exc:
        block_from_json({"type": "沒見過的東西"})

    # 靜默丟棄會改變模型看到的內容，而那是 log 必須能重建的
    assert "沒見過的東西" in str(exc.value)


def test_插件可以註冊自己的區塊型別():
    from dataclasses import dataclass
    from typing import Literal

    @dataclass(frozen=True, slots=True)
    class CitationBlock:
        path: str
        type: Literal["citation"] = "citation"

        def to_json(self):
            return {"type": "citation", "path": self.path}

    register_content_block("citation", lambda d: CitationBlock(path=d["path"]))

    restored = block_from_json({"type": "citation", "path": "a.py"})

    assert restored == CitationBlock(path="a.py")


def test_重複註冊同一個解碼器是允許的():
    decoder = lambda d: TextBlock(text=d["text"])  # noqa: E731
    register_content_block("dup-test", decoder)
    register_content_block("dup-test", decoder)


def test_衝突的註冊大聲失敗():
    register_content_block("conflict-test", lambda d: TextBlock(text="a"))

    with pytest.raises(ValueError):
        register_content_block("conflict-test", lambda d: TextBlock(text="b"))


def test_訊息預設來源是人類輸入():
    message = text_message("嗨", id="m1")

    assert message.source.kind == "user"
    assert message.id == MessageId("m1")


def test_未知的_role_大聲失敗():
    with pytest.raises(ValueError):
        message_from_json({"role": "system", "content": []})
