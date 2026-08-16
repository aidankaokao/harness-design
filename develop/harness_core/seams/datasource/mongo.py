"""[Service Provider] 唯讀的 MongoDB。

## ⚠️ 沒有固定 schema，所以 `describe()` 是**抽樣推斷**

關聯式資料庫的 `describe()` 是事實；Mongo 的是猜測——同一個 collection 裡的文件可以
長得完全不一樣。所以這裡抽樣前 N 筆、把出現過的欄位列出來，**並且在 note 裡講明它是
抽樣結果**。不講的話，模型會把「抽樣沒看到的欄位」當成「不存在」，然後很有自信地說
那份資料裡沒有那個東西。

## 唯讀是「這條路不存在」

查詢只走 `find`（以及 `count`）。**沒有任何入口可以叫 update / delete / aggregate 的
`$out`**——不是擋掉，是根本沒實作。這比 SQL 那邊的關鍵字檢查乾淨得多。

⚠️ `aggregate` 目前不支援：它的 `$out` / `$merge` 會寫回資料庫，要支援就得先做一層
pipeline 檢查。**先誠實地少一個功能，不要先開一個要靠檢查才安全的門。**

## 查詢長什麼樣

`query()` 收的是一段 **JSON**（不是 SQL），因為 Mongo 的查詢本來就是文件：

```json
{"collection": "orders", "filter": {"status": "done"}, "sort": {"date": -1}, "limit": 20}
```

模型本來就會寫這個形狀，比我們自己發明一套語法可靠。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ...core.context import Context, plugin
from ..secrets.types import CredentialRef, SecretError
from .base import MAX_ROWS, QUERY_TIMEOUT, jsonable, truncate
from .types import Column, DataSource, DataSourceError, Rows, Table

SAMPLE_SIZE = 50
"""`describe()` 抽樣幾筆來推斷欄位。

抽太少會漏掉不常出現的欄位，抽太多會慢——50 筆是「看得到主要形狀」的量，而**推斷本來
就不保證完整**，所以再多也只是把猜測包裝得更像事實。
"""

MAX_COLLECTIONS = 50


@dataclass(frozen=True, slots=True)
class MongoSourceConfig:
    """一個 MongoDB 資料來源的設定。"""

    name: str
    dsn: str
    """``mongodb://user@host:27017/dbname``——**不含密碼**。"""
    credential: CredentialRef = field(default_factory=CredentialRef)
    description: str = ""
    timeout_seconds: float = QUERY_TIMEOUT


def check_dsn(dsn: str) -> str:
    """檢查連線字串（規則同其他：**密碼不准寫在裡面**）。"""
    text = dsn.strip()
    parts = urlsplit(text)
    if parts.scheme not in ("mongodb", "mongodb+srv"):
        raise DataSourceError(f"連線字串要以 mongodb:// 開頭：{text[:40]!r}")
    if not parts.hostname:
        raise DataSourceError("連線字串裡沒有主機")
    if not parts.path.strip("/"):
        raise DataSourceError("連線字串裡沒有資料庫名稱（mongodb://user@host:27017/dbname）")
    if parts.password:
        raise DataSourceError(
            "連線字串裡不要放密碼（settings.json 不加密）。密碼請用憑證欄位。"
        )
    return text


def parse_query(raw: str) -> dict[str, Any]:
    """把模型給的 JSON 查詢讀出來。

    :param raw: JSON 字串。
    :returns: ``{collection, filter, projection, sort, limit}``。
    :raises DataSourceError: 不是 JSON、沒指定 collection、或用了不支援的鍵。
    """
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DataSourceError(f"查詢要是一段 JSON：{exc}") from None
    if not isinstance(payload, dict):
        raise DataSourceError("查詢的最外層要是一個物件")
    collection = str(payload.get("collection") or "").strip()
    if not collection:
        raise DataSourceError('查詢要指定 collection，例如 {"collection": "orders", ...}')

    allowed = {"collection", "filter", "projection", "sort", "limit"}
    extra = set(payload) - allowed
    if extra:
        # ⚠️ **大聲拒絕不認得的鍵**。悄悄忽略 `update` 會讓模型以為自己改了資料，
        # 然後在後面的推理裡把那件事當成已經發生。
        raise DataSourceError(
            f"不支援的查詢鍵：{sorted(extra)}。只能用 {sorted(allowed - {'collection'})}"
        )
    return {
        "collection": collection,
        "filter": payload.get("filter") or {},
        "projection": payload.get("projection"),
        "sort": payload.get("sort"),
        "limit": payload.get("limit"),
    }


