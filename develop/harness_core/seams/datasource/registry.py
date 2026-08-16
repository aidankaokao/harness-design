"""[Service Definition] ``ctx.datasource``——資料來源註冊表。"""

from __future__ import annotations

from typing import Any

from ...core.context import Service
from ...core.disposable import Disposer, once
from .types import DataSource, DataSourceError, Rows, Table


class DataSourceRegistry(Service):
    """按名稱註冊的資料來源（``ctx.datasource``）。"""

    name = "datasource"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._sources: dict[str, DataSource] = {}

    def register(self, name: str, source: DataSource) -> Disposer:
        """在一個名稱下註冊資料來源。

        :param name: 查詢時用來選它的名稱，例如 ``'production'``。
        :param source: 實作。
        :returns: 取消註冊用的冪等 Disposer。
        :raises DataSourceError: 這個名稱已經被佔用。
        """
        if name in self._sources:
            raise DataSourceError(f"資料來源 '{name}' 已經註冊過了")
        self._sources[name] = source
        self.ctx.emit("datasource/changed")

        def unregister() -> None:
            if self._sources.get(name) is source:
                del self._sources[name]
                self.ctx.emit("datasource/changed")

        return self.ctx.effect(once(unregister))

    def names(self, dialect: str | None = None) -> list[str]:
        """目前註冊的資料來源名稱，依註冊順序。

        :param dialect: 只要吃這種查詢語言的（``sql`` / ``flux`` / ``mongo``）；
            省略表示全部。**工具靠它決定自己的清單**——`data_query` 不該列出一個
            要用 Flux 查的來源。
        """
        return [
            name
            for name, source in self._sources.items()
            if dialect is None or getattr(source, "dialect", "sql") == dialect
        ]

    def describe(self, dialect: str | None = None) -> dict[str, str]:
        """每個資料來源是什麼。

        :param dialect: 同 :meth:`names`。
        :returns: ``{名稱: 一句話說明}``——工具描述直接用這份。
        """
        wanted = set(self.names(dialect))
        return {
            name: source.description
            for name, source in self._sources.items()
            if name in wanted
        }

    async def schema(self, name: str) -> tuple[Table, ...]:
        """一個資料來源有哪些表。

        :param name: 資料來源名稱。
        :returns: 表與欄位。
        :raises DataSourceError: 沒有這個資料來源。
        """
        return await self._require(name).describe()

    async def query(self, name: str, sql: str, limit: int) -> Rows:
        """對一個資料來源跑唯讀查詢。

        :param name: 資料來源名稱。
        :param sql: 查詢語句。
        :param limit: 最多回幾列。
        :returns: 結果。
        :raises DataSourceError: 沒有這個資料來源，或查詢被拒絕。
        """
        return await self._require(name).query(sql, limit)

    def _require(self, name: str) -> DataSource:
        source = self._sources.get(name)
        if source is None:
            raise DataSourceError(
                f"沒有資料來源 '{name}'。可用的：{sorted(self._sources) or '（一個都沒有）'}"
            )
        return source


__all__ = ["DataSourceRegistry"]
