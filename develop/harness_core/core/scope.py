"""Scope：每個 agent 自己的世界。

**兩層，扁平，不繼承**：global 一層，每個 scope 一層。「兩層扁平」不是「只有兩層
深」，是**永遠只查兩個地方**——自己那層，然後 global。

跟語言的變數作用域不同：那是**堆疊**（B 在 A 裡面所以看得到 A），這裡是**平行**
（agent2 不在 agent1 裡面）。所以子 agent 看不到父 agent 的 scope 註冊——血緣關係
用**資料**表達（``parent_session`` / ``delegation_depth``），永遠不影響可見性。

四種操作：

======== =============================== ==================
操作      怎麼做                            結果
======== =============================== ==================
繼承      什麼都不做                        用 global 的
覆寫      scope 註冊**同名**的               蓋掉 global
移除      ``restrict(deny=[...])``         讓 global 的消失
新增      scope 註冊**新名字**               只有這個 scope 有
======== =============================== ==================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, Iterable, TypeVar

from .disposable import Disposer, once

V = TypeVar("V")

ScopeKey = object
"""不透明的 scope 身分，用**物件 identity** 比較。慣例：活的 agent 就是自己的 key。"""


@dataclass(frozen=True, slots=True)
class Restriction:
    """一個 scope 對它**繼承來的** global 項目的過濾。

    ``allow`` 是白名單（之後新增的 global 項目這個 scope 看不到）；``deny`` 是黑名單
    （之後新增的看得到）。多個 restriction **取交集**——不是後者覆蓋前者，所以兩個
    插件各下一條的結果跟註冊順序無關。
    """

    allow: frozenset[str] | None = None
    deny: frozenset[str] = frozenset()

    def admits(self, name: str) -> bool:
        """這個名字通不通得過。

        :param name: global 項目的名稱。
        :returns: 通過為 ``True``。
        """
        if name in self.deny:
            return False
        return self.allow is None or name in self.allow


def restriction(
    allow: Iterable[str] | None = None, deny: Iterable[str] = ()
) -> Restriction:
    """建一個 :class:`Restriction`。

    :param allow: 白名單；``None`` 表示不設白名單。
    :param deny: 黑名單。
    :returns: 建好的過濾。
    """
    return Restriction(
        allow=None if allow is None else frozenset(allow), deny=frozenset(deny)
    )


class ScopedRegistry(Generic[V]):
    """具名項目的兩層註冊表，同名時 scope 層蓋掉 global。

    「蓋掉」不是語言行為，就是 :meth:`resolve` 裡的一個 ``if``；「生命週期」也不是
    語言行為，就是 Disposer 刪掉那個 key。
    """

    __slots__ = ("_global", "_scoped", "_restrictions", "_keys")

    def __init__(self) -> None:
        self._global: dict[str, V] = {}
        # 用 id() 當 key，並在 _keys 持有強參照。三個理由：
        #   1. **identity 語意不可被推翻** —— 用物件當 dict key 會走它的
        #      __hash__/__eq__，一個自訂 __eq__ 的 Agent 類別會讓兩個不同 agent
        #      撞在同一格。
        #   2. 任何物件都能當 key —— 不要求 hashable，也不要求支援 weakref。
        #   3. 強參照防止 id 被回收後重用。
        # 代價是必須顯式 dispose，所以**空了就回收那一層**——完整拆除的 scope 不留
        # 任何東西，而忘記 dispose 的洩漏跟整個 effect 系統的失敗模式一致。
        self._scoped: dict[int, dict[str, V]] = {}
        self._restrictions: dict[int, list[Restriction]] = {}
        self._keys: dict[int, object] = {}

    def register(self, name: str, value: V, scope_key: ScopeKey | None = None) -> Disposer:
        """註冊一個具名項目。

        :param name: 項目名稱。
        :param value: 項目本身。
        :param scope_key: 註冊到哪個 scope；``None`` 表示 global。
        :returns: 取消註冊用的冪等 Disposer。
        :raises ValueError: **同一層**已經有同名的了（跨層是 shadowing，不是衝突）。
        """
        table = self._global if scope_key is None else self._table(scope_key)
        if name in table:
            layer = "global" if scope_key is None else "這個 scope"
            raise ValueError(f"'{name}' 在 {layer} 已經註冊過了")
        table[name] = value

        def unregister() -> None:
            table.pop(name, None)
            self._reclaim(scope_key)

        return once(unregister)

    def restrict(self, filter: Restriction, scope_key: ScopeKey) -> Disposer:
        """過濾一個 scope **繼承來的** global 項目。

        不影響這個 scope 自己註冊的——你特地給子 agent 加的東西，不該被自己下的限制
        濾掉。多個 restriction 取交集。

        :param filter: 過濾條件。
        :param scope_key: 套用到哪個 scope。
        :returns: 解除這條限制用的冪等 Disposer。
        """
        self._keys.setdefault(id(scope_key), scope_key)
        filters = self._restrictions.setdefault(id(scope_key), [])
        filters.append(filter)

        def lift() -> None:
            if filter in filters:
                filters.remove(filter)
            self._reclaim(scope_key)

        return once(lift)

    def resolve(self, name: str, scope_key: ScopeKey | None = None) -> V | None:
        """查一個項目在某個 scope 眼中的樣子。

        被 restrict 濾掉的 global 項目回傳 ``None``——**完全等同於不存在**。這是刻意
        的：讓模型「看得到卻叫不動」會導致它以為自己參數寫錯，換格式反覆重試燒 token。

        :param name: 項目名稱。
        :param scope_key: 查詢者的 scope；``None`` 表示 global 視角。
        :returns: 解析到的項目，看不到則為 ``None``。
        """
        if scope_key is not None:
            scoped = self._scoped.get(id(scope_key))
            if scoped is not None and name in scoped:
                return scoped[name]  # ← 「蓋掉」就是這一行
            if not self._admits(name, scope_key):
                return None
        return self._global.get(name)

    def entries(self, scope_key: ScopeKey | None = None) -> list[tuple[str, V]]:
        """某個 scope 看得到的所有項目，依註冊順序（global 先，scope 後）。

        :param scope_key: 查詢者的 scope；``None`` 表示 global 視角。
        :returns: ``(名稱, 項目)`` 的列表；同名時 scope 層的值勝出。
        """
        scoped = self._scoped.get(id(scope_key)) if scope_key is not None else None
        out: list[tuple[str, V]] = []
        for name, value in self._global.items():
            if scoped is not None and name in scoped:
                continue  # 被覆寫，留給下面那圈
            if scope_key is not None and not self._admits(name, scope_key):
                continue  # 被移除
            out.append((name, value))
        if scoped is not None:
            out.extend(scoped.items())
        return out

    def names(self, scope_key: ScopeKey | None = None) -> list[str]:
        """某個 scope 看得到的所有名稱。

        :param scope_key: 查詢者的 scope。
        :returns: 名稱列表。
        """
        return [name for name, _ in self.entries(scope_key)]

    def _table(self, scope_key: ScopeKey) -> dict[str, V]:
        key = id(scope_key)
        table = self._scoped.get(key)
        if table is None:
            table = {}
            self._scoped[key] = table
            self._keys[key] = scope_key
        return table

    def _reclaim(self, scope_key: ScopeKey | None) -> None:
        """這個 scope 的東西全拆光了就丟掉它那一層，連同對 scope 物件的強參照。"""
        if scope_key is None:
            return
        key = id(scope_key)
        if key in self._scoped and not self._scoped[key]:
            del self._scoped[key]
        if key in self._restrictions and not self._restrictions[key]:
            del self._restrictions[key]
        if key not in self._scoped and key not in self._restrictions:
            self._keys.pop(key, None)

    def _admits(self, name: str, scope_key: ScopeKey) -> bool:
        filters = self._restrictions.get(id(scope_key))
        if not filters:
            return True
        return all(f.admits(name) for f in filters)  # 交集


class ScopedList(Generic[V]):
    """無名項目的兩層列表（provider、guard 這類沒有名字可以覆寫的東西）。

    沒有 shadowing——沒有名字就沒有「同名」可言。scope 看到的是 global 加上自己的。
    """

    __slots__ = ("_global", "_scoped", "_keys")

    def __init__(self) -> None:
        self._global: list[V] = []
        self._scoped: dict[int, list[V]] = {}
        self._keys: dict[int, object] = {}

    def add(self, value: V, scope_key: ScopeKey | None = None) -> Disposer:
        """加入一個項目。

        :param value: 項目本身。
        :param scope_key: 加到哪個 scope；``None`` 表示 global。
        :returns: 移除用的冪等 Disposer。
        """
        if scope_key is None:
            bucket = self._global
        else:
            bucket = self._scoped.get(id(scope_key))
            if bucket is None:
                bucket = []
                self._scoped[id(scope_key)] = bucket
                self._keys[id(scope_key)] = scope_key
        bucket.append(value)

        def remove() -> None:
            if value in bucket:
                bucket.remove(value)
            if scope_key is not None and not bucket:
                self._scoped.pop(id(scope_key), None)
                self._keys.pop(id(scope_key), None)

        return once(remove)

    def all(self, scope_key: ScopeKey | None = None) -> list[V]:
        """某個 scope 看得到的所有項目：global 先，scope 後。

        :param scope_key: 查詢者的 scope。
        :returns: 項目列表。
        """
        out = list(self._global)
        if scope_key is not None:
            out.extend(self._scoped.get(id(scope_key)) or ())
        return out

__all__ = ["Restriction", "ScopeKey", "ScopedList", "ScopedRegistry", "restriction"]
