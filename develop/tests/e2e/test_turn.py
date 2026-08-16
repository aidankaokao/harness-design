"""垂直切片：組裝 → 跑一個 turn → 檢查 log。

用 replay provider，不打網路。
"""

import pytest

from harness_core.core.agent import (
    AgentOptions,
    AgentRegistry,
    CancelCause,
    CreateAgentOptions,
    Enter,
    Reject,
)
from harness_core.core.context import Context
from harness_core.core.conversation import (
    FinishChunk,
    TextDelta,
    ToolSchema,
    UsageChunk,
)
from harness_core.core.ids import SessionId
from harness_core.core.loop import AgentLoop
from harness_core.core.message import TokenUsage, text_message
from harness_core.core.prompt import (
    AssembleContext,
    PERSONA_ORDER,
    SystemPrompt,
    dynamic_context,
    section,
)
from harness_core.core.session import SessionStore
from harness_core.seams.llm import LlmRegistry
from harness_core.seams.llm.replay import ReplayAdapter, replay_plugin


def turn_of(text: str) -> list:
    return [
        TextDelta(text=text),
        UsageChunk(usage=TokenUsage(input=100, output=10)),
        FinishChunk(reason="stop"),
    ]


async def build(script: list[list], **kw) -> tuple[Context, ReplayAdapter]:
    adapter = ReplayAdapter(script)
    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(SystemPrompt)
    ctx.use(AgentRegistry)
    ctx.use(LlmRegistry)
    ctx.use(replay_plugin, {"route": "replay", "adapter": adapter})
    ctx.use(AgentLoop)
    await ctx.start()
    return ctx, adapter


async def make_agent(ctx: Context, sid: str = "s1", **kw):
    return await ctx.agents.create(
        CreateAgentOptions(
            id=SessionId(sid),
            options=AgentOptions(provider="replay", model="m", **kw),
        )
    )


def kinds(session) -> list[str]:
    return [e.type for e in session.events]


# ── 最小的一輪 ──────────────────────────────────────────────────────────


async def test_跑通一個_turn():
    ctx, _ = await build([turn_of("你好")])
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert kinds(agent.session) == [
        "turn/start",
        "step/start",
        "user/message",
        "request/header",
        "assistant/chunk",
        "assistant/chunk",
        "assistant/chunk",
        "assistant/message",
        "step/end",
        "turn/end",
    ]
    assert [m.text for m in agent.session.derive_messages()] == ["嗨", "你好"]
    assert agent.status == "idle"


async def test_turn_以_completed_收尾():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert agent.session.events[-1].data == {"turn": 1, "reason": "completed"}


async def test_三則排隊的提問跑三個_turn():
    ctx, _ = await build([turn_of("一"), turn_of("二"), turn_of("三")])
    agent = await make_agent(ctx)

    for i in range(1, 4):
        agent.followup(text_message(f"問題{i}", id=f"m{i}"))
    await agent.when_idle()

    # 每則提問是自己的一個 turn——claim 在 turn 邊界只拿一則
    assert kinds(agent.session).count("turn/start") == 3
    assert [m.text for m in agent.session.derive_messages()] == [
        "問題1", "一", "問題2", "二", "問題3", "三",
    ]


async def test_usage_跟著_assistant_message_一起記():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    (event,) = [e for e in agent.session.events if e.type == "assistant/message"]
    assert event.data["usage"] == {"input": 100, "output": 10, "cached_input": 0}
    # chunk 的 seq 被記下來，重播才還原得出打字效果
    assert len(event.source_event_seqs) == 3


# ── prompt 組裝 ─────────────────────────────────────────────────────────


async def test_section_進_system_prompt():
    ctx, adapter = await build([turn_of("好")])
    ctx.system_prompt.section(section("persona", PERSONA_ORDER, "你是一個嚴格的審查員。"))
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert adapter.requests[0].system == "你是一個嚴格的審查員。"


