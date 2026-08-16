"""跑 N 次的統計：**一次跑產生的是軼事，不是資料**。

實測的來由（`rerun-design.md` §12）：同一題跑四次，兩次對兩次錯，而每一次的 SQL 都是
對的。只跑一次會得到「這個功能好了」或「這個功能壞了」，兩個都不對。

所以這批測試的重心是：**時好時壞看得出來嗎？分母對不對？**
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
from harness_core.eval.compare import compare
from harness_core.eval.repeat import render, summarize
from harness_core.eval.rerun import RerunOptions, rerun
from harness_core.eval.transcript import from_events
from harness_core.seams.llm.replay import ReplayAdapter

FIRST = AgentOptions(provider="replay", model="m")


def tool_turn(call_id: str, name: str, arguments: str) -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId(call_id), name=name, arguments_delta=arguments),
        FinishChunk(reason="tool-calls"),
    ]


def say(text: str) -> list:
    return [TextDelta(text=text), FinishChunk(reason="stop")]


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "config.py").write_text("debug = False\n", encoding="utf-8")
    return ws


async def build(workspace, script):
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
        web=False,
        state_dir=workspace.parent / "state",
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    return ctx, config


async def record(workspace, script, prompts):
    ctx, config = await build(workspace, script)
    agent = await create_agent(ctx, config, options=FIRST)
    for index, prompt in enumerate(prompts, start=1):
        agent.followup(text_message(prompt, id=f"m{index}"))
        await agent.when_idle()
    return ctx, config, from_events(agent.session.header, list(agent.session.events))


async def repeat(ctx, config, source, scripts):
    """每一次重跑掛一條自己的路由——一條路由的腳本播完就不能再播。"""
    comparisons, ids = [], []
    for index, script in enumerate(scripts, start=1):
        route = f"run{index}"
        ctx.llm.register(route, ReplayAdapter(script))
        result = await rerun(
            ctx,
            source,
            cwd=str(config.workspace),
            options=RerunOptions(provider=route, model="m"),
        )
        comparisons.append(compare(result))
        ids.append(str(result.session_id))
    return summarize(comparisons, session_ids=ids, runs=len(scripts))


# ── 統計 ────────────────────────────────────────────────────────────────


async def test_每次都一樣就是_100(workspace):
    script = [tool_turn("c1", "read", '{"path":"config.py"}'), say("debug 是關的")]
    ctx, config, source = await record(workspace, script, ["debug 開著嗎"])

    report = await repeat(ctx, config, source, [list(script), list(script)])

    assert report.runs == 2
    assert report.clean_rate == 1.0
    assert report.turns[0].matched == 2
    assert report.flaky == ()
    await ctx.dispose()


async def test_時好時壞會被指出來(workspace):
    """**這是這份報告存在的理由。** 十次錯兩次的那種，只跑一次會得到隨機的結論。"""
    script = [tool_turn("c1", "read", '{"path":"config.py"}'), say("debug 是關的")]
    ctx, config, source = await record(workspace, script, ["debug 開著嗎"])

    bad = [tool_turn("c9", "read", '{"path":"config.py"}'), say("完全不同的一段回答，講了別的事")]
    report = await repeat(ctx, config, source, [list(script), bad, list(script)])

    assert report.clean_runs == 2 and report.runs == 3
    flaky = report.flaky
    assert len(flaky) == 1 and flaky[0].matched == 2 and flaky[0].runs == 3
    assert "時好時壞" in render(report)
    await ctx.dispose()


async def test_工具序列分岔看得見(workspace):
    """工具走了不同的路，比回覆不像嚴重得多——那是真的行為改變。"""
    script = [tool_turn("c1", "read", '{"path":"config.py"}'), say("debug 是關的")]
    ctx, config, source = await record(workspace, script, ["debug 開著嗎"])

    other = [say("debug 是關的")]  # 這一次沒查就答
    report = await repeat(ctx, config, source, [list(script), other])

    turn = report.turns[0]
    assert not turn.stable_tools
    assert len(turn.tool_sequences) == 2
    assert "走了 2 條不同的路" in render(report)
    await ctx.dispose()


def test_分母是次數不是_turn():
    """「10 個 turn 有 9 個一致」跟「跑 10 次每次都壞一個 turn」是兩件事。"""
    report = summarize([], runs=10, failures=tuple(f"第 {i} 次：boom" for i in range(1, 11)))

    assert report.runs == 10 and report.clean_rate == 0.0


def test_跑不完的次數要報出來():
    """跑 10 次只成功 3 次而分母還是 3 的話，統計會漂亮得離譜。"""
    report = summarize([], runs=5, failures=("第 1 次：RateLimit",))
    text = render(report)

    assert "5 次" in text and "1 次沒跑完" in text and "RateLimit" in text


async def test_路一樣但參數不同要分開講(workspace):
    """⚠️ **第一次跑真實資料就撞到的坑。**

    五次都是 describe → query，只是 SQL 每次不一樣。只看帶參數的序列會報「有 5 種」，
    然後印出五行前綴一模一樣的字（後面被截掉了）——看起來像顯示壞了。
    """
    script = [tool_turn("c1", "read", '{"path":"config.py"}'), say("看完了")]
    ctx, config, source = await record(workspace, script, ["看一下"])

    other = [tool_turn("c2", "read", '{"path":"別的檔案.py"}'), say("看完了")]
    report = await repeat(ctx, config, source, [list(script), other])

    turn = report.turns[0]
    assert len(turn.tool_names) == 1 and len(turn.tool_sequences) == 2
    text = render(report)
    assert "路徑一樣" in text and "第 1 個呼叫" in text and "別的檔案.py" in text
    await ctx.dispose()
