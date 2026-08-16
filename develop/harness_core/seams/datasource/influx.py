"""[Service Provider] 唯讀的 InfluxDB 2.x（Flux）。

## ⚠️ 它不吃 SQL，所以它有自己的工具

Flux 是另一種語言，心智模型也不同（管線、時間範圍是必要的、回的是多張表）。把它包成
`data_query` 的一種方言，模型就得先學我們自己發明的抽象——而它本來就會 Flux。所以
`dialect = "flux"`，由 `influx_query` 這個工具服務（見 `types.Dialect`）。

## 唯讀

Flux 的查詢端點（`/api/v2/query`）**本來就只能讀**——寫入是另一個端點（`/api/v2/write`），
而我們根本不會去打它。這比 SQL 那邊乾淨：不是「擋掉寫入語法」，是**那條路不存在**。

真正要擋的是另外兩件事：

* ``to()`` 這個 Flux 函式會把結果**寫回**另一個 bucket → 明確擋掉
* token 的權限由使用者給，**建議給唯讀 token**（設定頁會講）

## 時間範圍

Flux 幾乎每個查詢都要 `range(start: ...)`；忘了寫的話 InfluxDB 會直接報錯。工具描述裡
會給一個可以照抄的樣板——這比讓模型自己回想語法可靠得多。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from ...core.context import Context, plugin
from ..secrets.types import CredentialRef, SecretError
from .base import MAX_ROWS, QUERY_TIMEOUT, jsonable, truncate
from .types import Column, DataSource, DataSourceError, Rows, Table

FORBIDDEN_FLUX = re.compile(r"\b(to|experimental\.to)\s*\(", re.IGNORECASE)
"""``to()`` 會把查詢結果寫進另一個 bucket——那是寫入，不是查詢。"""

SKIP_COLUMNS = {"result", "table", "_start", "_stop"}
"""Flux 回的 CSV 裡的內務欄位。留著只會佔 context，而且模型會拿它們去推理。"""


@dataclass(frozen=True, slots=True)
class InfluxSourceConfig:
    """一個 InfluxDB 2.x 資料來源的設定。"""

    name: str
    url: str
    """``http://host:8086``。"""
    org: str
    bucket: str
    """預設的 bucket。查詢裡可以指定別的，這個只是寫進工具描述讓模型有得抄。"""
    credential: CredentialRef = field(default_factory=CredentialRef)
    """API token。**建議給唯讀 token。**"""
    description: str = ""
    timeout_seconds: float = QUERY_TIMEOUT


def check_url(url: str) -> str:
    """檢查端點。"""
    text = url.strip().rstrip("/")
    if not text.startswith(("http://", "https://")):
        raise DataSourceError(f"InfluxDB 端點要以 http(s):// 開頭：{text[:40]!r}")
    return text


def check_flux(query: str) -> str:
    """擋掉會寫入的 Flux。"""
    text = query.strip()
    if not text:
        raise DataSourceError("查詢是空的")
    found = FORBIDDEN_FLUX.search(text)
    if found:
        raise DataSourceError(
            f"Flux 的 {found.group(0).strip()} 會把結果寫進 bucket，這裡只能讀"
        )
    return text


