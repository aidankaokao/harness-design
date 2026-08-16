import pytest

from harness_core.core.context import (
    Context,
    PluginError,
    Service,
    ServiceNotFound,
)
from harness_core.core.disposable import run_disposer


# ── 服務查找 ────────────────────────────────────────────────────────────


async def test_用_key_查服務():
    ctx = Context()
    ctx.provide("greeter", "哈囉")

    assert ctx.greeter == "哈囉"
    assert ctx.has("greeter")


async def test_查不到的服務大聲失敗():
    ctx = Context()

    with pytest.raises(ServiceNotFound) as exc:
        _ = ctx.missing

    # 錯誤訊息要列出有什麼，不然除錯要猜
    assert "missing" in str(exc.value)


async def test_重複發布同一個_key_拋錯():
    ctx = Context()
    ctx.provide("llm", object())

    with pytest.raises(PluginError):
        ctx.provide("llm", object())


async def test_拆除會取消發布():
    ctx = Context()
    dispose = ctx.provide("llm", object())

    await run_disposer(dispose)

    assert not ctx.has("llm")


# ── inject 與掛載順序 ───────────────────────────────────────────────────


class Alpha(Service):
    name = "alpha"

    async def start(self):
        self.ready = True


class Beta(Service):
    """依賴 alpha。刻意先於 alpha 登記，驗證順序無關。"""

    name = "beta"
    inject = ("alpha",)

    async def start(self):
        self.saw_alpha = self.ctx.alpha


async def test_use_的順序不影響結果():
    ctx = Context()
    ctx.use(Beta)  # 先登記依賴者
    ctx.use(Alpha)

    await ctx.start()

    assert ctx.beta.saw_alpha is ctx.alpha


async def test_依賴無法滿足時大聲失敗():
    class Orphan(Service):
        name = "orphan"
        inject = ("nobody_provides_this",)

    ctx = Context()
    ctx.use(Orphan)

    with pytest.raises(PluginError) as exc:
        await ctx.start()

    assert "nobody_provides_this" in str(exc.value)
    assert "Orphan" in str(exc.value)


async def test_熱裝情境可以容忍未滿足():
    class Orphan(Service):
        name = "orphan"
        inject = ("later",)

    ctx = Context()
    ctx.use(Orphan)

    await ctx.start(require_all=False)

    assert not ctx.has("orphan")

    # 依賴後來出現，再跑一次就掛上
    ctx.provide("later", object())
    await ctx.start()

    assert ctx.has("orphan")


# ── 函式插件 ────────────────────────────────────────────────────────────


async def test_函式插件可以回傳_disposer():
    events = []

    def policy(ctx, config):
        events.append(("mounted", config))
        return lambda: events.append("unmounted")

    ctx = Context()
    dispose = ctx.use(policy, {"level": 1})
    await ctx.start()

    assert events == [("mounted", {"level": 1})]

    await run_disposer(dispose)

    assert events == [("mounted", {"level": 1}), "unmounted"]


async def test_非同步函式插件():
    events = []

    async def policy(ctx, config):
        events.append("mounted")

    ctx = Context()
    ctx.use(policy)
    await ctx.start()

    assert events == ["mounted"]


async def test_插件掛載失敗會回滾自己的註冊():
    def broken(ctx, config):
        ctx.provide("half", object())
        raise ValueError("中途爆炸")

    ctx = Context()
    ctx.use(broken)

    with pytest.raises(PluginError):
        await ctx.start()

    # 半成品不可以留下來
    assert not ctx.has("half")


# ── 卸載 ────────────────────────────────────────────────────────────────


async def test_卸載插件會拆掉它的所有註冊():
    seen = []

    def contributor(ctx, config):
        ctx.provide("thing", object())
        ctx.on("ping", lambda: seen.append(1))

    ctx = Context()
    dispose = ctx.use(contributor)
    await ctx.start()

    ctx.emit("ping")
    assert ctx.has("thing")
    assert seen == [1]

    await run_disposer(dispose)

    ctx.emit("ping")
    assert not ctx.has("thing")
    assert seen == [1]


async def test_service_的_stop_跑在取消發布之前():
    order = []

    class Tracked(Service):
        name = "tracked"

        async def stop(self):
            # stop 仍看得到自己，才能安全收尾
            order.append(("stop", self.ctx.has("tracked")))

    ctx = Context()
    dispose = ctx.use(Tracked)
    await ctx.start()

    await run_disposer(dispose)

    assert order == [("stop", True)]
    assert not ctx.has("tracked")


# ── scope ───────────────────────────────────────────────────────────────


async def test_透過_child_註冊的_listener_帶該_scope():
    seen = []
    ctx = Context()
    agent = object()
    agent_ctx = ctx.child(scope=agent)

    ctx.on("x", lambda: seen.append("全域"))
    agent_ctx.on("x", lambda: seen.append("該 agent"))

    ctx.emit("x", scope=agent)
    assert seen == ["全域", "該 agent"]

    seen.clear()
    ctx.emit("x", scope=object())
    assert seen == ["全域"]


async def test_child_拆除會拆掉它的註冊():
    seen = []
    ctx = Context()
    agent = object()
    agent_ctx = ctx.child(scope=agent)
    agent_ctx.on("x", lambda: seen.append(1))

    await agent_ctx.dispose()
    ctx.emit("x", scope=agent)

    assert seen == []


async def test_父層拆除會連帶拆掉_child():
    seen = []
    ctx = Context()
    agent_ctx = ctx.child(scope=object())
    agent_ctx.on("x", lambda: seen.append(1))

    await ctx.dispose()
    ctx.emit("x")

    assert seen == []


async def test_child_共用同一份服務():
    ctx = Context()
    ctx.provide("shared", "一份")
    agent_ctx = ctx.child(scope=object())

    # global 只有一份，所有 scope 共用；scope 層只存差異
    assert agent_ctx.shared == "一份"


# ── effect ──────────────────────────────────────────────────────────────


async def test_effect_綁到_context_生命週期():
    calls = []
    ctx = Context()
    ctx.effect(lambda: calls.append("cleanup"))

    await ctx.dispose()

    assert calls == ["cleanup"]
