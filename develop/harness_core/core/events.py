"""四種事件派發模式。

派發模式是事件的公開契約的一部分，宣告了之後不能改——listener 是照那個語意寫的。

=========== ======== ========= ==========================================
模式         會等？    有回傳？   用途
=========== ======== ========= ==========================================
``emit``     否        否        純通知。listener 失敗被包含
``waterfall``是        是        around middleware：攔截、改寫、短路
``parallel`` 是        否        全部並行跑完（持久化 flush）
``serial``   是        是        依序逐一 await
=========== ======== ========= ==========================================

Scope 過濾：未標記的 listener 收得到所有派發；標記過的只在 scope 相符
（物件 identity）時收得到。見 :mod:`harness_core.core.scope`。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass
from typing import Any, Callable

from .disposable import Disposer, once

logger = logging.getLogger(__name__)

Listener = Callable[..., Any]
"""事件 listener。可同步或非同步；waterfall 的 listener 多收一個 ``next_`` 參數。"""


@dataclass(slots=True)
class _Entry:
    fn: Listener
    scope: object | None


async def _maybe_await(value: Any) -> Any:
    """統一同步與非同步的回傳值。"""
    if inspect.isawaitable(value):
        return await value
    return value


async def _call(fn: Listener, args: tuple[Any, ...]) -> Any:
    """把呼叫延後到 await 的時候，讓同步的 throw 也能被 gather 捕捉。"""
    return await _maybe_await(fn(*args))


def _fire_and_forget(awaitable: Any, event: str) -> None:
    """在有 event loop 時排程一個非同步 listener，失敗會被記錄。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.error("emit '%s' 的非同步 listener 沒有執行中的 event loop，已丟棄", event)
        awaitable.close()
        return

    async def guarded() -> None:
        try:
            await awaitable
        except Exception:
            logger.exception("emit '%s' 的非同步 listener 失敗，已包含", event)

    loop.create_task(guarded())


class EventBus:
    """具名事件的 listener 註冊表與派發器。"""

    __slots__ = ("_listeners",)

    def __init__(self) -> None:
        self._listeners: dict[str, list[_Entry]] = {}

    def on(
        self,
        event: str,
        fn: Listener,
        *,
        scope: object | None = None,
        prepend: bool = False,
    ) -> Disposer:
        """註冊一個 listener。

        :param event: 事件名稱。
        :param fn: listener。waterfall 事件的簽名多一個尾端的 ``next_``。
        :param scope: scope key；``None`` 表示全域 listener（收得到所有派發）。
        :param prepend: 只在這個 listener 必須跑在一般註冊之前時才用。
        :returns: 取消註冊用的冪等 Disposer。
        """
        entries = self._listeners.setdefault(event, [])
        entry = _Entry(fn, scope)
        if prepend:
            entries.insert(0, entry)
        else:
            entries.append(entry)

        def remove() -> None:
            current = self._listeners.get(event)
            if current is not None and entry in current:
                current.remove(entry)

        return once(remove)

    def has_listeners(self, event: str) -> bool:
        """這個事件目前有沒有 listener。

        :param event: 事件名稱。
        :returns: 至少有一個 listener 為 ``True``。
        """
        return bool(self._listeners.get(event))

    def _select(self, event: str, scope: object | None) -> list[Listener]:
        """挑出這次派發要跑的 listener。

        規則（見 dsh 的 scope carrier）：未標記的 listener 一律收；標記過的只在
        subject 就是它自己的 scope 時才收。
        """
        return [
            e.fn
            for e in self._listeners.get(event, ())
            if e.scope is None or e.scope is scope
        ]

    def emit(self, event: str, *args: Any, scope: object | None = None) -> None:
        """觀察型派發：不等待、無回傳值。

        listener 失敗會被記錄並包含——emit 通常跟在一個已經提交的動作後面
        （例如 session log 的 append），觀察者不該有能力讓那個動作失敗。
        """
        for fn in self._select(event, scope):
            try:
                result = fn(*args)
            except Exception:
                logger.exception("emit '%s' 的 listener 失敗，已包含", event)
                continue
            if inspect.isawaitable(result):
                _fire_and_forget(result, event)

    async def parallel(self, event: str, *args: Any, scope: object | None = None) -> None:
        """並行跑完所有 listener 才返回。

        用在需要屏障的地方（例如把緩衝的事件刷進持久層）。每個 listener 都會跑完，
        第一個失敗在全部 settle 之後才拋出。
        """
        fns = self._select(event, scope)
        if not fns:
            return
        results = await asyncio.gather(
            *(_call(fn, args) for fn in fns), return_exceptions=True
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors:
            for extra in errors[1:]:
                logger.error("parallel '%s' 的額外失敗：%r", event, extra)
            raise errors[0]

    async def serial(self, event: str, *args: Any, scope: object | None = None) -> Any:
        """依註冊順序逐一 await。

        :returns: 最後一個非 ``None`` 的回傳值，全部都是 ``None`` 時回傳 ``None``。
        """
        result: Any = None
        for fn in self._select(event, scope):
            value = await _maybe_await(fn(*args))
            if value is not None:
                result = value
        return result

    async def waterfall(
        self,
        event: str,
        *args: Any,
        default: Callable[[], Any],
        scope: object | None = None,
    ) -> Any:
        """around middleware 派發。

        listener 的簽名是 ``(*args, next_)``：

        * ``return await next_()`` —— 委派給下一個，值透過 ``next_()`` 的回傳往上傳
        * ``return X`` —— **短路**，這個 listener 就是最終決定

        沒有任何 listener 短路時，鏈的末端是 ``default()``。

        :param default: 無人攔截時的預設值（零參數 callable，可為 async）。
        :returns: 鏈的結果。
        """
        fns = self._select(event, scope)

        async def step(index: int) -> Any:
            if index >= len(fns):
                return await _maybe_await(default())

            async def next_() -> Any:
                return await step(index + 1)

            return await _maybe_await(fns[index](*args, next_))

        return await step(0)