class InfluxSource(DataSource):
    """對著一個 InfluxDB 2.x 跑 Flux 查詢。"""

    dialect = "flux"

    def __init__(self, settings: InfluxSourceConfig, secrets: Any = None) -> None:
        self._settings = settings
        self._secrets = secrets

    @property
    def description(self) -> str:
        return (
            self._settings.description
            or f"InfluxDB：{self._settings.org}/{self._settings.bucket}"
        )

    async def describe(self) -> tuple[Table, ...]:
        """列出 measurement 與它們的欄位。

        Influx 沒有「表」，但 measurement + field + tag 對得上——**用同一個詞彙回報**，
        模型才不必為了這個來源另外學一套。
        """
        bucket = self._settings.bucket
        measurements = await self._flux(
            f'import "influxdata/influxdb/schema"\n'
            f'schema.measurements(bucket: "{bucket}")',
            200,
        )
        tables: list[Table] = []
        for row in measurements.rows[:50]:
            name = str(row[-1])
            keys = await self._flux(
                f'import "influxdata/influxdb/schema"\n'
                f'schema.measurementFieldKeys(bucket: "{bucket}", measurement: "{name}")',
                200,
            )
            tags = await self._flux(
                f'import "influxdata/influxdb/schema"\n'
                f'schema.measurementTagKeys(bucket: "{bucket}", measurement: "{name}")',
                200,
            )
            columns = [Column(name=str(one[-1]), type="field") for one in keys.rows]
            columns += [
                Column(name=str(one[-1]), type="tag")
                for one in tags.rows
                if not str(one[-1]).startswith("_")
            ]
            tables.append(Table(name=name, columns=tuple(columns), note=f"bucket: {bucket}"))
        return tuple(tables)

    async def query(self, sql: str, limit: int = MAX_ROWS) -> Rows:
        """跑一段 Flux。

        :param sql: Flux 查詢（參數名沿用介面，實際上不是 SQL）。
        """
        return await self._flux(check_flux(sql), max(1, min(limit, MAX_ROWS)))

    # ── HTTP ────────────────────────────────────────────────────────────

    async def _flux(self, query: str, limit: int) -> Rows:
        token = self._token()
        url = f"{check_url(self._settings.url)}/api/v2/query"
        try:
            async with httpx.AsyncClient(timeout=self._settings.timeout_seconds) as client:
                response = await client.post(
                    url,
                    params={"org": self._settings.org},
                    headers={
                        "authorization": f"Token {token}" if token else "",
                        "content-type": "application/vnd.flux",
                        "accept": "application/csv",
                    },
                    content=query.encode("utf-8"),
                )
        except httpx.HTTPError as exc:
            raise DataSourceError(f"連不上 {self._settings.url}：{exc}") from None
        if response.status_code >= 400:
            # Influx 的錯誤訊息本身就寫得不錯（會指出 Flux 的哪一行），原樣轉給模型。
            raise DataSourceError(f"查詢失敗（HTTP {response.status_code}）：{_detail(response)}")
        return _parse_csv(response.text, limit)

    def _token(self) -> str:
        if self._settings.credential.kind == "none" or self._secrets is None:
            return ""
        try:
            return self._secrets.resolve(self._settings.credential) or ""
        except SecretError as exc:
            raise DataSourceError(f"拿不到 {self._settings.name} 的 token：{exc}") from None


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        return str(payload.get("message") or payload)[:300]
    except ValueError:
        return response.text[:300]


def _parse_csv(text: str, limit: int) -> Rows:
    """把 Flux 的 annotated CSV 轉成列。

    ⚠️ Flux 可以回**多張表**（不同的 group key），中間夾著空行與 ``#`` 開頭的註解列。
    這裡把它們攤平成一張——模型要的是資料，不是 Flux 的內部結構；真的需要分組的時候
    `_measurement` / `_field` 欄位還在。
    """
    columns: list[str] = []
    keep: list[int] = []
    rows: list[tuple] = []
    for line in csv.reader(io.StringIO(text)):
        if not line or line[0].startswith("#"):
            continue
        if not columns or (line[0] == "" and line[1:2] == ["result"]):
            header = line
            keep = [i for i, name in enumerate(header) if name and name not in SKIP_COLUMNS]
            columns = [header[i] for i in keep]
            continue
        rows.append(tuple(jsonable(line[i]) if i < len(line) else None for i in keep))
        if len(rows) > limit:
            break
    values, cut = truncate(rows, limit)
    return Rows(columns=tuple(columns), rows=values, truncated=cut)


@plugin("datasource")
def influx_source_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一個 InfluxDB 資料來源。"""
    settings = config if isinstance(config, InfluxSourceConfig) else _coerce(config)
    check_url(settings.url)
    secrets = ctx.secrets if ctx.has("secrets") else None
    ctx.datasource.register(settings.name, InfluxSource(settings, secrets))


def _coerce(config: Any) -> InfluxSourceConfig:
    settings = config or {}
    if not settings.get("url"):
        raise DataSourceError("InfluxDB 資料來源要指定 url")
    return InfluxSourceConfig(
        name=settings.get("name", "influx"),
        url=settings["url"],
        org=settings.get("org", ""),
        bucket=settings.get("bucket", ""),
        credential=settings.get("credential") or CredentialRef(),
        description=settings.get("description", ""),
    )


__all__ = [
    "FORBIDDEN_FLUX",
    "InfluxSource",
    "InfluxSourceConfig",
    "check_flux",
    "check_url",
    "influx_source_plugin",
]
