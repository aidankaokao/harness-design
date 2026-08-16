"""[Service Provider] 唯讀的 Microsoft SQL Server 資料來源。

## ⚠️ 為什麼是 python-tds 而不是 pyodbc

`pyodbc` 是最常見的選擇，但它要求**使用者先裝 ODBC driver**（macOS 上還要 unixODBC、
Windows 上要對版本）。這是一個桌面應用——在安裝那一步多一個「請先安裝 Microsoft ODBC
Driver 18」，就會掉一大截使用者，而**大部分人沒裝的功能等於沒有功能**。

`python-tds` 是純 Python 的 TDS 實作：`pip install` 完就能用，不碰系統。代價是它比
pyodbc 冷門、效能也差一點——但這裡的查詢是「偶爾問一個問題」，不是 ETL。

真的遇到 python-tds 應付不了的環境（例如要 Kerberos），再加一個 pyodbc provider——
**那時它只是這個目錄裡多一個檔案**。

## 唯讀

連線後 ``SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED`` **不是**唯讀保護（那只是
髒讀），MSSQL 沒有 session 級的「唯讀交易」開關。所以這裡的防護是：

1. `base.py` 的語句檢查（只准 SELECT / WITH）
2. **強烈建議給唯讀帳號**——這在工具描述與設定頁上都要講

⚠️ **所以 MSSQL 這一支的驅動層防護比 Postgres / MySQL 弱**，誠實寫在這裡，不要假裝
一樣安全。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ...core.context import Context, plugin
from ..secrets.types import CredentialRef, SecretError
from .base import (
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
class MssqlSourceConfig:
    """一個 SQL Server 資料來源的設定。"""

    name: str
    dsn: str
    """``mssql://user@host:1433/dbname``——**不含密碼**。"""
    credential: CredentialRef = field(default_factory=CredentialRef)
    description: str = ""
    timeout_seconds: float = QUERY_TIMEOUT


def check_dsn(dsn: str) -> str:
    """檢查連線字串（規則同其他：**密碼不准寫在裡面**）。"""
    text = dsn.strip()
    parts = urlsplit(text)
    if parts.scheme not in ("mssql", "sqlserver"):
        raise DataSourceError(f"連線字串要以 mssql:// 開頭：{text[:40]!r}")
    if not parts.hostname:
        raise DataSourceError("連線字串裡沒有主機")
    if not parts.path.strip("/"):
        raise DataSourceError("連線字串裡沒有資料庫名稱（mssql://user@host:1433/dbname）")
    if parts.password:
        raise DataSourceError(
            "連線字串裡不要放密碼（settings.json 不加密）。密碼請用憑證欄位。"
        )
    return text


class MssqlSource(SqlSource):
    """對著一個 SQL Server 跑唯讀查詢。"""

    def __init__(self, settings: MssqlSourceConfig, secrets: Any = None) -> None:
        self._settings = settings
        self._secrets = secrets
        self._parts = urlsplit(settings.dsn)

    @property
    def description(self) -> str:
        return (
            self._settings.description
            or f"SQL Server：{self._parts.hostname}{self._parts.path}"
        )

    async def describe(self) -> tuple[Table, ...]:
        rows = await asyncio.to_thread(
            self._fetch,
            "SELECT table_schema, table_name, column_name, data_type "
            "FROM information_schema.columns "
            "ORDER BY table_schema, table_name, ordinal_position",
            MAX_SCHEMA_COLUMNS,
        )
        grouped: dict[str, list[Column]] = {}
        for schema, table, column, kind in rows:
            # dbo 是預設 schema，短名就好；其餘保留完整名字。
            key = str(table) if schema == "dbo" else f"{schema}.{table}"
            grouped.setdefault(key, []).append(Column(name=str(column), type=str(kind or "")))
        return tuple(
            Table(name=name, columns=tuple(columns)) for name, columns in grouped.items()
        )

    async def _run(self, sql: str, limit: int) -> Rows:
        return await asyncio.to_thread(self._query, sql, limit)

    # ── 實際執行 ────────────────────────────────────────────────────────

    def _connect(self):
        try:
            import pytds
        except ImportError:  # pragma: no cover
            raise DataSourceError(
                "要接 SQL Server 需要 python-tds（pip install python-tds）"
            ) from None

        parts = self._parts
        try:
            return pytds.connect(
                server=parts.hostname,
                port=parts.port or 1433,
                user=parts.username or "",
                password=self._password(),
                database=parts.path.strip("/"),
                login_timeout=int(self._settings.timeout_seconds),
                timeout=int(self._settings.timeout_seconds),
                autocommit=True,
            )
        except DataSourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DataSourceError(f"連不上 {_safe(parts)}：{_clean(exc)}") from None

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
                return [tuple(row) for row in cursor.fetchmany(limit)]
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
                fetched = [tuple(row) for row in cursor.fetchmany(limit + 1)]
        finally:
            connection.close()
        rows, cut = truncate(fetched, limit)
        return Rows(columns=columns, rows=rows, truncated=cut)

    def _hint(self, connection: Any, exc: Exception, sql: str) -> str:
        """名字猜錯時把真的有哪些接在後面。

        MSSQL 講的是 ``Invalid object name 'x'`` 與 ``Invalid column name 'y'``。
        """
        message = str(exc).lower()
        try:
            with connection.cursor() as cursor:
                if "invalid object name" in message:
                    cursor.execute(
                        "SELECT TOP 100 table_name FROM information_schema.tables "
                        "ORDER BY table_name"
                    )
                    return tables_hint([str(row[0]) for row in cursor.fetchall()])
                if "invalid column name" in message:
                    wanted = [name.split(".")[-1] for name in tables_in(sql)]
                    if not wanted:
                        return ""
                    placeholders = ", ".join(["%s"] * len(wanted))
                    cursor.execute(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        f"WHERE table_name IN ({placeholders}) ORDER BY ordinal_position",
                        tuple(wanted),
                    )
                    columns: dict[str, list[str]] = {}
                    for table, column in cursor.fetchall():
                        columns.setdefault(str(table), []).append(str(column))
                    return columns_hint(columns)
        except Exception:  # noqa: BLE001
            return ""
        return ""


def _safe(parts: Any) -> str:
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
def mssql_source_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一個唯讀 SQL Server 資料來源。"""
    settings = config if isinstance(config, MssqlSourceConfig) else _coerce(config)
    check_dsn(settings.dsn)
    secrets = ctx.secrets if ctx.has("secrets") else None
    ctx.datasource.register(settings.name, MssqlSource(settings, secrets))


def _coerce(config: Any) -> MssqlSourceConfig:
    settings = config or {}
    if not settings.get("dsn"):
        raise DataSourceError("SQL Server 資料來源要指定 dsn")
    return MssqlSourceConfig(
        name=settings.get("name", "mssql"),
        dsn=settings["dsn"],
        credential=settings.get("credential") or CredentialRef(),
        description=settings.get("description", ""),
    )


__all__ = [
    "MssqlSource",
    "MssqlSourceConfig",
    "check_dsn",
    "mssql_source_plugin",
]
