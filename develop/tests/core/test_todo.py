"""待辦清單工具。

兩個重點：

1. **清單住在 session log，不是插件的變數裡**（不變式 #7）。存在插件上的話，
   第二個對話就會看到第一個對話的待辦。
2. **驗證要擋掉「看起來很有效率」的狀態**——同時三項在進行中，在清單上很漂亮，
   實際上就是失焦的樣子。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
from harness_core.core.tools.types import ToolError
from harness_core.plugins.todo import MAX_ITEMS, TODO_EVENT, _validate, current_todos
from harness_core.seams.llm.replay import ReplayAdapter

REPLAY = AgentOptions(provider="replay", model="m")


# ── 驗證 ────────────────────────────────────────────────────────────────


def test_正常的清單通過():
    items = _validate(
        [
            {"content": "查資料", "status": "completed"},
            {"content": "寫報告", "status": "in_progress"},
            {"content": "寄出去", "status": "pending"},
        ]
    )

    assert [one["status"] for one in items] == ["completed", "in_progress", "pending"]


def test_同時只能有一項在進行中():
    """三件事同時做在清單上看起來很有效率，實際上是失焦的樣子。

    擋掉它，模型就必須決定現在到底在做哪一件。
    """
    with pytest.raises(ToolError, match="in_progress"):
        _validate(
            [
                {"content": "A", "status": "in_progress"},
                {"content": "B", "status": "in_progress"},
            ]
        )


@pytest.mark.parametrize(
    "todos, message",
    [
        ("不是陣列", "陣列"),
        ([{"status": "pending"}], "content"),
        ([{"content": "x", "status": "做完了"}], "不認得"),
        ([{"content": "  ", "status": "pending"}], "content"),
        ([{"content": "x", "status": "pending"}] * (MAX_ITEMS + 1), "最多"),
    ],
)
def test_壞掉的輸入說得清楚哪裡壞(todos, message):
    with pytest.raises(ToolError, match=message):
        _validate(todos)


# ── 清單住在 log ────────────────────────────────────────────────────────


async def build(tmp_path, script):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        persistence=False,
        outbox=False,
        state_dir=tmp_path / "state",
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    return ctx, config


def call(arguments: str) -> list:
    return [
        ToolCallDelta(
            index=0, call_id=CallId("c1"), name="todo_write", arguments_delta=arguments
        ),
        FinishChunk(reason="tool-calls"),
    ]


async def test_寫進去的清單變成一筆事件(tmp_path):
    ctx, config = await build(
        tmp_path,
        [
            call('{"todos":[{"content":"查資料","status":"in_progress"}]}'),
            [TextDelta(text="開始了"), FinishChunk(reason="stop")],
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("幫我做這件事", id="m1"))
    await agent.when_idle()

    event = next(e for e in agent.session.events if e.type == TODO_EVENT)
    assert event.data["todos"] == [{"content": "查資料", "status": "in_progress"}]


async def test_目前的清單從_log_推導(tmp_path):
    """取最後一筆——整份取代的語意讓這件事只需要一次反向掃描。"""
    ctx, config = await build(
        tmp_path,
        [
            call('{"todos":[{"content":"A","status":"pending"}]}'),
            call('{"todos":[{"content":"A","status":"completed"}]}'),
            [TextDelta(text="做完了"), FinishChunk(reason="stop")],
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("做 A", id="m1"))
    await agent.when_idle()

    assert current_todos(agent.session) == [{"content": "A", "status": "completed"}]


async def test_兩個_session_的清單互不相干(tmp_path):
    """一個插件實例服務所有 session。清單存在插件上的話，第二個對話會看到第一個的。"""
    ctx, config = await build(
        tmp_path,
        [
            call('{"todos":[{"content":"甲的事","status":"pending"}]}'),
            [TextDelta(text="好"), FinishChunk(reason="stop")],
            [TextDelta(text="我沒有待辦"), FinishChunk(reason="stop")],
        ],
    )
    first = await create_agent(ctx, config, "甲", options=REPLAY)
    second = await create_agent(ctx, config, "乙", options=REPLAY)

    first.followup(text_message("記一下", id="m1"))
    await first.when_idle()
    second.followup(text_message("我有什麼待辦", id="m2"))
    await second.when_idle()

    assert current_todos(first.session) == [{"content": "甲的事", "status": "pending"}]
    assert current_todos(second.session) == []


async def test_沒寫過就是空的(tmp_path):
    ctx, config = await build(tmp_path, [[TextDelta(text="嗨"), FinishChunk(reason="stop")]])
    agent = await create_agent(ctx, config, options=REPLAY)

    assert current_todos(agent.session) == []


async def test_渲染成看得懂的清單(tmp_path):
    ctx, config = await build(
        tmp_path,
        [
            call(
                '{"todos":[{"content":"A","status":"completed"},'
                '{"content":"B","status":"in_progress"},'
                '{"content":"C","status":"pending"}]}'
            ),
            [TextDelta(text="好"), FinishChunk(reason="stop")],
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("列一下", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    text = result.data["content"][0]["text"]
    assert "☑ A" in text and "▸ B" in text and "☐ C" in text
    assert "1/3 完成" in text
