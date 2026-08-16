import asyncio

import pytest

from harness_core.core.context import Context
from harness_core.core.ids import CallId
from harness_core.core.message import TextBlock, text_message
from harness_core.core.prompt import SystemPrompt
from harness_core.core.scope import restriction
from harness_core.core.tools import ToolRegistry, define_tool, text_content
from harness_core.core.tools.schema import object_schema
from harness_core.core.tools.types import (
    Accept,
    Allow,
    Ask,
    Block,
    Deny,
    ToolCallRequest,
    ToolError,
    ToolResultProjection,
)

ECHO_PARAMS = object_schema({"text": {"type": "string"}}, required=["text"])


def echo_tool(name="echo", **kw):
    async def run(args, _ctx):
        return {"echoed": args["text"]}

    return define_tool(
        name=name,
        description="回聲",
        parameters=ECHO_PARAMS,
        output_schema=object_schema({"echoed": {"type": "string"}}, required=["echoed"]),
        execute=kw.pop("execute", run),
        render=lambda _a, v: text_content(v["echoed"]),
        **kw,
    )


async def build(*tools) -> Context:
    ctx = Context()
    ctx.use(SystemPrompt)
    ctx.use(ToolRegistry)
    await ctx.start()
    for tool in tools:
        ctx.tools.register(tool)
    return ctx


async def call(ctx, name="echo", args=None, agent=None):
    return await ctx.tools.execute(
        ToolCallRequest(
            call_id=CallId("c1"), name=name, arguments=args or {"text": "嗨"}, agent=agent
        )
    )


# ── 註冊與可見性 ────────────────────────────────────────────────────────


async def test_schemas_只投影模型看得到的欄位():
    ctx = await build(echo_tool(timeout_seconds=5))

    (schema,) = ctx.tools.schemas()

    # execute / timeout / 並行分類 / 呈現器絕不可以流到 wire 上
    assert schema.name == "echo"
    assert schema.description == "回聲"
    assert schema.parameters == ECHO_PARAMS
    assert not hasattr(schema, "execute")


async def test_工具_schema_自動流進_prompt():
    ctx = await build(echo_tool())

    assembly = await ctx.system_prompt.assemble()

    assert [t.name for t in assembly.tools] == ["echo"]


async def test_dispose_之後_prompt_立刻沒有它():
    ctx = await build()
    dispose = ctx.tools.register(echo_tool())
    assert len((await ctx.system_prompt.assemble()).tools) == 1

    dispose()

    # 組裝每個 step 重跑一次，所以不需要通知任何人
    assert (await ctx.system_prompt.assemble()).tools == ()


async def test_無效的_schema_在註冊時就被拒():
    ctx = await build()
    bad = define_tool(
        name="bad",
        description="",
        parameters={"type": "object", "pattern": "^x$"},  # 不支援的關鍵字
        output_schema={"type": "string"},
        execute=lambda a, c: None,
    )

    with pytest.raises(ToolError) as exc:
        ctx.tools.register(bad)

    # 不支援的關鍵字一律拒絕，不是接受了然後不強制執行
    assert "pattern" in str(exc.value)


async def test_重複的工具名被拒():
    ctx = await build(echo_tool())

    with pytest.raises(ToolError):
        ctx.tools.register(echo_tool())


# ── 執行成功 ────────────────────────────────────────────────────────────


async def test_跑通一次工具呼叫():
    ctx = await build(echo_tool())

    result = await call(ctx)

    assert result.is_error is False
    assert result.value == {"echoed": "嗨"}
    assert result.content == (TextBlock(text="嗨"),)


async def test_不認得的工具回_unknown_tool():
    ctx = await build()

    result = await call(ctx, name="不存在")

    assert result.is_error and result.code == "UNKNOWN_TOOL"


async def test_被_restrict_濾掉的工具跟不存在無法區分():
    ctx = await build(echo_tool())
    agent = object()
    ctx.tools.restrict(restriction(deny=["echo"]), agent)

    assert ctx.tools.schemas(agent) == []  # prompt 裡消失
    result = await call(ctx, agent=agent)
    assert result.is_error and result.code == "UNKNOWN_TOOL"  # 執行也拒絕


async def test_參數不符_schema_被拒():
    ctx = await build(echo_tool())

    result = await call(ctx, args={"wrong": 1})

    assert result.is_error and result.code == "INVALID_ARGS"


async def test_輸出不符宣告的_schema_被拒():
    async def bad(_args, _ctx):
        return {"wrong": "shape"}

    ctx = await build(echo_tool(execute=bad))

    result = await call(ctx)

    assert result.is_error and result.code == "INVALID_TOOL_OUTPUT"


