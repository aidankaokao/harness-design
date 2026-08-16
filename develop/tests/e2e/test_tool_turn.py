"""垂直切片（含工具）：模型呼叫工具 → 看到結果 → 再回一次。"""

import asyncio

from harness_core.core.agent import AgentOptions, AgentRegistry, CreateAgentOptions
from harness_core.core.context import Context
from harness_core.core.conversation import (
    FinishChunk,
    TextDelta,
    ToolCallDelta,
    UsageChunk,
)
from harness_core.core.ids import CallId, SessionId
from harness_core.core.loop import AgentLoop
from harness_core.core.message import TokenUsage, text_message
from harness_core.core.prompt import SystemPrompt
from harness_core.core.scope import restriction
from harness_core.core.session import SessionStore
from harness_core.core.tools import ToolRegistry, define_tool, text_content
from harness_core.core.tools.schema import object_schema
from harness_core.core.tools.types import Deny
from harness_core.seams.llm import LlmRegistry
from harness_core.seams.llm.replay import ReplayAdapter, replay_plugin


def tool_call_turn(call_id: str, name: str, arguments: str) -> list:
    return [
        TextDelta(text="我看一下"),
        ToolCallDelta(
            index=0, call_id=CallId(call_id), name=name, arguments_delta=arguments
        ),
        FinishChunk(reason="tool-calls"),
        UsageChunk(usage=TokenUsage(input=100, output=10)),
    ]


def text_turn(text: str) -> list:
    return [TextDelta(text=text), FinishChunk(reason="stop")]


def read_tool(name="read", **kw):
    async def run(args, _ctx):
        return {"content": f"{args['path']} 的內容"}

    return define_tool(
        name=name,
        description="讀檔",
        parameters=object_schema({"path": {"type": "string"}}, required=["path"]),
        output_schema=object_schema(
            {"content": {"type": "string"}}, required=["content"]
        ),
        execute=kw.pop("execute", run),
        render=lambda _a, v: text_content(v["content"]),
        **kw,
    )


async def build(script: list[list], *tools) -> tuple[Context, ReplayAdapter]:
    adapter = ReplayAdapter(script)
    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(SystemPrompt)
    ctx.use(ToolRegistry)
    ctx.use(AgentRegistry)
    ctx.use(LlmRegistry)
    ctx.use(replay_plugin, {"route": "replay", "adapter": adapter})
    ctx.use(AgentLoop)
    await ctx.start()
    for tool in tools:
        ctx.tools.register(tool)
    return ctx, adapter


async def make_agent(ctx, sid="s1"):
    return await ctx.agents.create(
        CreateAgentOptions(
            id=SessionId(sid), options=AgentOptions(provider="replay", model="m")
        )
    )


def kinds(session) -> list[str]:
    return [e.type for e in session.events]


# ── 完整的一輪 ──────────────────────────────────────────────────────────


async def test_一個_turn_兩個_step_中間跑了工具():
    ctx, _ = await build(
        [tool_call_turn("c1", "read", '{"path":"config.py"}'), text_turn("debug 是關的")],
        read_tool(),
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("config.py 的 debug 開著嗎？", id="m1"))
    await agent.when_idle()

    assert kinds(agent.session) == [
        "turn/start",
        "step/start",
        "user/message",
        "request/header",
        "assistant/chunk", "assistant/chunk", "assistant/chunk", "assistant/chunk",
        "assistant/message",
        "tool/call",
        "tool/result",
        "step/end",
        "step/start",
        "assistant/chunk", "assistant/chunk",
        "assistant/message",
        "step/end",
        "turn/end",
    ]
    # 工具還欠一次回應 → turn 繼續；一個 turn，兩個 step
    assert kinds(agent.session).count("turn/start") == 1