async def test_section_依_order_串接():
    ctx, adapter = await build([turn_of("好")])
    ctx.system_prompt.section(section("b", 10, "第二"))
    ctx.system_prompt.section(section("a", -100, "第一"))
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert adapter.requests[0].system == "第一\n\n第二"


async def test_context_進對話_log_而不是_system_prompt():
    ctx, adapter = await build([turn_of("好")])
    ctx.system_prompt.context(dynamic_context("time", 0, "現在時間 14:23"))
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    # 放進 system prompt 會弄壞 prompt cache 的前綴——它必須進對話 log
    assert adapter.requests[0].system is None
    sources = [
        e.data["source"]["kind"]
        for e in agent.session.events
        if e.type == "user/message"
    ]
    assert sources == ["user", "runtime-context"]


async def test_沒變的_context_不重複記():
    ctx, _ = await build([turn_of("一"), turn_of("二")])
    ctx.system_prompt.context(dynamic_context("cwd", 0, "工作目錄 /proj"))
    agent = await make_agent(ctx)

    agent.followup(text_message("問題1", id="m1"))
    await agent.when_idle()
    agent.followup(text_message("問題2", id="m2"))
    await agent.when_idle()

    # 每個 step 都塞一次的話，log 會被重複訊息灌爆
    contexts = [
        e for e in agent.session.events
        if e.type == "user/message" and e.data["source"]["kind"] == "runtime-context"
    ]
    assert len(contexts) == 1


async def test_變數插值():
    ctx, adapter = await build([turn_of("好")])
    ctx.system_prompt.variable("user_name", lambda _a: "Aidan")
    ctx.system_prompt.section(section("greet", 0, "使用者叫做 {{user_name}}。"))
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert adapter.requests[0].system == "使用者叫做 Aidan。"


async def test_工具_schema_進請求():
    ctx, adapter = await build([turn_of("好")])
    schema = ToolSchema(name="read", description="讀檔", parameters={"type": "object"})
    ctx.system_prompt.tools(lambda _a: [schema])
    agent = await make_agent(ctx)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert adapter.requests[0].tools == (schema,)


# ── request/header ──────────────────────────────────────────────────────


async def test_header_只在變了才記():
    ctx, _ = await build([turn_of("一"), turn_of("二")])
    agent = await make_agent(ctx)

    agent.followup(text_message("問題1", id="m1"))
    await agent.when_idle()
    agent.followup(text_message("問題2", id="m2"))
    await agent.when_idle()

    headers = [e for e in agent.session.events if e.type == "request/header"]
    assert len(headers) == 1
    assert headers[0].data["reason"] == "initial"


async def test_工具集變了就記一筆新的_header():
    ctx, _ = await build([turn_of("一"), turn_of("二")])
    agent = await make_agent(ctx)
    agent.followup(text_message("問題1", id="m1"))
    await agent.when_idle()

    schema = ToolSchema(name="read", description="讀檔", parameters={"type": "object"})
    ctx.system_prompt.tools(lambda _a: [schema])
    agent.followup(text_message("問題2", id="m2"))
    await agent.when_idle()

    headers = [e for e in agent.session.events if e.type == "request/header"]
    assert [h.data["reason"] for h in headers] == ["initial", "change"]
    # 「模型當時看得到哪些工具」三個月後查得出來
    assert headers[1].data["header"]["tools"][0]["name"] == "read"


# ── pre-step 攔截 ───────────────────────────────────────────────────────


async def test_pre_step_可以拒絕_turn_開了又關但沒有_step():
    ctx, adapter = await build([])
    agent = await make_agent(ctx)

    async def block(_payload, _next):
        return Reject()

    ctx.on("agent/pre-step", block)
    agent.followup(text_message("刪掉 /etc", id="m1"))
    await agent.when_idle()

    # 「使用者確實送過，但被擋」——只有 step 那層的話這件事無處可記
    assert kinds(agent.session) == ["turn/start", "turn/end"]
    assert agent.session.events[-1].data["reason"] == "blocked"
    assert adapter.remaining == 0


