"""[Service Provider] 唯讀的 MySQL / MariaDB 資料來源。

⚠️ **唯讀靠的是交易**：連線後先 ``SET SESSION TRANSACTION READ ONLY``，寫入在**伺服器**
就被拒絕。`base.py` 的關鍵字檢查是第二層。

⚠️ **驅動是同步的（PyMySQL），所以每次查詢都丟到執行緒**——跟 SQLite 一樣。
不用 aiomysql 是因為：這裡的存取樣態是「偶爾問一個問題」，不是高並行；多一個非同步
驅動換不到東西，卻多一份要跟著升級的依賴。

最好的權限設定仍然是**給一個唯讀帳號**。這裡做的是「就算那個帳號有寫入權限，也寫不了」
——兩層都要，因為使用者常常拿到的就是一組現成的帳密。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ...core.context import Context, plugin
from ..secrets.types import CredentialRef, SecretError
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

MAX_SCHEMA_COLUMNS = 2000


@dataclass(frozen=True, slots=True)
class MysqlSourceConfig:
    """一個 MySQL / MariaDB 資料來源的設定。"""

    name: str
    dsn: str
    """``mysql://user@host:3306/dbname``——**不含密碼**。"""
    credential: CredentialRef = field(default_factory=CredentialRef)
    description: str = ""
    timeout_seconds: float = QUERY_TIMEOUT


def check_dsn(dsn: str) -> str:
    """檢查連線字串（規則同 Postgres：**密碼不准寫在裡面**）。"""
    text = dsn.strip()
    parts = urlsplit(text)
    if parts.scheme not in ("mysql", "mariadb"):
        raise DataSourceError(f"連線字串要以 mysql:// 開頭：{text[:40]!r}")
    if not parts.hostname:
        raise DataSourceError("連線字串裡沒有主機")
    if not parts.path.strip("/"):
        raise DataSourceError("連線字串裡沒有資料庫名稱（mysql://user@host:3306/dbname）")
    if parts.password:
        raise DataSourceError(
            "連線字串裡不要放密碼（settings.json 不加密）。密碼請用憑證欄位。"
        )
    return text