async def test_工具丟錯變成錯誤結果_而不是讓_turn_倒():
    async def boom(_args, _ctx):
        raise ValueError("爆炸")

    ctx = await build(echo_tool(execute=boom))

    result = await call(ctx)

    assert result.is_error and "爆炸" in result.message


async def test_逾時():
    async def slow(_args, _ctx):
        await asyncio.sleep(10)

    ctx = await build(echo_tool(execute=slow, timeout_seconds=0.01))

    result = await call(ctx)

    assert result.is_error and result.code == "TIMEOUT"


# ── 三段管線 ────────────────────────────────────────────────────────────


async def test_pre_execute_可以拒絕():
    ctx = await build(echo_tool())
    ran = []

    async def gate(exec_, _next):
        return Deny("不准")

    ctx.on("tools/pre-execute", gate)
    ctx.on("tools/result", lambda e, r: ran.append(r))

    result = await call(ctx)

    assert result.is_error and result.code == "DENIED" and "不准" in result.message


async def test_pre_execute_呼叫_next_就放行():
    ctx = await build(echo_tool())
    seen = []

    async def observe(exec_, next_):
        seen.append(exec_.name)
        return await next_()

    ctx.on("tools/pre-execute", observe)

    assert (await call(ctx)).is_error is False
    assert seen == ["echo"]


async def test_ask_沒有_approval_provider_就拒絕():
    ctx = await build(echo_tool())
    ctx.on("tools/pre-execute", lambda e, n: Ask("確定嗎"))

    result = await call(ctx)

    # fail closed：沒有核可管道 = 拒絕，不是放行
    assert result.is_error and result.code == "DENIED"


async def test_ask_有_approval_provider_就問():
    ctx = await build(echo_tool())

    class Approval:
        def __init__(self):
            self.asked = []

        async def request(self, execution, reason):
            self.asked.append(reason)
            return True

    approval = Approval()
    ctx.provide("approval", approval)
    ctx.on("tools/pre-execute", lambda e, n: Ask("確定嗎"))

    result = await call(ctx)

    assert result.is_error is False
    assert approval.asked == ["確定嗎"]


async def test_guard_只能拒絕_順序不影響結果():
    ctx = await build(echo_tool())
    order = []

    ctx.tools.guard(lambda e: order.append("a") or None)
    ctx.tools.guard(lambda e: (order.append("b"), "第二道擋下")[1])

    result = await call(ctx)

    # 後面的 guard 無法推翻前面的拒絕，前面的也無法推翻後面的
    assert result.is_error and "第二道擋下" in result.message


async def test_around_dispatch_可以計時():
    ctx = await build(echo_tool())
    timings = []

    async def metrics(exec_, next_):
        timings.append("before")
        result = await next_()
        timings.append("after")
        return result

    ctx.on("tools/execute", metrics)
    await call(ctx)

    assert timings == ["before", "after"]


async def test_around_dispatch_可以重試():
    attempts = {"n": 0}

    async def flaky(_args, _ctx):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ValueError("暫時失敗")
        return {"echoed": "第三次成功"}

    ctx = await build(echo_tool(execute=flaky))

    async def retry(exec_, next_):
        for _ in range(3):
            result = await next_()  # ← next_() 就是「真的去執行」
            if not result.is_error:
                return result
        return result

    ctx.on("tools/execute", retry)
    result = await call(ctx)

    # 前後兩個點的設計做不到這件事
    assert result.is_error is False
    assert attempts["n"] == 3


async def test_post_execute_可以替換_content():
    ctx = await build(echo_tool())

    async def redact(exec_, result, _next):
        return Accept(content=text_content("已遮蔽"))

    ctx.on("tools/post-execute", redact)
    result = await call(ctx)

    # 改 content 是展示層政策，正規值保留
    assert result.content == (TextBlock(text="已遮蔽"),)
    assert result.value == {"echoed": "嗨"}


async def test_post_execute_可以擋下並回饋():
    ctx = await build(echo_tool())

    async def block(exec_, result, _next):
        return Block(feedback=text_content("這個結果不能用，請改用別的方式"))

    ctx.on("tools/post-execute", block)
    result = await call(ctx)

    assert result.is_error
    assert result.content == (TextBlock(text="這個結果不能用，請改用別的方式"),)


async def test_post_execute_可以附加_context():
    ctx = await build(echo_tool())
    extra = text_message("順便提醒", id="x1")

    async def enrich(exec_, result, _next):
        return Accept(additional_contexts=(extra,))

    ctx.on("tools/post-execute", enrich)
    result = await call(ctx)

    assert result.additional_contexts == (extra,)


async def test_tools_result_觀察最終結果():
    ctx = await build(echo_tool())
    seen = []
    ctx.on("tools/result", lambda e, r: seen.append((e.name, r.is_error)))

    await call(ctx)

    assert seen == [("echo", False)]


# ── 並行分類（fail closed）──────────────────────────────────────────────