async def test_pre_step_可以改寫進入的訊息():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)

    async def rewrite(_payload, _next):
        return Enter(messages=(text_message("被改寫過的", id="rewritten"),))

    ctx.on("agent/pre-step", rewrite)
    agent.followup(text_message("原始", id="m1"))
    await agent.when_idle()

    assert agent.session.derive_messages()[0].text == "被改寫過的"


async def test_pre_step_呼叫_next_保留原本的訊息():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)
    seen = []

    async def observe(payload, next_):
        seen.append(payload["turn"])
        return await next_()

    ctx.on("agent/pre-step", observe)
    agent.followup(text_message("原始", id="m1"))
    await agent.when_idle()

    assert seen == [1]
    assert agent.session.derive_messages()[0].text == "原始"


# ── turn-stopping：資料決定，不是投票 ───────────────────────────────────


async def test_listener_用_steer_讓_turn_繼續():
    ctx, _ = await build([turn_of("第一步"), turn_of("第二步")])
    agent = await make_agent(ctx)
    fired = []

    async def keep_going(a, turn):
        if not fired:
            fired.append(turn)
            a.steer(text_message("測試還沒跑", id="steer1"))

    ctx.on("agent/turn-stopping", keep_going)
    agent.followup(text_message("改一下", id="m1"))
    await agent.when_idle()

    # 一個 turn 兩個 step，而且異議本身進了模型的 context
    assert kinds(agent.session).count("turn/start") == 1
    assert kinds(agent.session).count("step/start") == 2
    assert [m.text for m in agent.session.derive_messages()] == [
        "改一下", "第一步", "測試還沒跑", "第二步",
    ]


async def test_沒有人異議就收工():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)
    ctx.on("agent/turn-stopping", lambda a, t: None)

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert kinds(agent.session).count("step/start") == 1


# ── inbox ───────────────────────────────────────────────────────────────


async def test_inject_不叫醒_driver():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)

    agent.inject(text_message("檔案變更通知", id="ctx1"))
    await agent.when_idle()

    # 存個檔就讓 agent 動起來是荒謬的
    assert agent.session.events == ()
    assert agent.status == "idle"


async def test_injected_context_在下次被叫醒時一起帶上():
    ctx, _ = await build([turn_of("好")])
    agent = await make_agent(ctx)

    agent.inject(text_message("檔案變更通知", id="ctx1"))
    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert [m.text for m in agent.session.derive_messages()] == [
        "檔案變更通知", "嗨", "好",
    ]


async def test_重複的_message_id_被拒():
    ctx, _ = await build([])
    agent = await make_agent(ctx)
    agent.inject(text_message("a", id="dup"))

    with pytest.raises(Exception):
        agent.inject(text_message("b", id="dup"))


# ── 生命週期 ────────────────────────────────────────────────────────────


async def test_agent_created_與_status_事件():
    ctx, _ = await build([turn_of("好")])
    statuses = []
    created = []
    ctx.on("agent/created", lambda a: created.append(a.id))
    ctx.on("agent/status", lambda a, s: statuses.append(s))

    agent = await make_agent(ctx)
    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert created == [SessionId("s1")]
    assert statuses == ["running", "idle"]


async def test_session_start_只發一次():
    ctx, _ = await build([turn_of("一"), turn_of("二")])
    agent = await make_agent(ctx)
    starts = []
    ctx.on("agent/session-start", lambda a, src: starts.append(src))

    agent.followup(text_message("問題1", id="m1"))
    await agent.when_idle()
    agent.followup(text_message("問題2", id="m2"))
    await agent.when_idle()

    assert starts == ["startup"]


async def test_setup_在發布前組出_scoped_世界():
    ctx, adapter = await build([turn_of("好")])
    ctx.system_prompt.section(section("persona", PERSONA_ORDER, "通用助理"))

    def setup(agent_ctx):
        # 同名的 scope 註冊蓋掉 global——這就是「換人格」
        ctx.system_prompt.section(
            section("persona", PERSONA_ORDER, "嚴格的審查員"), scope=agent_ctx.scope
        )

    agent = await ctx.agents.create(
        CreateAgentOptions(
            id=SessionId("s1"),
            options=AgentOptions(provider="replay", model="m"),
            setup=setup,
        )
    )
    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert adapter.requests[0].system == "嚴格的審查員"


