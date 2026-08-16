import asyncio

import pytest

from harness_core.core.disposable import run_disposer
from harness_core.core.events import EventBus


# ── emit ────────────────────────────────────────────────────────────────


async def test_emit_依註冊順序通知():
    seen = []
    bus = EventBus()
    bus.on("x", lambda v: seen.append(("a", v)))
    bus.on("x", lambda v: seen.append(("b", v)))

    bus.emit("x", 1)

    assert seen == [("a", 1), ("b", 1)]


async def test_emit_的_listener_失敗被包含():
    seen = []
    bus = EventBus()

    def boom(_):
        raise ValueError("壞掉的 listener")

    bus.on("x", boom)
    bus.on("x", lambda v: seen.append(v))

    bus.emit("x", 1)

    # emit 跟在已提交的動作後面，觀察者不該有能力讓那個動作失敗
    assert seen == [1]


async def test_emit_排程非同步_listener():
    seen = []
    bus = EventBus()

    async def later(v):
        seen.append(v)

    bus.on("x", later)
    bus.emit("x", 1)
    await asyncio.sleep(0)

    assert seen == [1]


# ── waterfall ───────────────────────────────────────────────────────────


async def test_waterfall_無_listener_時走_default():
    bus = EventBus()

    result = await bus.waterfall("x", default=lambda: "預設")

    assert result == "預設"


async def test_waterfall_呼叫_next_即委派():
    order = []
    bus = EventBus()

    async def outer(next_):
        order.append("outer 進")
        result = await next_()
        order.append("outer 出")
        return result

    async def inner(next_):
        order.append("inner")
        return await next_()

    bus.on("x", outer)
    bus.on("x", inner)

    result = await bus.waterfall("x", default=lambda: "底層")

    assert result == "底層"
    # 一層包一層：outer 包住 inner 包住 default
    assert order == ["outer 進", "inner", "outer 出"]


async def test_waterfall_不呼叫_next_即短路():
    reached = []
    bus = EventBus()

    async def gate(next_):
        return "拒絕"

    async def downstream(next_):
        reached.append(True)
        return await next_()

    bus.on("x", gate)
    bus.on("x", downstream)

    result = await bus.waterfall("x", default=lambda: "底層")

    assert result == "拒絕"
    assert reached == []


async def test_waterfall_可多次呼叫_next():
    attempts = []
    bus = EventBus()

    async def retry(next_):
        result = None
        for i in range(3):
            attempts.append(i)
            result = await next_()
            if result == "ok":
                return result
        return result

    bus.on("x", retry)

    calls = {"n": 0}

    def body():
        calls["n"] += 1
        return "ok" if calls["n"] == 3 else "fail"

    result = await bus.waterfall("x", default=body)

    # around dispatch 能重跑：next_() 就是「執行本身」
    assert result == "ok"
    assert attempts == [0, 1, 2]
    assert calls["n"] == 3


async def test_waterfall_可改寫參數傳遞的物件():
    bus = EventBus()

    async def annotate(payload, next_):
        payload["seen"] = True
        return await next_()

    bus.on("x", annotate)
    payload = {}

    await bus.waterfall("x", payload, default=lambda: None)

    assert payload == {"seen": True}


async def test_waterfall_prepend_跑在前面():
    order = []
    bus = EventBus()

    async def normal(next_):
        order.append("normal")
        return await next_()

    async def first(next_):
        order.append("first")
        return await next_()

    bus.on("x", normal)
    bus.on("x", first, prepend=True)

    await bus.waterfall("x", default=lambda: None)

    assert order == ["first", "normal"]


# ── parallel ────────────────────────────────────────────────────────────


async def test_parallel_全部跑完():
    seen = []
    bus = EventBus()

    async def slow(v):
        await asyncio.sleep(0.01)
        seen.append(("slow", v))

    async def fast(v):
        seen.append(("fast", v))

    bus.on("x", slow)
    bus.on("x", fast)

    await bus.parallel("x", 1)

    assert sorted(seen) == [("fast", 1), ("slow", 1)]


async def test_parallel_失敗前仍讓所有_listener_跑完():
    seen = []
    bus = EventBus()

    async def boom(_):
        raise ValueError("持久化失敗")

    async def ok(v):
        await asyncio.sleep(0.01)
        seen.append(v)

    bus.on("x", boom)
    bus.on("x", ok)

    with pytest.raises(ValueError):
        await bus.parallel("x", 1)

    assert seen == [1]


# ── serial ──────────────────────────────────────────────────────────────


async def test_serial_依序_await():
    order = []
    bus = EventBus()

    async def a():
        await asyncio.sleep(0.01)
        order.append("a")

    async def b():
        order.append("b")

    bus.on("x", a)
    bus.on("x", b)

    await bus.serial("x")

    assert order == ["a", "b"]


async def test_serial_失敗直接傳播():
    bus = EventBus()
    bus.on("x", lambda: (_ for _ in ()).throw(ValueError("停")))

    with pytest.raises(ValueError):
        await bus.serial("x")


# ── scope 過濾 ──────────────────────────────────────────────────────────


async def test_scope_過濾_未標記的一律收得到():
    seen = []
    bus = EventBus()
    agent_a = object()
    agent_b = object()

    bus.on("x", lambda: seen.append("全域"))
    bus.on("x", lambda: seen.append("a"), scope=agent_a)
    bus.on("x", lambda: seen.append("b"), scope=agent_b)

    bus.emit("x", scope=agent_a)

    assert seen == ["全域", "a"]


async def test_scope_用物件_identity_比較():
    seen = []
    bus = EventBus()

    class Key:
        def __eq__(self, _other):  # 就算宣稱相等，也不該被誤判為同一個 scope
            return True

    a, b = Key(), Key()
    bus.on("x", lambda: seen.append("a"), scope=a)

    bus.emit("x", scope=b)

    assert seen == []


# ── 取消註冊 ────────────────────────────────────────────────────────────


async def test_取消註冊後不再收到():
    seen = []
    bus = EventBus()
    dispose = bus.on("x", lambda: seen.append(1))

    bus.emit("x")
    await run_disposer(dispose)
    bus.emit("x")

    assert seen == [1]
