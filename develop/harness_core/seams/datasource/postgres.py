"""[Service Provider] 唯讀的 PostgreSQL 資料來源（Timescale 也是這一支）。

⚠️ **唯讀不是靠關鍵字檢查，是靠交易。** 連線開 ``read_only``，寫入在**伺服器**就被
拒絕（`ERROR: cannot execute INSERT in a read-only transaction`）。`base.py` 的關鍵字
正則是第二層——它擋掉一部分明顯的東西，但「那件事在這條連線上做不到」才是防護。

## ⚠️ 密碼不在連線字串裡

連線字串（DSN）存在 `settings.json`，而**那個檔案不加密**。所以 DSN 只到
`postgresql://user@host:5432/dbname`，密碼走 ``ctx.secrets``——跟 LLM 路由同一條規矩
（`docs/llm-routes-design.md`）。使用者真的把密碼打進 DSN 的話會被**擋下來並說明**，
不是默默存進去。

## Timescale 不需要另一個 provider

它是 Postgres 的 extension，連線、型別、`information_schema` 全部一樣。真的用到
continuous aggregate 那些東西時，差別在**查詢語法**，而語法是模型寫的——provider 這一層
沒有東西要改。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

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

SCHEMA_SQL = """
SELECT table_schema, table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
ORDER BY table_schema, table_name, ordinal_position
"""
"""列出使用者的表與欄位。

排除系統 schema——把 `pg_catalog` 的幾百張表倒給模型，等於用另一種方式把 context 塞爆。
"""

MAX_SCHEMA_COLUMNS = 2000
"""結構最多回幾個欄位。

一個有幾百張表的正式資料庫，`data_describe` 的結果會比整段對話還長。**截斷要說出來**，
而且要建議下一步（用 `schema.table` 縮小範圍）。
"""


@dataclass(frozen=True, slots=True)
class PostgresSourceConfig:
    """一個 Postgres 資料來源的設定。"""

    name: str
    dsn: str
    """``postgresql://user@host:5432/dbname``——**不含密碼**。"""
    credential: CredentialRef = field(default_factory=CredentialRef)
    """密碼的**參照**。每次連線才解析，換掉的密碼下一次就生效。"""
    description: str = ""
    timeout_seconds: float = QUERY_TIMEOUT


def check_dsn(dsn: str) -> str:
    """檢查連線字串。

    :param dsn: 使用者填的連線字串。
    :returns: 去掉前後空白的 DSN。
    :raises DataSourceError: 不是 postgres scheme、沒有主機、或**把密碼寫進去了**。
    """
    text = dsn.strip()
    parts = urlsplit(text)
    if parts.scheme not in ("postgres", "postgresql"):
        raise DataSourceError(
            f"連線字串要以 postgresql:// 開頭：{text[:40]!r}"
        )
    if not parts.hostname:
        raise DataSourceError("連線字串裡沒有主機")
    if parts.password:
        # ⚠️ 大聲擋下來。settings.json 不加密，密碼進去就是一份明文躺在磁碟上，
        # 而且**使用者不會知道**——他以為自己只是填了一個連線字串。
        raise DataSourceError(
            "連線字串裡不要放密碼（settings.json 不加密）。"
            "請寫成 postgresql://使用者@主機:5432/資料庫，密碼用下面的憑證欄位。"
        )
    return text


