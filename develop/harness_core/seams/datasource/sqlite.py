"""[Service Provider] 唯讀的 SQLite 資料來源。

⚠️ **唯讀不是靠提示詞，是靠連線。** 用 ``file:...?mode=ro`` 開，寫入在**驅動層**就
失敗。「請不要 DROP TABLE」寫在 system prompt 裡不是防護——它是一個請求，而模型有
一天會照著它自己的推理決定那個請求不適用。

語句關鍵字檢查是**第二層保險**（在 `base.py`），跟憑證遮蔽同一個定位。
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.context import Context, plugin
from .base import (
    MAX_ROWS,
    QUERY_TIMEOUT,
    SqlSource,
    columns_hint,
    tables_hint,
    tables_in,
    truncate,
)
from .types import Column, DataSourceError, Rows, Table


@dataclass(frozen=True, slots=True)
class SqliteSourceConfig:
    """一個 SQLite 資料來源的設定。"""

    name: str
    path: Path
    description: str = ""
    notes: dict[str, str] | None = None
    """``{表名 或 表.欄位: 業務註解}``。

    ⚠️ 這是**內容**，暫時放在設定裡。它真正的家是 skills 包的語意層。
    """


class SqliteSource(SqlSource):
    """對著一個 SQLite 檔案跑唯讀查詢。"""

    def __init__(self, settings: SqliteSourceConfig) -> None:
        self._settings = settings
        self._path = settings.path
        self._notes = settings.notes or {}

    @property
    def description(self) -> str:
        return self._settings.description or f"SQLite：{self._path.name}"

    async def describe(self) -> tuple[Table, ...]:
        return await asyncio.to_thread(self._describe)

    async def _run(self, sql: str, limit: int) -> Rows:
        return await asyncio.to_thread(self._query, sql, limit)

    # ── 實際執行 ────────────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        if not self._path.exists():
            raise DataSourceError(f"資料庫不存在：{self._path}")
        # mode=ro：寫入在驅動層就失敗，不依賴任何上層檢查。
        return sqlite3.connect(
            f"file:{self._path}?mode=ro", uri=True, timeout=QUERY_TIMEOUT
        )

    def _describe(self) -> tuple[Table, ...]:
        conn = self._connect()
        try:
            names = self._table_names(conn)
            tables = []
            for name in names:
                columns = tuple(
                    Column(
                        name=row[1],
                        type=row[2] or "",
                        note=self._notes.get(f"{name}.{row[1]}", ""),
                    )
                    # PRAGMA 在 provider 內部用是安全的——它不是模型給的字串。
                    for row in conn.execute(f'PRAGMA table_info("{name}")')
                )
                tables.append(Table(name=name, columns=columns, note=self._notes.get(name, "")))
            return tuple(tables)
        except sqlite3.Error as exc:
            raise DataSourceError(f"讀不到結構：{exc}") from exc
        finally:
            conn.close()

    def _query(self, sql: str, limit: int) -> Rows:
        conn = self._connect()
        try:
            cursor = conn.execute(sql)
            columns = tuple(d[0] for d in (cursor.description or ()))
            # 多抓一列來判斷有沒有被砍。
            fetched = cursor.fetchmany(limit + 1)
        except sqlite3.Error as exc:
            raise DataSourceError(f"查詢失敗：{exc}{self._hint(conn, exc, sql)}") from exc
        finally:
            conn.close()

        rows, cut = truncate(list(fetched), limit)
        return Rows(columns=columns, rows=rows, truncated=cut)

    def _table_names(self, conn: sqlite3.Connection) -> list[str]:
        return [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]

    def _hint(self, conn: sqlite3.Connection, exc: sqlite3.Error, sql: str) -> str:
        """名字猜錯時，把真的有哪些接在錯誤訊息後面（理由見 `base.tables_hint`）。"""
        message = str(exc).lower()
        try:
            if "no such table" in message:
                return tables_hint(self._table_names(conn))
            if "no such column" in message:
                columns = {
                    table: [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
                    for table in tables_in(sql)
                }
                return columns_hint(columns)
        except sqlite3.Error:
            # 補充失敗不該蓋掉主要的錯誤訊息。
            return ""
        return ""


@plugin("datasource", "world")
def sqlite_source_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一個唯讀 SQLite 資料來源。

    :param ctx: 這個插件的 context。
    :param config: :class:`SqliteSourceConfig`，或 ``{'name': ..., 'path': ...}``。
    """
    settings = _coerce(config)
    # 資料庫在工作區裡的話，agent 用 read 就整個讀走了，受控查詢這一層就白做。
    ctx.world.assert_outside(settings.path, "資料來源的資料庫")
    ctx.datasource.register(settings.name, SqliteSource(settings))


def _coerce(config: Any) -> SqliteSourceConfig:
    if isinstance(config, SqliteSourceConfig):
        return config
    settings = config or {}
    path = settings.get("path")
    if not path:
        raise DataSourceError("SQLite 資料來源要指定 path")
    return SqliteSourceConfig(
        name=settings.get("name", "data"),
        path=Path(path),
        description=settings.get("description", ""),
        notes=settings.get("notes"),
    )


__all__ = [
    "MAX_ROWS",
    "SqliteSource",
    "SqliteSourceConfig",
    "sqlite_source_plugin",
]
