"""子 agent：把過程很吵的任務丟到乾淨的 context 去做，只把結論帶回來。

這批測試的重點全是**邊界**，因為委派最容易出事的地方都在邊界上：

- 子 agent 不能再派子 agent（否則是一棵沒人看得懂、還一直花錢的樹）
- 子 agent 看不到父的歷史（看得到就等於沒省到 context）
- 建了就要拆（不拆就是每次委派留一個活的 agent）
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
from harness_core.seams.llm.replay import ReplayAdapter
from harness_core.seams.subagent.types import SubagentError, SubagentSpec

REPLAY = AgentOptions(provider="replay", model="m")

EXPLORE = SubagentSpec(
    name="explore",
    description="翻檔案找答案",
    instructions="只回結論。",
    allow=("read", "list", "grep"),
)


def say(text: str) -> list:
    return [TextDelta(text=text), FinishChunk(reason="stop")]


def call(name: str, arguments: str, call_id: str = "c1") -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId(call_id), name=name, arguments_delta=arguments),
        FinishChunk(reason="tool-calls"),
    ]


def _visible_text(session) -> str:
    """模型看得到的所有文字，含工具結果裡的（那是巢狀的區塊）。"""
    out = []
    for message in session.derive_messages():
        for block in message.content:
            if getattr(block, "text", None):
                out.append(block.text)
            for inner in getattr(block, "content", ()) or ():
                if getattr(inner, "text", None):
                    out.append(inner.text)
    return " ".join(out)


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cart.py").write_text("def total():\n    return 0\n", encoding="utf-8")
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
        compaction=False,
        state_dir=workspace.parent / "state",
        **kw,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    return ctx, config


# ── 正常路徑 ────────────────────────────────────────────────────────────


async def test_派出去再把結論帶回來(workspace):
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"total 定義在哪"}'),
            # 子 agent 的腳本接在後面（同一個 replay adapter，依序播）
            say("在 cart.py 第 1 行"),
            say("我幫你查到了：cart.py 第 1 行"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("total 在哪裡定義", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert result.data["is_error"] is False
    assert "cart.py 第 1 行" in result.data["content"][0]["text"]


async def test_主對話裡只留下結論不留過程(workspace):
    """**這就是委派的全部意義。** 過程留在子 agent 的 session 裡。"""
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"查一下 cart.py"}'),
            call("read", '{"path":"cart.py"}'),  # 子 agent 讀檔（過程）
            say("裡面只有一個 total 函式"),  # 子 agent 的結論
            say("查到了"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("看一下 cart.py", id="m1"))
    await agent.when_idle()

    joined = _visible_text(agent.session)
    assert "只有一個 total 函式" in joined  # 結論在
    assert "def total" not in joined  # 過程不在


async def test_跑完就把子_agent_拆掉(workspace):
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"查一下"}'),
            say("查完了"),
            say("好"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("查", id="m1"))
    await agent.when_idle()

    assert [a.id for a in ctx.agents.list()] == [agent.id]


async def test_子_agent_的血緣記在_header(workspace):
    """血緣是資料，不影響可見性——但要記著，不然事後查不出這場對話是誰派的。"""
    seen = []
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"查一下"}'),
            say("查完了"),
            say("好"),
        ],
    )
    ctx.on("session/event", lambda session, _e: seen.append(session))
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("查", id="m1"))
    await agent.when_idle()

    child = next(s for s in seen if str(s.id).endswith("~sub-1"))
    assert child.header.parent_session == agent.id
    assert child.header.delegation_depth == 1


# ── 邊界 ────────────────────────────────────────────────────────────────


async def test_子_agent_看不到_subagent_工具(workspace):
    """否則它會再派一個，然後那個再派一個。"""
    tools = []
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"查一下"}'),
            say("查完了"),
            say("好"),
        ],
    )
    ctx.on(
        "session/event",
        lambda session, e: tools.append((str(session.id), e.data))
        if e.type == "request/header"
        else None,
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("查", id="m1"))
    await agent.when_idle()

    child_header = next(d for sid, d in tools if sid.endswith("~sub-1"))
    names = {t["name"] for t in child_header["header"]["tools"]}
    assert "subagent" not in names
    assert names == {"read", "list", "grep"}  # 白名單也生效


async def test_白名單沒寫的工具子_agent_也拿不到(workspace):
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"寫個檔"}'),
            call("write", '{"path":"x.txt","content":"y"}'),
            say("寫不了"),
            say("好"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("查", id="m1"))
    await agent.when_idle()

    assert not (workspace / "x.txt").exists()


async def test_深度超過上限就拒絕(workspace):
    """子 agent 再開子 agent 很快變成一棵沒有人看得懂的樹，而且每一層都在花錢。"""
    from harness_core.seams.subagent.in_process import InProcessConfig, InProcessRunner

    ctx, config = await build(workspace, [])
    runner = InProcessRunner(ctx, InProcessConfig(max_depth=1))
    agent = await create_agent(ctx, config, options=REPLAY)

    class _Deep:
        id = "fake"
        options = REPLAY

        class session:  # noqa: N801
            class header:  # noqa: N801
                delegation_depth = 1
                cwd = None

    with pytest.raises(SubagentError, match="深度"):
        await runner.run(EXPLORE, "再派一個", parent=_Deep())


async def test_空任務被拒絕(workspace):
    from harness_core.seams.subagent.in_process import InProcessConfig, InProcessRunner

    ctx, config = await build(workspace, [])
    agent = await create_agent(ctx, config, options=REPLAY)

    with pytest.raises(SubagentError, match="空"):
        await InProcessRunner(ctx, InProcessConfig()).run(EXPLORE, "   ", parent=agent)


async def test_子_agent_什麼都沒說就是失敗(workspace):
    """跑完了卻沒有結論，對呼叫端來說跟失敗沒有兩樣。"""
    ctx, config = await build(
        workspace,
        [
            call("subagent", '{"type":"explore","task":"查一下"}'),
            [FinishChunk(reason="stop")],  # 子 agent 一個字都沒說
            say("它沒有回答"),
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("查", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert result.data["is_error"] is True


async def test_沒有註冊種類就不掛工具(workspace):
    """enum 是空陣列的參數只會讓模型每次呼叫都失敗。"""
    ctx, _ = await build(workspace, [], subagents=())

    assert "subagent" not in [t.name for t in ctx.tools.schemas()]


def test_沒有描述的種類註冊不了():
    """模型只看得到一個名字的話，它會亂派或乾脆不派。"""
    from harness_core.seams.subagent.registry import SubagentRegistry

    class _Ctx:
        def emit(self, *_a, **_k):
            pass

        def effect(self, d):
            return d

    registry = SubagentRegistry(_Ctx())
    with pytest.raises(SubagentError, match="description"):
        registry.register(SubagentSpec(name="x", description="  "))