def with_password(dsn: str, password: str) -> str:
    """把密碼組回連線字串裡，**只在要連線的那一刻**。

    :param dsn: 不含密碼的 DSN。
    :param password: 解析出來的密碼。
    :returns: 可以直接連線的 DSN。
    """
    if not password:
        return dsn
    parts = urlsplit(dsn)
    user = parts.username or ""
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    # quote 一次：密碼裡有 @ 或 / 的話，不跳脫就會把 DSN 解析成別的主機。
    from urllib.parse import quote

    netloc = f"{quote(user)}:{quote(password, safe='')}@{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class PostgresSource(SqlSource):
    """對著一個 Postgres 資料庫跑唯讀查詢。"""

    def __init__(self, settings: PostgresSourceConfig, secrets: Any = None) -> None:
        self._settings = settings
        self._secrets = secrets

    @property
    def description(self) -> str:
        host = urlsplit(self._settings.dsn).hostname or "?"
        return self._settings.description or f"PostgreSQL：{host}"

    async def describe(self) -> tuple[Table, ...]:
        rows = await self._fetch(SCHEMA_SQL, MAX_SCHEMA_COLUMNS + 1)
        truncated = len(rows) > MAX_SCHEMA_COLUMNS
        grouped: dict[str, list[Column]] = {}
        for schema, table, column, kind in rows[:MAX_SCHEMA_COLUMNS]:
            # public 的表用短名（模型寫 SQL 時本來就不必加 schema），其餘保留完整名字。
            key = table if schema == "public" else f"{schema}.{table}"
            grouped.setdefault(key, []).append(Column(name=column, type=kind or ""))
        tables = [
            Table(
                name=name,
                columns=tuple(columns),
                note="（欄位清單被截斷了，用 information_schema 自己縮小範圍）"
                if truncated
                else "",
            )
            for name, columns in grouped.items()
        ]
        return tuple(tables)

    async def _run(self, sql: str, limit: int) -> Rows:
        connection = await self._connect()
        try:
            async with connection.cursor() as cursor:
                try:
                    await cursor.execute(sql)  # type: ignore[arg-type]
                except Exception as exc:  # noqa: BLE001 —— 驅動的例外型別很多種
                    raise DataSourceError(
                        f"查詢失敗：{exc}{await self._hint(connection, exc, sql)}"
                    ) from None
                columns = tuple(d.name for d in (cursor.description or ()))
                fetched = await cursor.fetchmany(limit + 1)
        finally:
            await connection.close()
        rows, cut = truncate([tuple(row) for row in fetched], limit)
        return Rows(columns=columns, rows=rows, truncated=cut)

    # ── 連線 ────────────────────────────────────────────────────────────

    async def _connect(self):
        try:
            import psycopg
        except ImportError:  # pragma: no cover —— 只有拔掉依賴才會走到
            raise DataSourceError(
                "要接 PostgreSQL 需要 psycopg（pip install 'psycopg[binary]'）"
            ) from None

        dsn = with_password(self._settings.dsn, self._password())
        try:
            return await asyncio.wait_for(
                psycopg.AsyncConnection.connect(
                    dsn,
                    # ⚠️ **這一行才是唯讀防護。** 關鍵字檢查是第二層。
                    autocommit=False,
                    options=f"-c default_transaction_read_only=on "
                    f"-c statement_timeout={int(self._settings.timeout_seconds * 1000)}",
                ),
                timeout=self._settings.timeout_seconds,
            )
        except asyncio.TimeoutError:
            raise DataSourceError(
                f"連不上（超過 {self._settings.timeout_seconds:.0f} 秒）：{_safe(self._settings.dsn)}"
            ) from None
        except Exception as exc:  # noqa: BLE001
            # ⚠️ 例外訊息裡可能帶著 DSN（含密碼）。**自己組訊息**，不要原樣往外丟。
            raise DataSourceError(f"連不上 {_safe(self._settings.dsn)}：{_clean(exc)}") from None

    def _password(self) -> str:
        if self._settings.credential.kind == "none" or self._secrets is None:
            return ""
        try:
            return self._secrets.resolve(self._settings.credential) or ""
        except SecretError as exc:
            raise DataSourceError(f"拿不到 {self._settings.name} 的密碼：{exc}") from None

    async def _fetch(self, sql: str, limit: int) -> list[tuple]:
        connection = await self._connect()
        try:
            async with connection.cursor() as cursor:
                await cursor.execute(sql)  # type: ignore[arg-type]
                return [tuple(row) for row in await cursor.fetchmany(limit)]
        except Exception as exc:  # noqa: BLE001
            raise DataSourceError(f"讀不到結構：{_clean(exc)}") from None
        finally:
            await connection.close()

    async def _hint(self, connection: Any, exc: Exception, sql: str) -> str:
        """名字猜錯時把真的有哪些接在後面（同 SQLite，只是訊息長得不一樣）。

        Postgres 講的是 ``relation "x" does not exist`` 與 ``column "y" does not exist``。
        """
        message = str(exc).lower()
        try:
            if "does not exist" not in message:
                return ""
            # ⚠️ 出錯的交易在 Postgres 裡會進入 aborted 狀態，**接下來的查詢一律失敗**。
            # 要先 rollback 才問得到東西——這是 SQLite 沒有的一步。
            await connection.rollback()
            async with connection.cursor() as cursor:
                if "relation" in message:
                    await cursor.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema NOT IN ('pg_catalog','information_schema') "
                        "ORDER BY table_name LIMIT 100"
                    )
                    return tables_hint([row[0] for row in await cursor.fetchall()])
                if "column" in message:
                    wanted = [name.split(".")[-1] for name in tables_in(sql)]
                    if not wanted:
                        return ""
                    await cursor.execute(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_name = ANY(%s) ORDER BY ordinal_position",
                        (wanted,),
                    )
                    columns: dict[str, list[str]] = {}
                    for table, column in await cursor.fetchall():
                        columns.setdefault(table, []).append(column)
                    return columns_hint(columns)
        except Exception:  # noqa: BLE001 —— 補充失敗不該蓋掉主要的錯誤
            return ""
        return ""


def _safe(dsn: str) -> str:
    """把 DSN 變成可以放進錯誤訊息的樣子（**永遠不含密碼**）。"""
    parts = urlsplit(dsn)
    return f"{parts.hostname or '?'}{f':{parts.port}' if parts.port else ''}{parts.path}"


def _clean(exc: Exception) -> str:
    """驅動的錯誤訊息，去掉換行與可能夾帶的連線字串。"""
    text = " ".join(str(exc).split())
    return text[:300]


@plugin("datasource")
def postgres_source_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一個唯讀 Postgres 資料來源。

    :param ctx: 這個插件的 context。
    :param config: :class:`PostgresSourceConfig`。
    """
    settings = config if isinstance(config, PostgresSourceConfig) else _coerce(config)
    check_dsn(settings.dsn)
    secrets = ctx.secrets if ctx.has("secrets") else None
    ctx.datasource.register(settings.name, PostgresSource(settings, secrets))


def _coerce(config: Any) -> PostgresSourceConfig:
    settings = config or {}
    dsn = settings.get("dsn")
    if not dsn:
        raise DataSourceError("Postgres 資料來源要指定 dsn")
    return PostgresSourceConfig(
        name=settings.get("name", "postgres"),
        dsn=dsn,
        credential=settings.get("credential") or CredentialRef(),
        description=settings.get("description", ""),
    )


__all__ = [
    "MAX_ROWS",
    "MAX_SCHEMA_COLUMNS",
    "PostgresSource",
    "PostgresSourceConfig",
    "check_dsn",
    "postgres_source_plugin",
    "with_password",
]
