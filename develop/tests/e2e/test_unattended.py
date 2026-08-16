"""無人值守的 turn：排程觸發、沒有人可以按核可。

這批測試的核心問題是**「沒有人在的時候，安全性靠什麼」**。答案不是「開到 allow」，
是預先授權；而預先授權只能跳過「問人」，翻不掉任何一道拒絕。

見 `docs/scheduled-report-design.md` §4。
"""

from datetime import datetime

import pytest

from harness_core.app.compose import compose
from harness_core.app.config import AppConfig
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.agent import AgentOptions
from harness_core.core.ids import CallId
from harness_core.seams.llm.replay import ReplayAdapter
from harness_core.seams.scheduler.interval import _until_next
from harness_core.seams.scheduler.types import Job, SchedulerError

FIXED = datetime(2026, 8, 15, 8, 0, 0)


def call(name: str, arguments: str, call_id: str = "c1") -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId(call_id), name=name, arguments_delta=arguments),
        FinishChunk(reason="tool-calls"),
    ]


def say(text: str) -> list:
    return [TextDelta(text=text), FinishChunk(reason="stop")]


@pytest.fixture
def dirs(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "config.py").write_text("debug = False\n", encoding="utf-8")
    return workspace, tmp_path / "state"


async def build(dirs, script, job, **kw):
    workspace, state = dirs
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_title=False,
        persistence=False,
        state_dir=state,
        jobs=(job,),
        # 核可**故意用 cli 且不自動放行**：無人值守如果會問人，這裡就會卡死，
        # 測試也就抓得到。
        approval="cli",
        auto_approve=False,
        **kw,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    # job 跑完 agent 就被拆掉，session 也跟著離開 store——**那是對的行為**，
    # 所以想看事件只能在它發生的當下收。
    events: list = []
    ctx.on("session/event", lambda _session, event: events.append(event))
    return ctx, events


def job_with(**kw) -> Job:
    base = dict(
        id="daily",
        prompt="查一下昨天的狀況",
        every_seconds=3600,
        route="replay",
        model="m",
    )
    base.update(kw)
    return Job(**base)


# ── 跑得起來 ────────────────────────────────────────────────────────────


async def test_排程跑得完一個_turn(dirs):
    ctx, _events = await build(dirs, [say("昨天一切正常")], job_with(allow=()))

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is True
    assert run.reason == "completed"
    assert run.session_id.startswith("job-daily-")


async def test_白名單內的工具不用問人就能用(dirs):
    """`ask` 模式在早上八點等於整輪卡死到你上班。"""
    ctx, _events = await build(
        dirs,
        [call("read", '{"path":"config.py"}'), say("看過了")],
        job_with(allow=("read",)),
        # 這個模式下 read 本來就不必問；重點是它跑得完，沒有停在核可上。
        permission_mode="ask",
    )

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is True


async def test_要問人的工具被預先授權蓋過去(dirs):
    """寫檔在 ask 模式下要問人。無人值守時「問人」不是一個選項——
    白名單就是那個授權來源。"""
    workspace, _ = dirs
    ctx, _events = await build(
        dirs,
        [call("write", '{"path":"out.txt","content":"ok"}'), say("寫好了")],
        job_with(allow=("write",)),
        permission_mode="ask",
    )

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is True
    assert (workspace / "out.txt").read_text(encoding="utf-8") == "ok"


# ── 授權的邊界 ──────────────────────────────────────────────────────────


async def test_白名單外的工具看不見(dirs):
    """看不見比被拒絕好：模型不會浪費一輪去試一個註定失敗的呼叫。

    這裡驗的是 scope 收窄那一層——工具在這個 agent 眼裡根本不存在，
    所以錯誤是「沒有工具」而不是「被拒絕」。"""
    ctx, events = await build(
        dirs,
        [call("bash", '{"command":"ls"}'), say("算了")],
        job_with(allow=("read",)),
    )

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is True
    result = next(e for e in events if e.type == "tool/result")
    assert "沒有工具" in result.data["content"][0]["text"]


async def test_空白名單就是一個工具都不能用(dirs):
    """fail closed：沒宣告不等於「全部都可以」。"""
    ctx, events = await build(
        dirs, [call("read", '{"path":"config.py"}'), say("算了")], job_with(allow=())
    )

    run = await ctx.scheduler.trigger("daily")

    result = next(e for e in events if e.type == "tool/result")
    assert result.data["is_error"] is True
    assert run.ok is True  # turn 本身跑完了，只是工具被擋


async def test_預先授權翻不掉守衛的拒絕(dirs):
    """**不變式 #4 在無人值守下同樣成立。**

    read-only 模式擋寫入是一道守衛。白名單只能跳過「問人」，不能把拒絕變成放行——
    否則排程就成了繞過所有權限政策的後門。
    """
    workspace, _ = dirs
    ctx, events = await build(
        dirs,
        [call("write", '{"path":"x.txt","content":"y"}'), say("被擋了")],
        job_with(allow=("write",)),
        permission_mode="read-only",
    )

    await ctx.scheduler.trigger("daily")

    result = next(e for e in events if e.type == "tool/result")
    assert result.data["is_error"] is True
    assert not (workspace / "x.txt").exists()


