"""工具結果修剪：一個 turn 裡就爆掉 context 的那種情況。

壓縮只切完整的 turn，所以「模型在同一個 turn 裡讀了六個大檔」它一點忙都幫不上——
那正是這個插件存在的理由。

三個重心：

1. **只修這個 turn 的**，更早的是壓縮的工作，兩邊不搶同一段歷史。
2. **丟內容不丟結構**——少一則 tool result，多數 provider 會拒絕整個請求。
3. **原文還在 log 裡**。跟壓縮一樣是 surface 上的 replace，不是刪除。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta, UsageChunk
from harness_core.core.ids import CallId
from harness_core.core.message import TokenUsage, text_message
from harness_core.core.session.surface import is_append_origin
from harness_core.plugins.tool_result_pruning import (
    PRUNED_FLAG,
    PruningConfig,
    plan_pruning,
    pruned_data,
    result_text_length,
    tool_result_pruning_plugin,
)
from harness_core.seams.llm.replay import ReplayAdapter

REPLAY = AgentOptions(provider="replay", model="m")


# ── 規劃（純函數）──────────────────────────────────────────────────────


class _Event:
    def __init__(self, seq, type_, data=None):
        self.seq, self.type, self.data = seq, type_, data


def result(seq, *, turn=1, chars=5000, call_id="c", pruned=False):
    data = {
        "turn": turn,
        "call_id": call_id,
        "content": [{"type": "text", "text": "字" * chars}],
        "is_error": False,
    }
    if pruned:
        data[PRUNED_FLAG] = True
    return _Event(seq, "tool/result", data)


def test_最近幾則不動():
    """模型正在用的就是最後那幾則——丟掉它會立刻再呼叫一次，context 沒省到還多一輪。"""
    events = [result(1), result(2), result(3), result(4)]

    assert plan_pruning(events, [1, 2, 3, 4], turn=1, keep_recent=3) == (1,)


def test_不碰別的_turn():
    """更早的 turn 是壓縮的工作。兩個插件搶同一段歷史只會互相打架。"""
    events = [result(1, turn=1), result(2, turn=2), result(3, turn=2), result(4, turn=2)]

    assert plan_pruning(events, [1, 2, 3, 4], turn=2, keep_recent=1) == (2, 3)


def test_短的不值得修():
    events = [result(1, chars=10), result(2, chars=5000), result(3), result(4)]

    assert plan_pruning(events, [1, 2, 3, 4], turn=1, keep_recent=1, min_chars=100) == (2, 3)


def test_保留數從全部算起不是從夠長的算起():
    """短的那幾則也佔著「最近」的位置——模型正在讀的就是它們。

    先篩長度再數「最近幾則」的話，這裡只有一則夠長，keep_recent=2 就會變成什麼都不修。
    """
    events = [result(1), result(2, chars=5), result(3, chars=5)]

    assert plan_pruning(events, [1, 2, 3], turn=1, keep_recent=2, min_chars=100) == (1,)


def test_修過的不再修():
    events = [result(1, pruned=True), result(2), result(3)]

    assert plan_pruning(events, [1, 2, 3], turn=1, keep_recent=1) == (2,)


def test_不在_surface_上的不算():
    """已經被壓縮遮蔽掉的節點，再修一次只是多一筆事件。"""
    events = [result(1), result(2), result(3)]

    assert plan_pruning(events, [2, 3], turn=1, keep_recent=1) == (2,)


def test_換掉內容但留下結構():
    """少一則 tool result，多數 provider 會直接拒絕整個請求。"""
    original = result(9, call_id="c9").data | {"is_error": True}

    replaced = pruned_data(original, "read")

    assert replaced["call_id"] == "c9"
    assert replaced["is_error"] is True  # 失敗換成中性訊息的話，模型會以為它成功過
    assert replaced[PRUNED_FLAG] is True
    assert "read" in replaced["content"][0]["text"]
    assert result_text_length(replaced) < 200


# ── 真的跑一輪 ──────────────────────────────────────────────────────────


def call(call_id: str, path: str, *, input_tokens: int) -> list:
    return [
        ToolCallDelta(
            index=0,
            call_id=CallId(call_id),
            name="read",
            arguments_delta='{"path":"%s"}' % path,
        ),
        UsageChunk(usage=TokenUsage(input=input_tokens, output=5)),
        FinishChunk(reason="tool-calls"),
    ]


def say(text: str, *, input_tokens: int = 10) -> list:
    return [
        TextDelta(text=text),
        UsageChunk(usage=TokenUsage(input=input_tokens, output=5)),
        FinishChunk(reason="stop"),
    ]


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "big.txt").write_text("字" * 5000, encoding="utf-8")
    return ws


async def build(workspace, script, **kw):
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
        state_dir=workspace.parent / "state",
        compaction=False,  # 這批只測修剪，壓縮另外測
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    ctx.use(
        tool_result_pruning_plugin,
        PruningConfig(
            **{"max_input_tokens": 100, "keep_recent": 1, "min_chars": 100, **kw}
        ),
    )
    await ctx.start()
    return ctx, config


async def test_同一個_turn_裡修掉舊的工具結果(workspace):
    """一個 turn、四次讀檔、context 爆掉——壓縮在這裡什麼都做不了。"""
    ctx, config = await build(
        workspace,
        [
            call("c1", "big.txt", input_tokens=200),
            call("c2", "big.txt", input_tokens=200),
            call("c3", "big.txt", input_tokens=200),
            say("讀完了"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("把 big.txt 讀三次", id="m1"))
    await agent.when_idle()

    results = [e for e in agent.session.events if e.type == "tool/result"]
    pruned = [e for e in results if e.data.get(PRUNED_FLAG)]
    assert pruned, "應該有結果被修剪"

    # 修剪過的節點在 surface 上，原文留在 log 裡但不在 surface 上。
    surface = set(agent.session.surface.nodes)
    for event in pruned:
        assert event.seq in surface
        assert event.data["call_id"] in {r.data["call_id"] for r in results}
    originals = [e for e in results if not e.data.get(PRUNED_FLAG) and e.seq not in surface]
    assert originals and all(is_append_origin(e) for e in originals)

    await ctx.dispose()


async def test_工具結果的數量不變(workspace):
    """修剪是**換掉一個節點**，不是拿掉一個節點。"""
    ctx, config = await build(
        workspace,
        [
            call("c1", "big.txt", input_tokens=200),
            call("c2", "big.txt", input_tokens=200),
            call("c3", "big.txt", input_tokens=200),
            say("讀完了"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("讀三次", id="m1"))
    await agent.when_idle()

    calls = [e for e in agent.session.events if e.type == "tool/call"]
    on_surface = [
        e
        for e in agent.session.events
        if e.type == "tool/result" and e.seq in set(agent.session.surface.nodes)
    ]
    assert len(on_surface) == len(calls)
    assert {e.data["call_id"] for e in on_surface} == {e.data["call_id"] for e in calls}

    await ctx.dispose()


async def test_沒爆就不修(workspace):
    ctx, config = await build(
        workspace,
        [
            call("c1", "big.txt", input_tokens=10),
            call("c2", "big.txt", input_tokens=10),
            call("c3", "big.txt", input_tokens=10),
            say("讀完了"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("讀三次", id="m1"))
    await agent.when_idle()

    assert not [e for e in agent.session.events if e.data.get(PRUNED_FLAG)]

    await ctx.dispose()


async def test_沒宣告脈絡長度就不動作(workspace):
    """安靜地不動作——壓縮那邊已經對著同一個設定喊過了。"""
    ctx, config = await build(
        workspace,
        [call("c1", "big.txt", input_tokens=999999), say("讀完了")],
        max_input_tokens=None,
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("讀一次", id="m1"))
    await agent.when_idle()

    assert not [e for e in agent.session.events if e.data.get(PRUNED_FLAG)]

    await ctx.dispose()


async def test_修剪過的節點之後還壓縮得掉(workspace):
    """⚠️ **seq 順序 ≠ 位置順序**——這正是壓縮踩過一次的坑（`context-design.md`）。

    修剪產生的事件 seq 很高（它是後來才寫的），位置卻在 turn 中間。下一個 turn 邊界
    壓縮要把整個 turn 摘掉時，它必須跟著被遮蔽，否則 surface 會驗證失敗。
    """
    from harness_core.plugins.compaction import CompactionConfig, compaction_plugin
    from harness_core.seams.compaction.types import Compactor

    class Fixed(Compactor):
        async def summarize(self, messages, *, agent=None) -> str:
            return "【摘要】讀了一堆檔案"

    ctx, config = await build(
        workspace,
        [
            call("c1", "big.txt", input_tokens=200),
            call("c2", "big.txt", input_tokens=200),
            call("c3", "big.txt", input_tokens=200),
            say("讀完了", input_tokens=200),  # turn 結束時 context 還是滿的
            say("好"),
        ],
    )
    ctx.provide("compaction", Fixed())
    ctx.use(compaction_plugin, CompactionConfig(max_input_tokens=100, keep_turns=1))
    await ctx.start()
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("讀三次", id="m1"))
    await agent.when_idle()
    assert [e for e in agent.session.events if e.data.get(PRUNED_FLAG)]

    agent.followup(text_message("再一句", id="m2"))
    await agent.when_idle()  # 壓縮在這一個 turn 的第一個 step 動作

    summaries = [
        e
        for e in agent.session.events
        if e.type == "user/message" and (e.data.get("source") or {}).get("kind") == "compaction"
    ]
    assert summaries, "第二個 turn 開始時應該壓縮掉第一個 turn"
    # 第一個 turn 的東西（含修剪產生的節點）全部離開 surface。
    surface = set(agent.session.surface.nodes)
    assert not [e for e in agent.session.events if e.data.get(PRUNED_FLAG) and e.seq in surface]

    await ctx.dispose()
