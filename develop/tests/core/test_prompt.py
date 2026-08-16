import pytest

from harness_core.core.context import Context
from harness_core.core.conversation import ToolSchema
from harness_core.core.prompt import (
    AssembleContext,
    PromptError,
    SystemPrompt,
    dynamic_context,
    section,
)


async def build() -> Context:
    ctx = Context()
    ctx.use(SystemPrompt)
    await ctx.start()
    return ctx


# ── section ─────────────────────────────────────────────────────────────


async def test_沒有_section_時_system_是_none():
    ctx = await build()

    assert (await ctx.system_prompt.assemble()).system is None


async def test_依_order_升冪串接():
    ctx = await build()
    ctx.system_prompt.section(section("persona", 0, "人格"))
    ctx.system_prompt.section(section("identity", -100, "身分"))
    ctx.system_prompt.section(section("tools", 100, "工具指引"))

    assembly = await ctx.system_prompt.assemble()

    # 越穩定的越前面——前綴才吃得到 prompt cache
    assert assembly.system == "身分\n\n人格\n\n工具指引"


async def test_text_可以是函式():
    ctx = await build()
    ctx.system_prompt.section(section("cwd", 0, lambda a: f"agent={a.agent}"))

    assembly = await ctx.system_prompt.assemble(AssembleContext(agent="A1"))

    assert assembly.system == "agent=A1"


async def test_空文字的_section_不佔位():
    ctx = await build()
    ctx.system_prompt.section(section("a", 0, "有內容"))
    ctx.system_prompt.section(section("b", 1, ""))

    assert (await ctx.system_prompt.assemble()).system == "有內容"


async def test_同名_section_在同一層被拒():
    ctx = await build()
    ctx.system_prompt.section(section("persona", 0, "一"))

    with pytest.raises(PromptError):
        ctx.system_prompt.section(section("persona", 0, "二"))


async def test_scope_同名_section_蓋掉_global():
    ctx = await build()
    agent = object()
    ctx.system_prompt.section(section("persona", 0, "通用助理"))
    ctx.system_prompt.section(section("persona", 0, "審查員"), scope=agent)

    scoped = await ctx.system_prompt.assemble(AssembleContext(scope=agent))
    globalv = await ctx.system_prompt.assemble()

    assert (scoped.system, globalv.system) == ("審查員", "通用助理")


# ── complete ────────────────────────────────────────────────────────────


async def test_complete_取代其他所有_section():
    ctx = await build()
    ctx.system_prompt.section(section("persona", 0, "會被蓋掉"))
    ctx.system_prompt.section(section("raw", 50, "完整的 prompt", complete=True))

    assert (await ctx.system_prompt.assemble()).system == "完整的 prompt"


async def test_complete_仍然解析工具與_context():
    ctx = await build()
    schema = ToolSchema(name="read", description="讀檔", parameters={"type": "object"})
    ctx.system_prompt.section(section("raw", 0, "完整的 prompt", complete=True))
    ctx.system_prompt.tools(lambda _a: [schema])
    ctx.system_prompt.context(dynamic_context("time", 0, "現在 14:23"))

    assembly = await ctx.system_prompt.assemble()

    assert assembly.tools == (schema,)
    assert assembly.contexts == ("現在 14:23",)


async def test_兩個_complete_大聲失敗():
    ctx = await build()
    ctx.system_prompt.section(section("a", 0, "一", complete=True))
    ctx.system_prompt.section(section("b", 1, "二", complete=True))

    with pytest.raises(PromptError):
        await ctx.system_prompt.assemble()


# ── context ─────────────────────────────────────────────────────────────


async def test_context_不進_system_prompt():
    ctx = await build()
    ctx.system_prompt.section(section("persona", 0, "人格"))
    ctx.system_prompt.context(dynamic_context("time", 0, "現在 14:23"))

    assembly = await ctx.system_prompt.assemble()

    # 動態的東西放進 system prompt 會弄壞快取前綴
    assert assembly.system == "人格"
    assert assembly.contexts == ("現在 14:23",)


