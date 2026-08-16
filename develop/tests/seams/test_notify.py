"""通知接縫（`ctx.notify`）：註冊表、寫檔 provider、`notify` 工具。

無人值守的 turn 沒有人在看畫面，所以這條接縫是它的**輸出裝置**——這批測試的重點
是「送不出去的時候會不會有人知道」，跟「送得出去」一樣重要。
"""

from datetime import datetime
from pathlib import Path

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
from harness_core.seams.notify.outbox import FileOutbox, OutboxConfig, outbox_plugin
from harness_core.seams.world import WorldError
from harness_core.seams.notify.registry import NotifyRegistry
from harness_core.seams.notify.types import NotifyChannel, NotifyError, Notification
from harness_core.seams.llm.replay import ReplayAdapter

REPLAY = AgentOptions(provider="replay", model="m")
FIXED = datetime(2026, 8, 15, 8, 0, 0)


class Recorder(NotifyChannel):
    """收下來就好，測試用。"""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[Notification, tuple[str, ...]]] = []
        self._fail = fail

    @property
    def description(self) -> str:
        return "測試用"

    async def send(self, message, attachments=()):
        if self._fail:
            raise NotifyError("信箱塞爆了")
        self.sent.append((message, attachments))
        return "已送出"


@pytest.fixture
def dirs(tmp_path):
    """工作區與收件匣**平行不巢狀**——收件匣落進工作區，agent 就能回頭讀自己寄出去的東西。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return workspace, tmp_path / "state"


# ── 註冊表 ──────────────────────────────────────────────────────────────


async def test_送到指定的管道():
    registry = NotifyRegistry(_FakeCtx())
    a, b = Recorder(), Recorder()
    registry.register("給主管", a)
    registry.register("給群組", b)

    await registry.send("給群組", Notification(subject="日報", body="一切正常"))

    assert not a.sent
    assert b.sent[0][0].subject == "日報"


async def test_沒有這條管道時把有哪些列出來():
    """模型拼錯名字時，這句話就是它自我修正的全部依據。"""
    registry = NotifyRegistry(_FakeCtx())
    registry.register("給主管", Recorder())

    with pytest.raises(NotifyError, match="給主管"):
        await registry.send("給老闆", Notification(subject="", body=""))


async def test_送不出去要往上拋不能吞掉():
    """無人值守的 turn 沒有人會發現信沒寄出去，而「報告沒寄來」跟「今天沒異常」
    在收件匣裡長得一模一樣。"""
    registry = NotifyRegistry(_FakeCtx())
    registry.register("壞掉的", Recorder(fail=True))

    with pytest.raises(NotifyError, match="塞爆"):
        await registry.send("壞掉的", Notification(subject="", body=""))


def test_名稱不能重複():
    registry = NotifyRegistry(_FakeCtx())
    registry.register("x", Recorder())

    with pytest.raises(NotifyError, match="已經註冊"):
        registry.register("x", Recorder())


# ── 寫檔 provider ───────────────────────────────────────────────────────


async def test_寫成一個看得懂的檔案(tmp_path):
    outbox = FileOutbox(OutboxConfig(name="o", directory=tmp_path / "outbox", clock=lambda: FIXED))

    receipt = await outbox.send(
        Notification(subject="日報", body="不良率 2.3%", attachments=("report.md",)),
        (str(tmp_path / "ws" / "report.md"),),
    )

    written = (tmp_path / "outbox" / "20260815-080000-001.txt").read_text(encoding="utf-8")
    assert "主旨：日報" in written
    assert "不良率 2.3%" in written
    assert "report.md" in written
    assert "20260815-080000-001" in receipt


async def test_同一秒送兩則都留得下來(tmp_path):
    """掉一則通知比檔名醜難察覺得多。"""
    outbox = FileOutbox(OutboxConfig(name="o", directory=tmp_path / "outbox", clock=lambda: FIXED))

    await outbox.send(Notification(subject="一", body=""))
    await outbox.send(Notification(subject="二", body=""))

    assert len(list((tmp_path / "outbox").glob("*.txt"))) == 2


async def test_寫不進去要說是哪個目錄(tmp_path):
    blocked = tmp_path / "檔案不是目錄"
    blocked.write_text("x", encoding="utf-8")
    outbox = FileOutbox(OutboxConfig(name="o", directory=blocked / "outbox"))

    with pytest.raises(NotifyError, match="outbox"):
        await outbox.send(Notification(subject="", body=""))


# ── 工具（Consumer）────────────────────────────────────────────────────


async def build(dirs, script, **kw):
    workspace, state = dirs
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        persistence=False,
        state_dir=state,
        # notify 預設**不在全域工具集**裡；這幾個測試測的正是那個工具本身。
        notify_tool=True,
        **kw,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    return ctx, config


def call(name: str, arguments: str) -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId("c1"), name=name, arguments_delta=arguments),
        FinishChunk(reason="tool-calls"),
    ]


async def test_agent_送得出通知(dirs):
    workspace, state = dirs
    ctx, config = await build(
        dirs,
        [
            call("notify", '{"channel":"outbox","subject":"日報","body":"一切正常"}'),
            [TextDelta(text="寄出去了"), FinishChunk(reason="stop")],
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("把日報寄出去", id="m1"))
    await agent.when_idle()

    written = list((state / "outbox").glob("*.txt"))
    assert len(written) == 1
    assert "一切正常" in written[0].read_text(encoding="utf-8")


async def test_附件不能逃出工作區(dirs):
    """模型附一個 /etc/passwd 就把它寄出去了。"""
    workspace, state = dirs
    ctx, config = await build(
        dirs,
        [
            call(
                "notify",
                '{"channel":"outbox","subject":"x","body":"y","attachments":["../../etc/passwd"]}',
            ),
            [TextDelta(text="失敗了"), FinishChunk(reason="stop")],
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("寄出去", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert result.data["is_error"] is True
    assert not list((state / "outbox").glob("*.txt"))


async def test_工具描述裡有管道清單(dirs):
    """模型靠這份清單決定要用哪一條——寫在描述裡它才看得到。"""
    ctx, _ = await build(dirs, [])

    schema = next(t for t in ctx.tools.schemas() if t.name == "notify")

    assert "outbox" in schema.description
    assert schema.parameters["properties"]["channel"]["enum"] == ["outbox"]


async def test_一條管道都沒有就不註冊工具(dirs):
    """enum 是空陣列的參數只會讓模型每次呼叫都失敗。"""
    ctx, _ = await build(dirs, [], outbox=False)

    assert [t.name for t in ctx.tools.schemas() if t.name == "notify"] == []


async def test_預設不在全域工具集裡(dirs):
    """**工具只要在手邊模型就會用。** 實測時它為了回報一個自己搞出來的路徑錯誤，
    主動發了兩封通知——本機收件匣無害，接上真的 SMTP 就是自作主張的信寄出去了。"""
    workspace, state = dirs
    from harness_core.app.compose import compose

    ctx = await compose(
        AppConfig(
            workspace=workspace,
            provider="replay",
            model="m",
            routes={},
            persistence=False,
            compaction=False,
            state_dir=state,
        )
    )

    assert "notify" not in [t.name for t in ctx.tools.schemas()]
    assert ctx.has("notify")  # 管道還在，只是模型碰不到
    await ctx.dispose()


async def test_收件匣不能放在工作區裡(dirs):
    """agent 讀得到工作區的任何檔案，那它就能回頭讀自己寄出去的東西（也能改）。"""
    workspace, _ = dirs
    ctx, _ = await build(dirs, [])

    with pytest.raises(WorldError, match="工作區"):
        outbox_plugin(ctx, OutboxConfig(name="裡面", directory=workspace / "outbox"))


class _FakeCtx:
    """`Service` 只用到 ``emit`` 與 ``effect``；註冊表的測試不需要整個 context。"""

    def emit(self, *_args, **_kw) -> None:
        pass

    def effect(self, disposer):
        return disposer