async def test_沒宣告就是獨佔():
    ctx = await build(echo_tool())

    assert ctx.tools.execution_mode("echo", {}) == "exclusive"


async def test_明確回傳_true_才並行():
    ctx = await build(echo_tool(is_concurrency_safe=lambda _a: True))

    assert ctx.tools.execution_mode("echo", {}) == "parallel"


@pytest.mark.parametrize("bad", [lambda _a: "true", lambda _a: 1, lambda _a: None])
async def test_非_true_的回傳一律獨佔(bad):
    ctx = await build(echo_tool(is_concurrency_safe=bad))

    assert ctx.tools.execution_mode("echo", {}) == "exclusive"


async def test_分類器丟錯也獨佔():
    def boom(_a):
        raise ValueError()

    ctx = await build(echo_tool(is_concurrency_safe=boom))

    # 誤判成並行可能讓兩個 write 撞同一個檔案；誤判成獨佔只是慢一點
    assert ctx.tools.execution_mode("echo", {}) == "exclusive"


async def test_不認得的工具也獨佔():
    ctx = await build()

    assert ctx.tools.execution_mode("不存在", {}) == "exclusive"


# ── scope ───────────────────────────────────────────────────────────────


async def test_scope_同名工具蓋掉_global():
    ctx = await build(echo_tool())
    agent = object()

    async def scoped(args, _ctx):
        return {"echoed": f"scoped:{args['text']}"}

    ctx.tools.register(echo_tool(execute=scoped), scope=agent)

    assert (await call(ctx, agent=agent)).value == {"echoed": "scoped:嗨"}
    assert (await call(ctx)).value == {"echoed": "嗨"}


async def test_restrict_不碰_scope_自己的工具():
    ctx = await build(echo_tool())
    agent = object()
    ctx.tools.register(echo_tool(name="report"), scope=agent)
    ctx.tools.restrict(restriction(allow=["nothing"]), agent)

    names = [s.name for s in ctx.tools.schemas(agent)]
    assert names == ["report"]


async def test_guard_可以限定在一個_scope():
    ctx = await build(echo_tool())
    agent = object()
    ctx.tools.guard(lambda e: "這個 agent 不准", scope=agent)

    assert (await call(ctx, agent=agent)).is_error
    assert (await call(ctx)).is_error is False


# ── 延後的 context 與 conclude_turn ─────────────────────────────────────


async def test_工具可以延後掛上_context():
    extra = text_message("附帶說明", id="x1")

    async def run(args, run_ctx):
        run_ctx.defer_context(extra)
        return {"echoed": args["text"]}

    ctx = await build(echo_tool(execute=run))

    assert (await call(ctx)).additional_contexts == (extra,)


async def test_工具可以宣告結束_turn():
    async def run(args, run_ctx):
        run_ctx.conclude_turn()
        return {"echoed": args["text"]}

    ctx = await build(echo_tool(execute=run))

    assert (await call(ctx)).concludes_turn is True


# ── 呈現意圖 ────────────────────────────────────────────────────────────


async def test_呈現意圖是純函數且不含畫面():
    from harness_core.core.tools.presentation import TerminalCall, TerminalResult

    ctx = await build(
        echo_tool(
            present_call=lambda a: TerminalCall(title=a["text"]),
            # 只能用 projection 裡的東西——value 重播時不存在
            present_result=lambda a, r: TerminalResult(
                title=a["text"], output=r.meta and r.meta["echoed"], exit_code=0
            ),
            presentation_meta=lambda _a, v: {"echoed": v["echoed"]},
        )
    )
    result = await call(ctx)

    view = ctx.tools.present_call("echo", {"text": "ls -la"})
    assert view == TerminalCall(title="ls -la")

    done = ctx.tools.present_result(
        "echo", {"text": "嗨"}, ToolResultProjection.of(result)
    )
    # 裡面沒有 HTML、顏色、字體——只有「我是哪一類 + 我的資料」
    assert done.card == "terminal" and done.exit_code == 0


async def test_呈現器丟錯就退回預設卡片():
    def boom(_a):
        raise ValueError()

    ctx = await build(echo_tool(present_call=boom))

    assert ctx.tools.present_call("echo", {}) is None


# ── finalize_content ────────────────────────────────────────────────────


async def test_finalize_content_連失敗也會走到():
    seen = []

    ctx = await build(
        echo_tool(
            execute=_boom,
            finalize_content=lambda e, r: seen.append(r.is_error) or None,
        )
    )

    await call(ctx)

    assert seen == [True]


async def test_finalize_content_丟錯不會讓管線倒():
    def boom(_e, _r):
        raise ValueError()

    ctx = await build(echo_tool(finalize_content=boom))

    assert (await call(ctx)).is_error is False


async def _boom(_args, _ctx):
    raise ValueError("爆炸")