async def test_setup_失敗會回滾不留半成品():
    ctx, _ = await build([])

    def broken(_agent_ctx):
        raise ValueError("setup 爆炸")

    with pytest.raises(ValueError):
        await ctx.agents.create(
            CreateAgentOptions(
                id=SessionId("s1"),
                options=AgentOptions(provider="replay", model="m"),
                setup=broken,
            )
        )

    assert ctx.agents.get(SessionId("s1")) is None
    assert ctx.sessions.get(SessionId("s1")) is None


async def test_取消會中止_turn_並記_aborted():
    import asyncio

    slow = ReplayAdapter([[TextDelta(text="慢")]])
    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(SystemPrompt)
    ctx.use(AgentRegistry)
    ctx.use(LlmRegistry)
    ctx.use(replay_plugin, {"route": "replay", "adapter": slow})
    ctx.use(AgentLoop)
    await ctx.start()

    async def stall(_req, next_):
        await next_()

        async def never():
            await asyncio.sleep(10)
            yield TextDelta(text="不會到這")

        return never()

    ctx.on("llm/stream", stall)
    agent = await make_agent(ctx)
    agent.followup(text_message("嗨", id="m1"))
    await asyncio.sleep(0.01)

    agent.cancel(CancelCause(kind="user"))
    await agent.when_idle()

    assert agent.session.events[-1].data["reason"] == "aborted"
    assert agent.status == "idle"


# ── 失敗 ────────────────────────────────────────────────────────────────


async def test_模型失敗記進_turn_end_並發_agent_error():
    ctx, _ = await build([])  # 腳本是空的 → provider 會拋錯
    agent = await make_agent(ctx)
    errors = []
    ctx.on("agent/error", lambda a, t, e: errors.append(e))

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    last = agent.session.events[-1]
    assert last.data["reason"] == "error"
    assert last.data["error"]["code"] == "PROVIDER_ERROR"
    assert len(errors) == 1
    assert agent.status == "idle"


async def test_沒設定_provider_就失敗():
    ctx, _ = await build([turn_of("好")])
    agent = await ctx.agents.create(
        CreateAgentOptions(id=SessionId("s1"), options=AgentOptions())
    )
    errors = []
    ctx.on("agent/error", lambda a, t, e: errors.append(e))

    agent.followup(text_message("嗨", id="m1"))
    await agent.when_idle()

    assert len(errors) == 1


# ── turn 邊界的語意（一個被舊規則掩蓋過的 bug）─────────────────────────


async def test_next_turn_的訊息不會延長當前_turn():
    ctx, _ = await build([turn_of("一"), turn_of("二")])
    agent = await make_agent(ctx)

    # 兩則都在第一個 turn 開始前就排好
    agent.followup(text_message("問題1", id="m1"))
    agent.followup(text_message("問題2", id="m2"))
    await agent.when_idle()

    # 每則提問是自己的一個 turn；不會被塞進同一個 turn 的第二個 step
    assert kinds(agent.session).count("turn/start") == 2
    assert kinds(agent.session).count("step/start") == 2


async def test_steer_延長當前_turn_而不是開新的():
    ctx, _ = await build([turn_of("一"), turn_of("二")])
    agent = await make_agent(ctx)
    fired = []

    async def steer_once(payload, next_):
        if not fired:
            fired.append(1)
            payload["agent"].steer(text_message("等等", id="s1"))
        return await next_()

    ctx.on("agent/pre-step", steer_once)
    agent.followup(text_message("問題", id="m1"))
    await agent.when_idle()

    # next-step 延長同一個 turn
    assert kinds(agent.session).count("turn/start") == 1
    assert kinds(agent.session).count("step/start") == 2
