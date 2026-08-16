"""服務容器與插件掛載。

三個機制：

**Service** —— 用 ``ctx.<key>`` 找實作，不用 import 找實作。換 provider 不用改呼叫端。

**inject** —— 插件宣告需要哪些服務，依賴滿足了才掛載。**啟動順序用依賴表達，
沒有開機序列**：``ctx.use()`` 的呼叫順序不影響結果。

**effect** —— 每個貢獻（服務、listener、插件）都回傳 Disposer 並登記到註冊它的
那個 context。context 拆除時全部反向反捲。
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, TypeVar

from .disposable import Disposer, DisposerBag, once
from .events import EventBus, Listener

logger = logging.getLogger(__name__)


class ServiceNotFound(AttributeError):
    """要求的 ``ctx.<key>`` 沒有任何插件提供。"""


class PluginError(RuntimeError):
    """插件掛載失敗，或組合本身無效。"""


class Service:
    """佔用一個 ``ctx.<name>`` 的插件。

    子類宣告 :attr:`name`（它要佔用的 ctx key）與 :attr:`inject`（它需要的服務）。
    掛載順序是：建構 → 發布到 ``ctx.<name>`` → 登記 :meth:`stop` → 呼叫 :meth:`start`。
    拆除是 LIFO，所以 ``stop()`` 一定跑在取消發布之前。
    """

    name: ClassVar[str]
    inject: ClassVar[tuple[str, ...]] = ()

    def __init__(self, ctx: Context, config: Any = None) -> None:
        """
        :param ctx: 這個服務自己的 context；透過它註冊的東西隨服務一起拆除。
        :param config: 這個插件實例的組合設定。
        """
        self.ctx = ctx
        self.config = config

    async def start(self) -> None:
        """服務發布後的初始化。預設不做事。"""

    async def stop(self) -> None:
        """服務拆除前的收尾。預設不做事。"""


_PluginFn = TypeVar("_PluginFn", bound=Callable[..., Any])


def plugin(*inject: str) -> Callable[[_PluginFn], _PluginFn]:
    """把一個 ``(ctx, config)`` 函式標記成插件並宣告它需要的服務。

    ``Service`` 子類用 ``inject`` 類別屬性宣告；函式插件用這個裝飾器。

    :param inject: 這個插件需要的 ctx key；全部就緒才會掛載。
    :returns: 原封不動回傳同一個函式的裝飾器。
    """

    def decorate(fn: _PluginFn) -> _PluginFn:
        setattr(fn, "inject", inject)
        return fn

    return decorate


@dataclass(slots=True)
class _Entry:
    plugin: Any
    config: Any
    scope: object | None
    mounted: bool = False
    bag: DisposerBag | None = None


@dataclass(slots=True)
class _Root:
    """一棵 context 樹共用的狀態。"""

    services: dict[str, Any] = field(default_factory=dict)
    events: EventBus = field(default_factory=EventBus)
    entries: list[_Entry] = field(default_factory=list)


def _plugin_name(plugin: Any) -> str:
    return getattr(plugin, "__name__", None) or type(plugin).__name__


def _inject_of(plugin: Any) -> tuple[str, ...]:
    return tuple(getattr(plugin, "inject", ()))


class Context:
    """服務容器 + 這一層 effect 的擁有者。

    每個掛載的插件拿到自己的 Context。透過它做的註冊**同時**決定可見範圍與生命
    週期——一個事實驅動兩件事，所以不需要寫清理程式碼。
    """

    __slots__ = ("_root", "_bag", "_scope")

    def __init__(self, *, _root: _Root | None = None, _scope: object | None = None) -> None:
        self._root = _root if _root is not None else _Root()
        self._bag = DisposerBag()
        self._scope = _scope

    @property
    def scope(self) -> object | None:
        """這一層的 scope key；``None`` 表示 global。

        透過這個 context 做的註冊會用它標記，所以「可見範圍」與「生命週期」是同一個
        事實。要把註冊掛到別的註冊表（例如 ``ctx.system_prompt.section(..., scope=)``）
        時，傳這個值。
        """
        return self._scope

    # ── 服務 ────────────────────────────────────────────────────────────

    def __getattr__(self, key: str) -> Any:
        """用 key 查服務。找不到就大聲失敗，不回 ``None``。"""
        if key.startswith("_"):
            raise AttributeError(key)
        try:
            return self._root.services[key]
        except KeyError:
            raise ServiceNotFound(
                f"沒有服務 '{key}'。已註冊的服務：{sorted(self._root.services)}"
            ) from None

    def has(self, key: str) -> bool:
        """某個服務目前是否存在。

        :param key: 服務的 ctx key。
        :returns: 存在為 ``True``。
        """
        return key in self._root.services

    def provide(self, key: str, service: Any) -> Disposer:
        """在 ``ctx.<key>`` 發布一個服務。

        :param key: 要佔用的 ctx key。
        :param service: 服務實例。
        :returns: 取消發布用的冪等 Disposer，已登記到這個 context。
        :raises PluginError: 這個 key 已經被別人佔用（服務是獨佔的；要多實作
            並存請用註冊表型的服務，讓那個服務自己管名稱路由）。
        """
        if key in self._root.services:
            raise PluginError(f"服務 '{key}' 已經被註冊")
        self._root.services[key] = service
        return self._bag.add(once(lambda: self._root.services.pop(key, None)))

    # ── 插件 ────────────────────────────────────────────────────────────

    def use(self, plugin: Any, config: Any = None) -> Disposer:
        """登記一個插件。實際掛載發生在 :meth:`start`，等它的 inject 滿足之後。

        :param plugin: :class:`Service` 子類，或一個 ``(ctx, config)`` callable
            （可為 async，可回傳 Disposer）。
        :param config: 傳給插件的組合設定。
        :returns: 卸載用的冪等 Disposer；卸載會拆掉這個插件的所有註冊。
        """
        entry = _Entry(plugin=plugin, config=config, scope=self._scope)
        self._root.entries.append(entry)
        return self._bag.add(once(lambda: self._unuse(entry)))

    def _unuse(self, entry: _Entry) -> Any:
        if entry in self._root.entries:
            self._root.entries.remove(entry)
        if entry.bag is not None:
            return entry.bag.dispose()
        return None

    async def start(self, *, require_all: bool = True) -> None:
        """掛載所有依賴已滿足的插件，反覆到收斂。

        每輪掛載可能發布新服務，讓下一輪有更多插件可掛，所以要跑到不再有進展。

        :param require_all: 為 ``True`` 時，仍有插件的依賴無法滿足就拋錯
            （錯誤設定大聲失敗）。執行期熱裝的情境傳 ``False``。
        :raises PluginError: 有插件的依賴永遠無法滿足，或掛載途中失敗。
        """
        while True:
            ready = [
                e
                for e in list(self._root.entries)
                if not e.mounted and not self._missing(e)
            ]
            if not ready:
                break
            for entry in ready:
                await self._mount(entry)

        if require_all:
            unmet = [e for e in self._root.entries if not e.mounted]
            if unmet:
                lines = "\n".join(
                    f"  {_plugin_name(e.plugin)} 需要 {sorted(self._missing(e))}"
                    for e in unmet
                )
                raise PluginError(f"以下插件的依賴永遠無法滿足：\n{lines}")

    def _missing(self, entry: _Entry) -> set[str]:
        return {k for k in _inject_of(entry.plugin) if k not in self._root.services}

    async def _mount(self, entry: _Entry) -> None:
        child = Context(_root=self._root, _scope=entry.scope)
        entry.bag = child._bag
        try:
            if isinstance(entry.plugin, type) and issubclass(entry.plugin, Service):
                service = entry.plugin(child, entry.config)
                child.provide(entry.plugin.name, service)
                child._bag.add(once(service.stop))
                await service.start()
            else:
                result = entry.plugin(child, entry.config)
                if inspect.isawaitable(result):
                    result = await result
                if callable(result):
                    child._bag.add(once(result))
        except Exception as exc:
            await child._bag.dispose()
            entry.bag = None
            raise PluginError(f"插件 {_plugin_name(entry.plugin)} 掛載失敗") from exc
        entry.mounted = True

    # ── 生命週期 ────────────────────────────────────────────────────────

    def child(self, *, scope: object | None = None) -> Context:
        """建立子 context：共用服務與事件匯流排，但擁有自己的 effect 生命週期。

        :param scope: 子 context 的 scope key；省略則沿用這一層的。
        :returns: 子 context，已登記在父層的拆除鏈上。
        """
        ctx = Context(_root=self._root, _scope=self._scope if scope is None else scope)
        self._bag.add(once(ctx.dispose))
        return ctx

    def effect(self, disposer: Disposer) -> Disposer:
        """把一個任意的拆除動作綁到這個 context 的生命週期。

        :param disposer: 這個 context 拆除時要跑的動作。
        :returns: 同一個動作，包成冪等版本。
        """
        return self._bag.add(once(disposer))

    async def dispose(self) -> None:
        """反捲這個 context 的所有註冊（LIFO）。"""
        await self._bag.dispose()

    # ── 事件 ────────────────────────────────────────────────────────────

    def on(self, event: str, fn: Listener, *, prepend: bool = False) -> Disposer:
        """註冊一個 listener，用**這個 context 的 scope** 標記。

        透過 ``agent.ctx`` 註冊就是 agent-scoped；透過根 context 註冊就是全域。
        派發端的 scope 一律是顯式參數，不從這裡推導。

        :param event: 事件名稱。
        :param fn: listener；waterfall 事件的簽名多一個尾端的 ``next_``。
        :param prepend: 只在必須跑在一般註冊之前時才用。
        :returns: 取消註冊用的冪等 Disposer，已登記到這個 context。
        """
        return self._bag.add(
            self._root.events.on(event, fn, scope=self._scope, prepend=prepend)
        )

    def has_listeners(self, event: str) -> bool:
        """這個事件目前有沒有 listener（不分 scope）。

        :param event: 事件名稱。
        :returns: 至少有一個 listener 為 ``True``。
        """
        return self._root.events.has_listeners(event)

    def emit(self, event: str, *args: Any, scope: object | None = None) -> None:
        """觀察型派發。不等待，listener 失敗被包含。"""
        self._root.events.emit(event, *args, scope=scope)

    async def parallel(self, event: str, *args: Any, scope: object | None = None) -> None:
        """屏障式派發：所有 listener 並行跑完才返回。"""
        await self._root.events.parallel(event, *args, scope=scope)

    async def serial(self, event: str, *args: Any, scope: object | None = None) -> Any:
        """依註冊順序逐一 await。"""
        return await self._root.events.serial(event, *args, scope=scope)

    async def waterfall(
        self,
        event: str,
        *args: Any,
        default: Callable[[], Any],
        scope: object | None = None,
    ) -> Any:
        """around middleware 派發。listener 必須呼叫 ``next_()`` 才算委派。"""
        return await self._root.events.waterfall(
            event, *args, default=default, scope=scope
        )
