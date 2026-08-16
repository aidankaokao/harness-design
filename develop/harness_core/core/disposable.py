"""可反捲的註冊。

架構不變式：**註冊即 effect**——每個貢獻都回傳 Disposer，插件卸載時反向拆掉。
per-agent 的工具集、HMR、建立失敗的 rollback 全部建立在這個原語上。
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)

Disposer = Callable[[], Any]
"""拆除一次註冊。

可為同步，也可回傳 awaitable（由 :func:`run_disposer` 統一處理）。
**必須冪等**：第二次呼叫是 no-op。用 :func:`once` 包裝來保證。
"""


def once(fn: Callable[[], Any]) -> Disposer:
    """把一次性的拆除動作包成冪等的 Disposer。

    :param fn: 實際的拆除動作。
    :returns: 只會執行 ``fn`` 一次的 Disposer；後續呼叫回傳 ``None``。
    """
    done = False

    def disposer() -> Any:
        nonlocal done
        if done:
            return None
        done = True
        return fn()

    return disposer


async def run_disposer(d: Disposer) -> None:
    """執行一個 Disposer，必要時 await 它。

    :param d: 要執行的 Disposer。
    """
    result = d()
    if inspect.isawaitable(result):
        await result


class DisposerBag:
    """一組註冊的擁有者。

    ``dispose()`` 以 **LIFO** 反捲：註冊順序即相依順序，所以拆除要倒過來走
    （先掛的東西後拆，因為後掛的可能依賴它）。
    """

    __slots__ = ("_items", "_disposed")

    def __init__(self) -> None:
        self._items: list[Disposer] = []
        self._disposed = False

    @property
    def disposed(self) -> bool:
        """這個 bag 是否已經拆除。"""
        return self._disposed

    def add(self, disposer: Disposer) -> Disposer:
        """登記一個 Disposer 到這個 bag。

        傳入的 Disposer **必須已經是冪等的**（用 :func:`once` 包過），因為呼叫端
        可能自己先拆一次，之後 bag 拆除時還會再呼叫一次。這裡不代為包裝，是為了
        保留 Disposer 的物件 identity——有序的複合 effect 靠 identity 決定巢狀
        拆除順序。

        :param disposer: 已冪等的拆除動作。
        :returns: 原封不動的同一個 Disposer。
        :raises RuntimeError: 這個 bag 已經拆除。
        """
        if self._disposed:
            raise RuntimeError("bag 已拆除，不可再註冊")
        self._items.append(disposer)
        return disposer

    async def dispose(self) -> None:
        """以 LIFO 反捲所有註冊。

        單一 Disposer 失敗會被記錄並包含，其餘照拆——拆除途中放棄會漏掉資源。
        """
        if self._disposed:
            return
        self._disposed = True
        while self._items:
            disposer = self._items.pop()
            try:
                await run_disposer(disposer)
            except Exception:
                logger.exception("disposer 失敗，已包含並繼續拆除")
