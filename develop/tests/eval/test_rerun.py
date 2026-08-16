"""重跑一場對話：真的建 agent、真的走 turn，只有模型與工具是替身。

這批測試在回答一個問題：**重跑跟原本那場，差在哪裡是可控的？**
輸入一樣、工具答案一樣，剩下的差異才能歸給模型或 harness 的改動。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId, SessionId
from harness_core.core.message import text_message
from harness_core.core.session import SessionHeader
from harness_core.eval.compare import compare, render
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
    (tmp_path / "config.py").write_text("debug = False\n", encoding="utf-8")
    return tmp_path


async def build(workspace, script):
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        # 跑完即忘：這批測的是重跑本身，不是持久化。
        persistence=False,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    return ctx, config


async def record(workspace, script, prompts):
    """跑一場「原始」對話，回傳它的 Transcript。"""
    ctx, config = await build(workspace, script)
    agent = await create_agent(ctx, config, options=FIRST)
    for index, prompt in enumerate(prompts, start=1):
        agent.followup(text_message(prompt, id=f"m{index}"))
        await agent.when_idle()
    return ctx, from_events(agent.session.header, list(agent.session.events))


def again(ctx, script):
    """給重跑掛第二個模型替身，走另一條路由——原本那條的腳本已經播完了。"""
    ctx.llm.register("second", ReplayAdapter(script))
    return RerunOptions(provider="second", model="m2")


# ── 一樣的輸入，一樣的結果 ──────────────────────────────────────────────


async def test_同樣的腳本重跑出同樣的結論(workspace):
    script = [tool_turn("c1", "read", '{"path":"config.py"}'), say("debug 是關的")]
    ctx, source = await record(workspace, script, ["debug 開著嗎"])

    result = await rerun(ctx, source, options=again(ctx, script))
    comparison = compare(result)

    assert comparison.clean
    assert result.replay.hits == 1
    assert result.produced.prompts == ("debug 開著嗎",)


async def test_重跑不會真的執行工具(workspace):
    """**這是整個設計的支點。**

    工具有副作用，第二次跑結果本來就不同——那個差異來自世界變了，不是模型變了。
    用替身把世界凍在當初那一刻，剩下的差異才能歸給模型。
    """
    script = [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("寫好了")]
    ctx, source = await record(workspace, script, ["寫個檔"])
    assert (workspace / "x.txt").exists()
    (workspace / "x.txt").unlink()

    result = await rerun(ctx, source, options=again(ctx, script))

    assert not (workspace / "x.txt").exists()  # 沒有真的寫
    assert result.replay.hits == 1  # 但模型看到了跟當初一樣的結果
    assert compare(result).clean


async def test_錄到的失敗照樣是失敗(workspace):
    """把當初的失敗換成成功，等於偷偷給模型一條它當初沒有的路。"""
    script = [tool_turn("c1", "read", '{"path":"沒這個檔"}'), say("讀不到")]
    ctx, source = await record(workspace, script, ["讀讀看"])
    assert source.calls[0].is_error is True

    result = await rerun(ctx, source, options=again(ctx, script))

    produced = result.produced.calls[0]
    assert produced.is_error is True
    assert compare(result).clean


async def test_多個_turn_一則一個(workspace):
    """三則提問塞進同一個 turn 是一場沒發生過的對話。"""
    script = [say("好"), say("嗯"), say("了解")]
    ctx, source = await record(workspace, script, ["第一", "第二", "第三"])

    result = await rerun(ctx, source, options=again(ctx, script))

    assert len(result.produced.turns) == 3
    assert result.produced.prompts == ("第一", "第二", "第三")


# ── 有差異的時候 ────────────────────────────────────────────────────────


async def test_模型改叫別的工具就是分歧(workspace):
    original = [tool_turn("c1", "read", '{"path":"config.py"}'), say("看過了")]
    ctx, source = await record(workspace, original, ["看一下 config"])

    changed = [tool_turn("c9", "list", '{"path":"."}'), say("看過了")]
    result = await rerun(ctx, source, options=again(ctx, changed))
    comparison = compare(result)

    assert not comparison.clean
    assert comparison.turns[0].verdict == "tools"
    # 沒錄到的（新叫的）與沒用到的（原本叫的）**兩邊都要數**：只看未命中會漏掉
    # 「新版本偷偷少做了一件事」。
    assert result.replay.misses and result.replay.unused


async def test_沒錄到的呼叫會拿到一個明確的錯誤(workspace):
    original = [say("我什麼都沒做")]
    ctx, source = await record(workspace, original, ["嗨"])

    changed = [tool_turn("c9", "read", '{"path":"config.py"}'), say("讀完了")]
    result = await rerun(ctx, source, options=again(ctx, changed))

    call = result.produced.calls[0]
    assert call.is_error is True
    assert "不要重試" in call.content[0].text


async def test_回覆變了但工具一樣_只是提示(workspace):
    original = [say("debug 是關的")]
    ctx, source = await record(workspace, original, ["debug 開著嗎"])

    result = await rerun(ctx, source, options=again(ctx, [say("完全不同的一段回答內容")]))
    comparison = compare(result)

    assert comparison.turns[0].verdict == "reply"
    assert comparison.turns[0].similarity < 0.85


async def test_沒有輸入就大聲失敗(workspace):
    """挑錯 session、篩選寫錯——安靜地跑出一場空對話是最糟的結果。"""
    ctx, _ = await build(workspace, [])
    empty = from_events(
        SessionHeader(id=SessionId("空的"), version=0, created_at=0, cwd=str(workspace)),
        [],
    )

    with pytest.raises(ValueError, match="沒有可以重跑"):
        await rerun(ctx, empty)


# ── 報告 ────────────────────────────────────────────────────────────────


async def test_報告寫得出兩邊的模型(workspace):
    script = [say("好")]
    ctx, source = await record(workspace, script, ["嗨"])

    text = render(compare(await rerun(ctx, source, options=again(ctx, [say("好")]))))

    assert "replay/m" in text and "second/m2" in text
    assert "沒有差異" in text
