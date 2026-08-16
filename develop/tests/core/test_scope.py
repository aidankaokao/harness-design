import pytest

from harness_core.core.disposable import run_disposer
from harness_core.core.scope import ScopedList, ScopedRegistry, restriction


def new() -> ScopedRegistry[str]:
    r: ScopedRegistry[str] = ScopedRegistry()
    r.register("persona", "通用助理")
    r.register("read", "read 工具")
    r.register("write", "write 工具")
    return r


# ── ① 繼承 ② 覆寫 ③ 移除 ④ 新增 ──────────────────────────────────────


def test_繼承_沒覆寫就用_global_的():
    r, agent = new(), object()

    assert r.resolve("persona", agent) == "通用助理"


def test_覆寫_同名的_scope_註冊蓋掉_global():
    r, agent = new(), object()
    r.register("persona", "嚴格的審查員", agent)

    assert r.resolve("persona", agent) == "嚴格的審查員"
    assert r.resolve("persona") == "通用助理"  # global 不受影響


def test_移除_restrict_讓_global_的消失():
    r, agent = new(), object()
    r.restrict(restriction(deny=["write"]), agent)

    # 被過濾掉 = 完全等同於不存在。讓模型「看得到卻叫不動」會導致它反覆重試燒 token
    assert r.resolve("write", agent) is None
    assert "write" not in r.names(agent)
    assert r.resolve("write") == "write 工具"  # global 不受影響


def test_新增_scope_自己的項目():
    r, agent = new(), object()
    r.register("report", "report 工具", agent)

    assert r.resolve("report", agent) == "report 工具"
    assert r.resolve("report") is None


# ── 兩層扁平：平行而非巢狀 ──────────────────────────────────────────────


def test_兩個_scope_互不干擾():
    r = new()
    reviewer, tester = object(), object()
    r.register("persona", "審查員", reviewer)
    r.register("persona", "測試工程師", tester)

    assert r.resolve("persona", reviewer) == "審查員"
    assert r.resolve("persona", tester) == "測試工程師"
    assert r.resolve("persona") == "通用助理"


def test_global_只有一份_執行期新增所有_scope_立刻看得到():
    r, agent = new(), object()
    assert r.resolve("deploy", agent) is None

    r.register("deploy", "deploy 工具")

    # scope 層只存差異，global 共用一份 → 「改一次所有人立刻生效」是免費的
    assert r.resolve("deploy", agent) == "deploy 工具"


def test_scope_用物件_identity_比較():
    r = new()

    class Key:
        def __eq__(self, _other):
            return True

    a, b = Key(), Key()
    r.register("persona", "a 的", a)

    assert r.resolve("persona", b) == "通用助理"


# ── restrict 的規則 ────────────────────────────────────────────────────


def test_restrict_不碰_scope_自己註冊的():
    r, agent = new(), object()
    r.register("report", "report 工具", agent)
    r.restrict(restriction(allow=["read"]), agent)

    # 特地給子 agent 加的工具被自己下的限制濾掉，顯然不是你的意思
    assert r.resolve("report", agent) == "report 工具"
    assert r.resolve("write", agent) is None


def test_多個_restriction_取交集():
    r, agent = new(), object()
    r.restrict(restriction(deny=["write"]), agent)
    r.restrict(restriction(deny=["read"]), agent)

    # 不是後者覆蓋前者——兩個插件各下一條，順序不影響結果
    assert r.resolve("write", agent) is None
    assert r.resolve("read", agent) is None
    assert r.resolve("persona", agent) == "通用助理"


def test_allow_是白名單_之後新增的看不到():
    r, agent = new(), object()
    r.restrict(restriction(allow=["read"]), agent)

    r.register("deploy", "deploy 工具")

    assert r.resolve("deploy", agent) is None


def test_deny_是黑名單_之後新增的看得到():
    r, agent = new(), object()
    r.restrict(restriction(deny=["write"]), agent)

    r.register("deploy", "deploy 工具")

    assert r.resolve("deploy", agent) == "deploy 工具"


async def test_解除_restriction():
    r, agent = new(), object()
    dispose = r.restrict(restriction(deny=["write"]), agent)
    assert r.resolve("write", agent) is None

    await run_disposer(dispose)

    assert r.resolve("write", agent) == "write 工具"


# ── entries 的合併順序 ─────────────────────────────────────────────────


def test_entries_global_先_scope_後_覆寫的只出現一次():
    r, agent = new(), object()
    r.register("persona", "審查員", agent)
    r.register("report", "report 工具", agent)

    assert r.entries(agent) == [
        ("read", "read 工具"),
        ("write", "write 工具"),
        ("persona", "審查員"),
        ("report", "report 工具"),
    ]


# ── 註冊衝突 ────────────────────────────────────────────────────────────


def test_同一層重複註冊被拒():
    r = new()

    with pytest.raises(ValueError):
        r.register("persona", "另一個", None)


def test_跨層同名是_shadowing_不是衝突():
    r, agent = new(), object()

    r.register("persona", "審查員", agent)  # 不該拋錯


async def test_取消註冊後落回_global():
    r, agent = new(), object()
    dispose = r.register("persona", "審查員", agent)

    await run_disposer(dispose)

    assert r.resolve("persona", agent) == "通用助理"


# ── ScopedList ──────────────────────────────────────────────────────────


def test_scoped_list_沒有_shadowing():
    lst: ScopedList[str] = ScopedList()
    agent = object()
    lst.add("global provider")
    lst.add("scope provider", agent)

    assert lst.all(agent) == ["global provider", "scope provider"]
    assert lst.all() == ["global provider"]


async def test_scoped_list_移除():
    lst: ScopedList[str] = ScopedList()
    dispose = lst.add("a")

    await run_disposer(dispose)

    assert lst.all() == []