async def test_工具結果進了模型看到的_history():
    ctx, adapter = await build(
        [tool_call_turn("c1", "read", '{"path":"a.py"}'), text_turn("看完了")],
        read_tool(),
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 a.py", id="m1"))
    await agent.when_idle()

    # 第二次請求時，模型看得到工具結果
    second = adapter.requests[1].messages
    assert [m.role for m in second] == ["user", "assistant", "user"]
    tool_result_block = second[2].content[0]
    assert tool_result_block.call_id == CallId("c1")
    assert tool_result_block.content[0].text == "a.py 的內容"


async def test_tool_call_在執行前就寫進_log():
    ctx, _ = await build(
        [tool_call_turn("c1", "read", '{"path":"a.py"}'), text_turn("好")], read_tool()
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 a.py", id="m1"))
    await agent.when_idle()

    call_event = next(e for e in agent.session.events if e.type == "tool/call")
    result_event = next(e for e in agent.session.events if e.type == "tool/result")
    # 參數在執行前就已經定案，所以事後不能改——木已成舟
    assert call_event.data["arguments"] == '{"path":"a.py"}'
    assert call_event.seq < result_event.seq


# ── 失敗不會終止 turn ───────────────────────────────────────────────────


async def test_工具失敗仍然回到模型手上():
    async def boom(_args, _ctx):
        raise ValueError("檔案不存在")

    ctx, adapter = await build(
        [tool_call_turn("c1", "read", '{"path":"missing"}'), text_turn("那個檔不存在")],
        read_tool(execute=boom),
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 missing", id="m1"))
    await agent.when_idle()

    result_event = next(e for e in agent.session.events if e.type == "tool/result")
    assert result_event.data["is_error"] is True
    # 呼叫失敗不會結束 turn——模型看到錯誤訊息後自己決定怎麼辦
    assert agent.session.events[-1].data["reason"] == "completed"
    assert "檔案不存在" in adapter.requests[1].messages[2].content[0].content[0].text


async def test_參數是壞的_json_也物化成錯誤結果():
    ctx, _ = await build(
        [tool_call_turn("c1", "read", "{壞掉的"), text_turn("我再試一次")], read_tool()
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("讀檔", id="m1"))
    await agent.when_idle()

    result_event = next(e for e in agent.session.events if e.type == "tool/result")
    assert result_event.data["is_error"] is True
    assert agent.session.events[-1].data["reason"] == "completed"


async def test_被政策擋下的呼叫也回到模型手上():
    ctx, adapter = await build(
        [tool_call_turn("c1", "read", '{"path":"/etc/passwd"}'), text_turn("好，我不讀了")],
        read_tool(),
    )
    ctx.on("tools/pre-execute", lambda e, n: Deny("不准讀 /etc"))
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 /etc/passwd", id="m1"))
    await agent.when_idle()

    assert "不准讀 /etc" in adapter.requests[1].messages[2].content[0].content[0].text


# ── 並行排程 ────────────────────────────────────────────────────────────


async def two_calls_turn() -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId("c1"), name="read", arguments_delta='{"path":"a"}'),
        ToolCallDelta(index=1, call_id=CallId("c2"), name="read", arguments_delta='{"path":"b"}'),
        FinishChunk(reason="tool-calls"),
    ]


async def test_宣告並行的工具同時跑():
    order = []

    async def slow(args, _ctx):
        order.append(f"start:{args['path']}")
        await asyncio.sleep(0.01)
        order.append(f"end:{args['path']}")
        return {"content": args["path"]}

    ctx, _ = await build(
        [await two_calls_turn(), text_turn("兩個都讀完了")],
        read_tool(execute=slow, is_concurrency_safe=lambda _a: True),
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 a 和 b", id="m1"))
    await agent.when_idle()

    assert order == ["start:a", "start:b", "end:a", "end:b"]


async def test_沒宣告的工具一個一個跑():
    order = []

    async def slow(args, _ctx):
        order.append(f"start:{args['path']}")
        await asyncio.sleep(0.01)
        order.append(f"end:{args['path']}")
        return {"content": args["path"]}

    ctx, _ = await build([await two_calls_turn(), text_turn("好")], read_tool(execute=slow))
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 a 和 b", id="m1"))
    await agent.when_idle()

    # fail closed：誤判成並行可能撞檔案，誤判成獨佔只是慢一點
    assert order == ["start:a", "end:a", "start:b", "end:b"]


# ── conclude_turn ───────────────────────────────────────────────────────


async def test_工具宣告結束就不再開新的_step():
    async def done(args, run_ctx):
        run_ctx.conclude_turn()
        return {"content": "完成"}

    ctx, adapter = await build(
        [tool_call_turn("c1", "read", '{"path":"a"}')], read_tool(execute=done)
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("做這件事", id="m1"))
    await agent.when_idle()

    # 只跑了一個 step——模型沒有機會再回一次
    assert kinds(agent.session).count("step/start") == 1
    assert adapter.remaining == 0


# ── 延後的 context ──────────────────────────────────────────────────────


async def test_延後的_context_排在工具結果之後():
    extra = text_message("順帶一提：這個檔最近改過", id="x1")

    async def run(args, run_ctx):
        run_ctx.defer_context(extra)
        return {"content": "內容"}

    ctx, adapter = await build(
        [tool_call_turn("c1", "read", '{"path":"a"}'), text_turn("好")],
        read_tool(execute=run),
    )
    agent = await make_agent(ctx)

    agent.followup(text_message("讀 a", id="m1"))
    await agent.when_idle()

    # call 與 result 的相鄰關係不被打斷：context 排在結果之後
    texts = [m.text for m in agent.session.derive_messages()]
    assert texts == ["讀 a", "我看一下", "", "順帶一提：這個檔最近改過", "好"]


# ── scope 的工具集 ──────────────────────────────────────────────────────


async def test_agent_看不到被_restrict_掉的工具():
    ctx, adapter = await build(
        [tool_call_turn("c1", "write", "{}"), text_turn("好")],
        read_tool(),
        read_tool(name="write"),
    )

    def setup(agent_ctx):
        ctx.tools.restrict(restriction(allow=["read"]), agent_ctx.scope)

    agent = await ctx.agents.create(
        CreateAgentOptions(
            id=SessionId("s1"),
            options=AgentOptions(provider="replay", model="m"),
            setup=setup,
        )
    )
    agent.followup(text_message("寫檔", id="m1"))
    await agent.when_idle()

    # prompt 裡看不到
    assert [t.name for t in adapter.requests[0].tools] == ["read"]
    # 叫了也拒絕——兩者完全一致
    result_event = next(e for e in agent.session.events if e.type == "tool/result")
    assert result_event.data["is_error"] is True