async def test_context_依_order_排序_空的略過():
    ctx = await build()
    ctx.system_prompt.context(dynamic_context("b", 10, "第二"))
    ctx.system_prompt.context(dynamic_context("a", 0, "第一"))
    ctx.system_prompt.context(dynamic_context("empty", 5, ""))

    assert (await ctx.system_prompt.assemble()).contexts == ("第一", "第二")


# ── 變數 ────────────────────────────────────────────────────────────────


async def test_變數插值():
    ctx = await build()
    ctx.system_prompt.variable("name", lambda _a: "Aidan")
    ctx.system_prompt.section(section("greet", 0, "使用者是 {{name}}。"))

    assert (await ctx.system_prompt.assemble()).system == "使用者是 Aidan。"


async def test_未註冊的變數大聲失敗():
    ctx = await build()
    ctx.system_prompt.section(section("greet", 0, "使用者是 {{missing}}。"))

    with pytest.raises(PromptError) as exc:
        await ctx.system_prompt.assemble()

    assert "missing" in str(exc.value)


async def test_變數取不到值時大聲失敗():
    ctx = await build()
    ctx.system_prompt.variable("name", lambda _a: None)
    ctx.system_prompt.section(section("greet", 0, "使用者是 {{name}}。"))

    # 靜默塞空字串會讓模型收到一句沒頭沒尾的話
    with pytest.raises(PromptError):
        await ctx.system_prompt.assemble()


async def test_變數名稱格式錯誤被拒():
    ctx = await build()

    with pytest.raises(PromptError):
        ctx.system_prompt.variable("Bad-Name", lambda _a: "x")


async def test_變數讓兩個插件不用互相認識():
    ctx = await build()
    # 一個插件註冊 section
    ctx.system_prompt.section(section("greet", 0, "工作目錄 {{cwd}}。"))
    # 另一個插件提供值
    ctx.system_prompt.variable("cwd", lambda _a: "/proj")

    assert (await ctx.system_prompt.assemble()).system == "工作目錄 /proj。"


# ── 工具 provider ───────────────────────────────────────────────────────


async def test_多個_provider_的工具合併():
    ctx = await build()
    a = ToolSchema(name="read", description="", parameters={})
    b = ToolSchema(name="write", description="", parameters={})
    ctx.system_prompt.tools(lambda _a: [a])
    ctx.system_prompt.tools(lambda _a: [b])

    assert (await ctx.system_prompt.assemble()).tools == (a, b)


async def test_scope_的工具_provider_疊在_global_之上():
    ctx = await build()
    agent = object()
    a = ToolSchema(name="read", description="", parameters={})
    b = ToolSchema(name="report", description="", parameters={})
    ctx.system_prompt.tools(lambda _a: [a])
    ctx.system_prompt.tools(lambda _a: [b], scope=agent)

    assert (await ctx.system_prompt.assemble(AssembleContext(scope=agent))).tools == (a, b)
    assert (await ctx.system_prompt.assemble()).tools == (a,)


# ── 每個 step 重跑 ──────────────────────────────────────────────────────


async def test_dispose_之後下次組裝就沒了():
    ctx = await build()
    dispose = ctx.system_prompt.section(section("temp", 0, "暫時的"))
    assert (await ctx.system_prompt.assemble()).system == "暫時的"

    dispose()

    # 不需要通知任何人——組裝每個 step 重跑一次
    assert (await ctx.system_prompt.assemble()).system is None


async def test_waterfall_可以攔截組裝結果():
    ctx = await build()
    ctx.system_prompt.section(section("persona", 0, "原始"))

    async def override(assembly, _actx, _next):
        from dataclasses import replace

        return replace(assembly, system="被攔截的")

    ctx.on("system-prompt/assemble", override)

    assert (await ctx.system_prompt.assemble()).system == "被攔截的"