# ── 失敗要有人知道 ──────────────────────────────────────────────────────


async def test_跑失敗會發通知(dirs):
    """「報告沒寄來」跟「今天沒異常」在收件匣裡長得一模一樣。"""
    workspace, state = dirs
    # 腳本是空的 → 第一次請求就爆（重播腳本用完了）→ turn 以 error 收尾
    ctx, _events = await build(dirs, [], job_with(allow=(), notify_on_error="outbox"))

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is False
    written = list((state / "outbox").glob("*.txt"))
    assert len(written) == 1
    body = written[0].read_text(encoding="utf-8")
    assert "[排程失敗] daily" in body
    assert "查一下昨天的狀況" in body  # 指示內容一起帶上，才知道是哪一個壞了


async def test_沒設失敗通知也不會炸掉排程器(dirs):
    ctx, _events = await build(dirs, [], job_with(allow=()))

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is False


# ── 生命週期 ────────────────────────────────────────────────────────────


async def test_跑完就把_agent_拆掉(dirs):
    """不拆的話每天多一個活的 agent 掛在記憶體裡，它的 scoped 註冊也會一直留著。"""
    ctx, _events = await build(dirs, [say("好")], job_with(allow=()))

    await ctx.scheduler.trigger("daily")

    assert ctx.agents.list() == []


async def test_每次執行的_session_id_帶時戳(dirs):
    """每次執行是自己的一場對話，不是接續上一次——排程的第 N 次跟第 1 次沒有關係。"""
    ctx, _events = await build(dirs, [say("一")], job_with(allow=()))

    run = await ctx.scheduler.trigger("daily")

    assert run.session_id.startswith("job-daily-")
    assert len(run.session_id) > len("job-daily-")


# ── job 設定 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "kw, message",
    [
        ({"every_seconds": None, "at": None}, "剛好指定一種"),
        ({"every_seconds": 60, "at": "08:00"}, "剛好指定一種"),
        ({"every_seconds": -1, "at": None}, "大於 0"),
        ({"every_seconds": None, "at": "25:00"}, "HH:MM"),
        ({"prompt": "  ", "every_seconds": 60, "at": None}, "沒有 prompt"),
    ],
)
def test_設定錯要大聲失敗(kw, message):
    """排程最糟的失敗模式是「設好了，然後每天安靜地什麼都沒發生」。"""
    with pytest.raises(SchedulerError, match=message):
        job_with(**kw).validate()


async def test_沒有這個_job_時把有哪些列出來(dirs):
    ctx, _events = await build(dirs, [], job_with(allow=()))

    with pytest.raises(SchedulerError, match="daily"):
        await ctx.scheduler.trigger("weekly")


def test_每日時間算得出下一次():
    # 早上七點時，八點是今天的
    assert _until_next(datetime(2026, 8, 15, 7, 0), "08:00") == 3600
    # 早上九點時，八點是明天的
    assert _until_next(datetime(2026, 8, 15, 9, 0), "08:00") == 23 * 3600


def test_剛好到點不會回零():
    """回 0 的話迴圈會在同一秒連跑好幾次。"""
    assert _until_next(datetime(2026, 8, 15, 8, 0), "08:00") == 24 * 3600


# ── notify：預設不在全域，白名單才給 ────────────────────────────────────


async def test_job_白名單寫了_notify_就拿得到(dirs):
    """notify 不在全域工具集裡（它會把東西送出系統之外），但無人值守的 turn 需要它
    當輸出裝置——所以由**預先授權**在那個 agent 自己的 scope 註冊進去。"""
    workspace, state = dirs
    ctx, _events = await build(
        dirs,
        [
            call("notify", '{"channel":"outbox","subject":"日報","body":"一切正常"}'),
            say("寄出去了"),
        ],
        job_with(allow=("notify",)),
    )

    run = await ctx.scheduler.trigger("daily")

    assert run.ok is True
    written = list((state / "outbox").glob("*.txt"))
    assert len(written) == 1
    assert "一切正常" in written[0].read_text(encoding="utf-8")


async def test_job_沒寫_notify_就看不到它(dirs):
    """**看不見比被拒絕好**——模型不會浪費一輪去試一個註定失敗的呼叫。"""
    ctx, events = await build(
        dirs,
        [call("notify", '{"channel":"outbox","subject":"x","body":"y"}'), say("算了")],
        job_with(allow=("read",)),
    )

    await ctx.scheduler.trigger("daily")

    result = next(e for e in events if e.type == "tool/result")
    assert "沒有工具" in result.data["content"][0]["text"]


async def test_互動的_agent_拿不到_job_的_notify(dirs):
    """scope 註冊只影響那一個 agent。跑完 job 之後，一般對話仍然看不到 notify。"""
    from harness_core.app.compose import create_agent

    ctx, _events = await build(dirs, [say("好")], job_with(allow=("notify",)))
    await ctx.scheduler.trigger("daily")

    agent = await create_agent(ctx, _config_of(ctx), options=AgentOptions("replay", "m"))

    assert "notify" not in [t.name for t in ctx.tools.schemas(agent)]


def _config_of(ctx):
    from harness_core.app.config import AppConfig

    return AppConfig(workspace=ctx.world.workspace_root, provider="replay", model="m")