class MysqlSource(SqlSource):
    """對著一個 MySQL / MariaDB 跑唯讀查詢。"""

    def __init__(self, settings: MysqlSourceConfig, secrets: Any = None) -> None:
        self._settings = settings
        self._secrets = secrets
        self._parts = urlsplit(settings.dsn)

    @property
    def description(self) -> str:
        return self._settings.description or f"MySQL：{self._parts.hostname}{self._parts.path}"

    async def describe(self) -> tuple[Table, ...]:
        rows = await asyncio.to_thread(
            self._fetch,
            "SELECT table_name, column_name, column_type FROM information_schema.columns "
            "WHERE table_schema = DATABASE() ORDER BY table_name, ordinal_position",
            MAX_SCHEMA_COLUMNS,
        )
        grouped: dict[str, list[Column]] = {}
        for table, column, kind in rows:
            grouped.setdefault(str(table), []).append(
                Column(name=str(column), type=str(kind or ""))
            )
        return tuple(
            Table(name=name, columns=tuple(columns)) for name, columns in grouped.items()
        )

    async def _run(self, sql: str, limit: int) -> Rows:
        return await asyncio.to_thread(self._query, sql, limit)

    # ── 實際執行 ────────────────────────────────────────────────────────

    def _connect(self):
        try:
            import pymysql
        except ImportError:  # pragma: no cover
            raise DataSourceError("要接 MySQL 需要 PyMySQL（pip install PyMySQL）") from None

        parts = self._parts
        try:
            connection = pymysql.connect(
                host=parts.hostname,
                port=parts.port or 3306,
                user=parts.username or "",
                password=self._password(),
                database=parts.path.strip("/"),
                connect_timeout=int(self._settings.timeout_seconds),
                read_timeout=int(self._settings.timeout_seconds),
                # ⚠️ autocommit 要開：不然唯讀交易會一直開著，把 server 的
                # 快照卡在連線建立的那一刻（長交易也會擋住 MySQL 的清理）。
                autocommit=True,
            )
        except DataSourceError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 驅動的例外型別很多種
            raise DataSourceError(f"連不上 {_safe(parts)}：{_clean(exc)}") from None

        with connection.cursor() as cursor:
            # **這一行才是唯讀防護。** 關鍵字檢查是第二層。
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            cursor.execute(
                "SET SESSION max_execution_time = %s",
                (int(self._settings.timeout_seconds * 1000),),
            )
        return connection

    def _password(self) -> str:
        if self._settings.credential.kind == "none" or self._secrets is None:
            return ""
        try:
            return self._secrets.resolve(self._settings.credential) or ""
        except SecretError as exc:
            raise DataSourceError(f"拿不到 {self._settings.name} 的密碼：{exc}") from None

    def _fetch(self, sql: str, limit: int) -> list[tuple]:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql)
                return list(cursor.fetchmany(limit))
        except Exception as exc:  # noqa: BLE001
            raise DataSourceError(f"讀不到結構：{_clean(exc)}") from None
        finally:
            connection.close()

    def _query(self, sql: str, limit: int) -> Rows:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                try:
                    cursor.execute(sql)
                except Exception as exc:  # noqa: BLE001
                    raise DataSourceError(
                        f"查詢失敗：{_clean(exc)}{self._hint(connection, exc, sql)}"
                    ) from None
                columns = tuple(d[0] for d in (cursor.description or ()))
                fetched = list(cursor.fetchmany(limit + 1))
        finally:
            connection.close()
        rows, cut = truncate([tuple(row) for row in fetched], limit)
        return Rows(columns=columns, rows=rows, truncated=cut)

    def _hint(self, connection: Any, exc: Exception, sql: str) -> str:
        """名字猜錯時把真的有哪些接在後面（MySQL 講的是 1146 / 1054）。"""
        message = str(exc).lower()
        try:
            with connection.cursor() as cursor:
                if "doesn't exist" in message or "1146" in message:
                    cursor.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = DATABASE() ORDER BY table_name LIMIT 100"
                    )
                    return tables_hint([str(row[0]) for row in cursor.fetchall()])
                if "unknown column" in message or "1054" in message:
                    wanted = [name.split(".")[-1] for name in tables_in(sql)]
                    if not wanted:
                        return ""
                    placeholders = ", ".join(["%s"] * len(wanted))
                    cursor.execute(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        f"WHERE table_schema = DATABASE() AND table_name IN ({placeholders}) "
                        "ORDER BY ordinal_position",
                        wanted,
                    )
                    columns: dict[str, list[str]] = {}
                    for table, column in cursor.fetchall():
                        columns.setdefault(str(table), []).append(str(column))
                    return columns_hint(columns)
        except Exception:  # noqa: BLE001 —— 補充失敗不該蓋掉主要錯誤
            return ""
        return ""


def _safe(parts: Any) -> str:
    """可以放進錯誤訊息的位址（**永遠不含密碼**）。"""
    return f"{parts.hostname or '?'}{f':{parts.port}' if parts.port else ''}{parts.path}"


def _clean(exc: Exception) -> str:
    """驅動的錯誤訊息。

    ⚠️ **有些驅動的例外 `str()` 是空的**（python-tds 連線逾時就是），那時畫面上會出現
    「連不上 X：」後面什麼都沒有——看起來像我們的程式壞了。退回型別名稱至少講得出
    發生了什麼。
    """
    text = " ".join(str(exc).split())[:300]
    return text or type(exc).__name__


@plugin("datasource")
def mysql_source_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一個唯讀 MySQL 資料來源。"""
    settings = config if isinstance(config, MysqlSourceConfig) else _coerce(config)
    check_dsn(settings.dsn)
    secrets = ctx.secrets if ctx.has("secrets") else None
    ctx.datasource.register(settings.name, MysqlSource(settings, secrets))


def _coerce(config: Any) -> MysqlSourceConfig:
    settings = config or {}
    if not settings.get("dsn"):
        raise DataSourceError("MySQL 資料來源要指定 dsn")
    return MysqlSourceConfig(
        name=settings.get("name", "mysql"),
        dsn=settings["dsn"],
        credential=settings.get("credential") or CredentialRef(),
        description=settings.get("description", ""),
    )


__all__ = [
    "MAX_ROWS",
    "MysqlSource",
    "MysqlSourceConfig",
    "check_dsn",
    "mysql_source_plugin",
]