class MongoSource(DataSource):
    """對著一個 MongoDB 跑唯讀查詢。"""

    dialect = "mongo"

    def __init__(self, settings: MongoSourceConfig, secrets: Any = None) -> None:
        self._settings = settings
        self._secrets = secrets
        self._parts = urlsplit(settings.dsn)

    @property
    def description(self) -> str:
        return (
            self._settings.description
            or f"MongoDB：{self._parts.hostname}{self._parts.path}"
        )

    async def describe(self) -> tuple[Table, ...]:
        return await asyncio.to_thread(self._describe)

    async def query(self, sql: str, limit: int = MAX_ROWS) -> Rows:
        """跑一個 find。

        :param sql: JSON 查詢（參數名沿用介面，實際上不是 SQL）。
        """
        return await asyncio.to_thread(
            self._find, parse_query(sql), max(1, min(limit, MAX_ROWS))
        )

    # ── 實際執行 ────────────────────────────────────────────────────────

    def _client(self):
        try:
            from pymongo import MongoClient
        except ImportError:  # pragma: no cover
            raise DataSourceError("要接 MongoDB 需要 pymongo（pip install pymongo）") from None

        password = self._password()
        parts = self._parts
        if parts.username and not password:
            # pymongo 這時會丟「A password is required」，而那句話會讓人以為是
            # 伺服器的要求。**真正的原因是我們自己少給了東西**，就要這樣講。
            raise DataSourceError(
                f"連線字串裡有使用者 '{parts.username}'，但沒有給密碼——請填憑證欄位"
            )
        try:
            return MongoClient(
                self._settings.dsn,
                password=password or None,
                serverSelectionTimeoutMS=int(self._settings.timeout_seconds * 1000),
                connectTimeoutMS=int(self._settings.timeout_seconds * 1000),
            )
        except Exception as exc:  # noqa: BLE001
            raise DataSourceError(f"連不上 {_safe(parts)}：{_clean(exc)}") from None

    def _database(self, client):
        name = self._parts.path.strip("/")
        return client[name]

    def _password(self) -> str:
        if self._settings.credential.kind == "none" or self._secrets is None:
            return ""
        try:
            return self._secrets.resolve(self._settings.credential) or ""
        except SecretError as exc:
            raise DataSourceError(f"拿不到 {self._settings.name} 的密碼：{exc}") from None

    def _describe(self) -> tuple[Table, ...]:
        client = self._client()
        try:
            database = self._database(client)
            tables = []
            for name in sorted(database.list_collection_names())[:MAX_COLLECTIONS]:
                fields: dict[str, str] = {}
                for document in database[name].find({}, limit=SAMPLE_SIZE):
                    for key, value in document.items():
                        fields.setdefault(key, type(value).__name__)
                tables.append(
                    Table(
                        name=name,
                        columns=tuple(
                            Column(name=key, type=kind) for key, kind in fields.items()
                        ),
                        # ⚠️ 一定要講。不講的話模型會把「抽樣沒看到」當成「不存在」。
                        note=f"⚠️ 欄位是從前 {SAMPLE_SIZE} 筆抽樣推斷的，不保證完整",
                    )
                )
            return tuple(tables)
        except DataSourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DataSourceError(f"讀不到結構：{_clean(exc)}") from None
        finally:
            client.close()

    def _find(self, request: dict[str, Any], limit: int) -> Rows:
        client = self._client()
        try:
            database = self._database(client)
            names = database.list_collection_names()
            if request["collection"] not in names:
                # 同 SQL 那邊：猜錯就把有哪些接在後面，讓一次撞牆就夠。
                raise DataSourceError(
                    f"沒有 collection '{request['collection']}'。"
                    f"這個來源有：{', '.join(sorted(names)[:50]) or '（一個都沒有）'}"
                )
            cursor = database[request["collection"]].find(
                request["filter"], request["projection"]
            )
            if request["sort"]:
                cursor = cursor.sort(list(request["sort"].items()))
            wanted = min(int(request["limit"] or limit), limit)
            documents = list(cursor.limit(wanted + 1))
        except DataSourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DataSourceError(f"查詢失敗：{_clean(exc)}") from None
        finally:
            client.close()

        # 文件的鍵不一定一樣——**把出現過的鍵聯集起來當欄位**，缺的補 None。
        columns: list[str] = []
        for document in documents[:wanted]:
            for key in document:
                if key not in columns:
                    columns.append(key)
        rows = [tuple(jsonable(one.get(key)) for key in columns) for one in documents]
        values, cut = truncate(rows, wanted)
        return Rows(columns=tuple(columns), rows=values, truncated=cut)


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
def mongo_source_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一個唯讀 MongoDB 資料來源。"""
    settings = config if isinstance(config, MongoSourceConfig) else _coerce(config)
    check_dsn(settings.dsn)
    secrets = ctx.secrets if ctx.has("secrets") else None
    ctx.datasource.register(settings.name, MongoSource(settings, secrets))


def _coerce(config: Any) -> MongoSourceConfig:
    settings = config or {}
    if not settings.get("dsn"):
        raise DataSourceError("MongoDB 資料來源要指定 dsn")
    return MongoSourceConfig(
        name=settings.get("name", "mongo"),
        dsn=settings["dsn"],
        credential=settings.get("credential") or CredentialRef(),
        description=settings.get("description", ""),
    )


__all__ = [
    "SAMPLE_SIZE",
    "MongoSource",
    "MongoSourceConfig",
    "check_dsn",
    "mongo_source_plugin",
    "parse_query",
]
