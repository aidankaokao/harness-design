"""壓縮：把舊對話摘掉，原文一筆不刪。

三個重心：

1. **只在 turn 邊界切**——切在中間會把 `assistant/message`（帶 tool-use）跟它的
   `tool/result` 拆開，多數 provider 會直接拒絕整個請求。
2. **原文還在**。壓縮是 surface 上的 replace，不是刪除。人讀逐字稿要看得到全文。
3. **失敗維持原狀**。摘要做不出來就繼續跑，下一個 turn 邊界再試。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import (
    FinishChunk,
    TextDelta,
    ToolCallDelta,
    UsageChunk,
)
from harness_core.core.ids import CallId
from harness_core.core.message import TokenUsage, text_message
from harness_core.core.session.surface import is_append_origin
from harness_core.plugins.compaction import COMPACTION_SOURCE, CompactionConfig
from harness_core.seams.compaction.types import (
    CompactionError,
    Compactor,
    plan_compaction,
)
from harness_core.seams.llm.replay import ReplayAdapter

REPLAY = AgentOptions(provider="replay", model="m")


def say(text: str, *, input_tokens: int = 10) -> list:
    return [
        TextDelta(text=text),
        UsageChunk(usage=TokenUsage(input=input_tokens, output=5)),
        FinishChunk(reason="stop"),
    ]


def tool_turn(call_id: str, name: str, arguments: str, *, input_tokens: int = 10) -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId(call_id), name=name, arguments_delta=arguments),
        UsageChunk(usage=TokenUsage(input=input_tokens, output=5)),
        FinishChunk(reason="tool-calls"),
    ]


class Fixed(Compactor):
    """回固定摘要，測試不用打模型。"""

    def __init__(self, text: str = "【摘要】前面聊過的事") -> None:
        self.text = text
        self.calls: list = []

    async def summarize(self, messages, *, agent=None) -> str:
        self.calls.append(list(messages))
        return self.text


class Broken(Compactor):
    async def summarize(self, messages, *, agent=None) -> str:
        raise CompactionError("模型今天不想上班")


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "config.py").write_text("debug = False\n", encoding="utf-8")
    return ws


async def build(workspace, script, compactor=None, **kw):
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
        # 接縫換成假的：這批測的是「什麼時候摘、摘哪一段」，不是摘得好不好。
        compaction=False,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    if compactor is not None:
        ctx.provide("compaction", compactor)
        from harness_core.plugins.compaction import compaction_plugin

        ctx.use(compaction_plugin, CompactionConfig(max_input_tokens=100, **kw))
        await ctx.start()
    return ctx, config


async def run_turns(agent, count: int, prefix: str = "問題"):
    for index in range(1, count + 1):
        agent.followup(text_message(f"{prefix} {index}", id=f"m{index}"))
        await agent.when_idle()


# ── 規劃（純函數）──────────────────────────────────────────────────────


class _Event:
    def __init__(self, seq, type_, data=None):
        self.seq, self.type, self.data = seq, type_, data


def events_of(*pairs):
    return [_Event(*pair) for pair in pairs]


def summary_event(seq):
    """上一次壓縮留下的摘要節點。"""
    return _Event(
        seq,
        "user/message",
        {"content": [{"type": "text", "text": "舊摘要"}],
         "source": {"kind": COMPACTION_SOURCE}},
    )


def test_turn_不夠多就不壓縮():
    """連 keep_turns + 1 個 turn 都沒有，切了也只是把剛剛的對話摘掉。"""
    events = events_of((0, "turn/start"), (1, "user/message"), (2, "assistant/message"))

    assert plan_compaction(events, [1, 2], keep_turns=2) is None


def test_只切在_turn_邊界():
    """切在中間會把 tool-use 跟它的 tool/result 拆開。"""
    events = events_of(
        (0, "turn/start"), (1, "user/message"), (2, "assistant/message"), (3, "tool/result"),
        (4, "turn/start"), (5, "user/message"), (6, "assistant/message"),
        (7, "turn/start"), (8, "user/message"), (9, "assistant/message"),
    )

    plan = plan_compaction(events, [1, 2, 3, 5, 6, 8, 9], keep_turns=2)

    # 保留最後兩個 turn（seq 4 起），所以只有第一個 turn 的節點被遮蔽
    assert plan.shadowed == (1, 2, 3)
    assert plan.kept == (5, 6, 8, 9)
    assert (plan.start, plan.end) == (1, 3)
    assert plan.turns == 1


def test_摘要節點算最舊的_所以第二次壓縮會把它一起摘掉():
    """**這是真實跑出來的 bug。**

    上一次的摘要 seq 很高（它是後來才寫的），位置卻在最前面（它站在被它取代的那段
    歷史的位置上）。拿 seq 比大小會把它判成「近期內容」而跳過，切出一個中間有洞的
    範圍，然後在 `SurfaceManager.validate` 那裡爆掉。
    """
    events = events_of(
        (0, "turn/start"), (1, "user/message"), (2, "assistant/message"),
        (3, "turn/start"), (4, "user/message"), (5, "assistant/message"),
        (6, "turn/start"),
    ) + [summary_event(7)] + events_of(
        (8, "user/message"), (9, "assistant/message"),
        (10, "turn/start"), (11, "user/message"), (12, "assistant/message"),
    )
    # 第一次壓縮後的 surface：摘要(7) 站在 1、2 的位置上
    nodes = [7, 4, 5, 8, 9, 11, 12]

    plan = plan_compaction(events, nodes, keep_turns=2)

    # 摘要與 turn 2 一起被摘掉，而且是**連續的前綴**
    assert plan.shadowed == (7, 4, 5)
    assert plan.kept == (8, 9, 11, 12)
    assert list(plan.shadowed) == nodes[: len(plan.shadowed)]


def test_keep_turns_不能是零():
    with pytest.raises(ValueError, match="keep_turns"):
        plan_compaction(events_of((0, "turn/start")), [], keep_turns=0)


def test_沒有東西可摘就不摘():
    """全部都投不出訊息的話，摘要會是一段對空氣的總結。"""
    events = events_of(
        (0, "turn/start"), (1, "turn/end"),
        (2, "turn/start"), (3, "user/message"),
        (4, "turn/start"), (5, "user/message"),
    )

    assert plan_compaction(events, [3, 5], keep_turns=2) is None


# ── 端到端 ──────────────────────────────────────────────────────────────


async def test_超過門檻就壓縮(workspace):
    compactor = Fixed()
    ctx, config = await build(
        workspace,
        [say("答 1", input_tokens=10), say("答 2", input_tokens=10), say("答 3", input_tokens=500)],
        compactor,
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 3)
    # 第三輪回報 500 tokens（門檻 100）→ 第四輪開始前壓縮
    ctx.llm.register("second", ReplayAdapter([say("答 4")]))
    agent.followup(text_message("問題 4", id="m4"))
    await agent.when_idle()

    assert compactor.calls, "應該要呼叫摘要器"
    summary = next(
        e for e in agent.session.events
        if e.type == "user/message" and e.data["source"]["kind"] == COMPACTION_SOURCE
    )
    assert summary.data["content"][0]["text"] == "【摘要】前面聊過的事"


async def test_壓縮後模型看到的是摘要(workspace):
    ctx, config = await build(
        workspace,
        [say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")],
        Fixed(),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    texts = [
        block.text
        for message in agent.session.derive_messages()
        for block in message.content
        if getattr(block, "text", None)
    ]
    assert "【摘要】前面聊過的事" in texts
    assert "問題 1" not in texts  # 被遮蔽了
    assert "問題 4" in texts  # 最近的還在


async def test_原文一筆都沒有刪(workspace):
    """壓縮是 surface 上的 replace，不是刪除。人讀逐字稿要看得到全文。"""
    ctx, config = await build(
        workspace,
        [say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")],
        Fixed(),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    transcript = [
        e.data["content"][0]["text"]
        for e in agent.session.events
        if e.type == "user/message" and is_append_origin(e)
    ]
    assert "問題 1" in transcript and "問題 4" in transcript


async def test_摘要器拿到的是被摘那段的訊息(workspace):
    compactor = Fixed()
    ctx, config = await build(
        workspace,
        [say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")],
        compactor,
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    sent = [
        block.text
        for message in compactor.calls[0]
        for block in message.content
        if getattr(block, "text", None)
    ]
    assert "問題 1" in sent
    assert "問題 4" not in sent  # 保留區不該被送去摘要


async def test_工具呼叫與結果不會被拆開(workspace):
    """留下一個沒有呼叫的結果，多數 provider 會直接拒絕整個請求。"""
    ctx, config = await build(
        workspace,
        [
            tool_turn("c1", "read", '{"path":"config.py"}'),
            say("看過了"),
            say("答 2"),
            say("答 3", input_tokens=500),
            say("答 4"),
        ],
        Fixed(),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    messages = agent.session.derive_messages()
    calls = {
        block.call_id
        for m in messages
        for block in m.content
        if type(block).__name__ == "ToolUseBlock"
    }
    results = {
        block.call_id
        for m in messages
        for block in m.content
        if type(block).__name__ == "ToolResultBlock"
    }
    # 留下來的結果，它的呼叫也一定留著
    assert results <= calls


async def test_摘要失敗就維持原狀(workspace):
    """log 是 append-only，什麼都沒有損失；下一個 turn 邊界會再試一次。"""
    ctx, config = await build(
        workspace,
        [say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")],
        Broken(),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    assert not any(
        e.type == "user/message" and e.data["source"]["kind"] == COMPACTION_SOURCE
        for e in agent.session.events
    )
    texts = [
        block.text
        for message in agent.session.derive_messages()
        for block in message.content
        if getattr(block, "text", None)
    ]
    assert "問題 1" in texts  # 對話照常


async def test_沒超過門檻就不動(workspace):
    compactor = Fixed()
    ctx, config = await build(
        workspace, [say("答 1"), say("答 2"), say("答 3")], compactor
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 3)

    assert compactor.calls == []


async def test_摘要標成_compaction_來源(workspace):
    """重跑（eval/）不能把摘要當成使用者說過的話。"""
    ctx, config = await build(
        workspace,
        [say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")],
        Fixed(),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    from harness_core.eval.transcript import from_events

    transcript = from_events(agent.session.header, list(agent.session.events))
    assert "【摘要】" not in " ".join(transcript.prompts)


async def test_壓縮的中繼資料留在_source(workspace):
    ctx, config = await build(
        workspace,
        [say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")],
        Fixed(),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    await run_turns(agent, 4)

    summary = next(
        e for e in agent.session.events
        if e.type == "user/message" and e.data["source"]["kind"] == COMPACTION_SOURCE
    )
    data = summary.data["source"]["data"]
    assert data["input_tokens"] == 500
    assert data["turns"] >= 1 and data["shadowed"] >= 1


# ── 跨重啟 ──────────────────────────────────────────────────────────────


async def test_壓縮過的_session_重啟後_surface_還是對的(tmp_path):
    """`fold_surface` 要能從 log 重播出 replace。

    這一類 bug 的特徵是**測試時正常、隔一次重啟才爆**——所以它必須有自己的測試，
    不能靠「壓縮跑得起來」推論。
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        state_dir=tmp_path / "state",
        compaction=False,
    )
    ctx = await compose(config)
    ctx.llm.register(
        "replay",
        ReplayAdapter([say("答 1"), say("答 2"), say("答 3", input_tokens=500), say("答 4")]),
    )
    ctx.provide("compaction", Fixed())
    from harness_core.plugins.compaction import compaction_plugin

    ctx.use(compaction_plugin, CompactionConfig(max_input_tokens=100))
    await ctx.start()
    agent = await create_agent(ctx, config, "s1", options=REPLAY)
    await run_turns(agent, 4)
    before = [
        block.text
        for message in agent.session.derive_messages()
        for block in message.content
        if getattr(block, "text", None)
    ]
    await ctx.dispose()

    # 換一個行程：從持久層讀回來，surface 必須一模一樣
    ctx2 = await compose(config)
    from harness_core.app.compose import resume_agent

    resumed = await resume_agent(ctx2, config, "s1")
    after = [
        block.text
        for message in resumed.session.derive_messages()
        for block in message.content
        if getattr(block, "text", None)
    ]
    await ctx2.dispose()

    assert "【摘要】前面聊過的事" in after
    assert "問題 1" not in after
    assert after[: len(before)] == before
