"""把 ``ctx.settings`` 裡的資料來源掛到 ``ctx.datasource``，設定改了就重掛。

跟 `llm_routes.py` 同一個位置、同一個理由：**這是「設定」與「能力」之間的那條線**。
註冊表只知道有哪些來源可用，設定只知道使用者填了什麼——這個服務把後者變成前者，
而且是可以重跑的：使用者在設定頁加一個資料庫，下一個 turn 就查得到，不必重啟。

## ⚠️ 工具的 schema 是在註冊那一刻定型的

`data_query` 的 `source` 參數是一個 **enum**，列出當時有哪些來源（`datasource/tool.py`
開頭就寫了）。所以執行期加一個來源，光是把它放進註冊表還不夠——**模型看到的工具描述
仍然是舊的**，它會以為那個來源不存在。

所以這裡在來源變動時**把工具整組拆掉重註冊**。tools 註冊是 disposer 式的，拆掉重來
是乾淨的；而且 prompt 每個 step 重組一次，下一個 step 就會看到新的 schema。

第一個來源被加進來時工具才會第一次出現，最後一個被刪掉時工具會整組消失——**沒有來源
的查詢工具是一個註定失敗的工具**，那比沒有工具糟。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..core.context import Context, Service
from ..core.disposable import Disposer
from ..seams.datasource.influx import (
    InfluxSource,
    InfluxSourceConfig,
    check_url as influx_url,
)
from ..seams.datasource.mongo import (
    MongoSource,
    MongoSourceConfig,
    check_dsn as mongo_dsn,
)
from ..seams.datasource.mssql import (
    MssqlSource,
    MssqlSourceConfig,
    check_dsn as mssql_dsn,
)
from ..seams.datasource.mysql import (
    MysqlSource,
    MysqlSourceConfig,
    check_dsn as mysql_dsn,
)
from ..seams.datasource.postgres import (
    PostgresSource,
    PostgresSourceConfig,
    check_dsn as postgres_dsn,
)
from ..seams.datasource.sqlite import SqliteSource, SqliteSourceConfig
from ..seams.datasource.tool import tools_for
from ..seams.settings.types import DataSourceRecord
from ..seams.datasource.types import DataSourceError
from ..seams.world import WorldError

logger = logging.getLogger(__name__)


class DataSources(Service):
    """把設定裡的資料來源同步到 ``ctx.datasource``，並跟著重掛工具。"""

    name = "datasources"
    inject = ("datasource", "settings", "tools", "world")

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)
        # 記著「掛了什麼」而不只是「掛過」——改了設定要能比對出差異。
        self._live: dict[str, tuple[Disposer, DataSourceRecord]] = {}
        self._tools: list[Disposer] = []

    async def start(self) -> None:
        self.reload()
        self.ctx.on("settings/changed", self.reload)

    async def stop(self) -> None:
        self._drop_tools()
        for disposer, _ in self._live.values():
            disposer()
        self._live.clear()

    def reload(self) -> None:
        """讓註冊表跟設定一致。

        **只動有差異的那些**（同 `llm_routes`）：全部拆掉重掛也會對，但那會讓一個沒被
        改到的來源在重載的瞬間短暫消失，而正在跑的 turn 就會撞上「沒有這個資料來源」。
        """
        wanted = {record.name: record for record in self.ctx.settings.datasources()}
        before = set(self._live)

        for name, (disposer, record) in list(self._live.items()):
            if wanted.get(name) != record:
                disposer()
                del self._live[name]

        for name, record in wanted.items():
            if name in self._live:
                continue
            try:
                self._live[name] = (self._mount(record), record)
            except (WorldError, ValueError, DataSourceError) as exc:
                # 一個壞掉的來源不該讓其他來源跟著不見。**但要喊出來**——安靜跳過的話，
                # 使用者只會看到「我明明加了那個資料庫」。
                logger.warning("資料來源 '%s' 掛不上去：%s", name, exc)

        if set(self._live) != before:
            self._remount_tools()

    def _mount(self, record: DataSourceRecord) -> Disposer:
        """依 kind 建 provider。

        **新增一種資料庫 = 這裡多一個分支 + 一個 provider 檔**，其他地方都不用動：
        註冊表、工具、設定頁的形狀都一樣（`product-architecture.md` 的 provider 矩陣）。
        """
        secrets = self.ctx.secrets if self.ctx.has("secrets") else None

        if record.kind == "postgres":
            return self.ctx.datasource.register(
                record.name,
                PostgresSource(
                    PostgresSourceConfig(
                        name=record.name,
                        dsn=postgres_dsn(record.dsn),
                        credential=record.credential,
                        description=record.description,
                    ),
                    secrets,
                ),
            )
        if record.kind == "mysql":
            return self.ctx.datasource.register(
                record.name,
                MysqlSource(
                    MysqlSourceConfig(
                        name=record.name,
                        dsn=mysql_dsn(record.dsn),
                        credential=record.credential,
                        description=record.description,
                    ),
                    secrets,
                ),
            )
        if record.kind == "mssql":
            return self.ctx.datasource.register(
                record.name,
                MssqlSource(
                    MssqlSourceConfig(
                        name=record.name,
                        dsn=mssql_dsn(record.dsn),
                        credential=record.credential,
                        description=record.description,
                    ),
                    secrets,
                ),
            )
        if record.kind == "mongo":
            return self.ctx.datasource.register(
                record.name,
                MongoSource(
                    MongoSourceConfig(
                        name=record.name,
                        dsn=mongo_dsn(record.dsn),
                        credential=record.credential,
                        description=record.description,
                    ),
                    secrets,
                ),
            )
        if record.kind == "influx":
            return self.ctx.datasource.register(
                record.name,
                InfluxSource(
                    InfluxSourceConfig(
                        name=record.name,
                        url=influx_url(record.options.get("url", "")),
                        org=record.options.get("org", ""),
                        bucket=record.options.get("bucket", ""),
                        credential=record.credential,
                        description=record.description,
                    ),
                    secrets,
                ),
            )

        settings = SqliteSourceConfig(
            name=record.name,
            path=Path(record.path),
            description=record.description,
        )
        # 掛載時再檢查一次工作區邊界。設定寫入時已經擋過，但**工作區可以在之後才改**，
        # 而「安全性不依賴誰先誰後」是這裡的規矩。
        self.ctx.world.assert_outside(settings.path, f"資料來源 '{record.name}'")
        return self.ctx.datasource.register(record.name, SqliteSource(settings))

    def _remount_tools(self) -> None:
        """把 `data_describe` / `data_query` 拆掉重註冊。

        ⚠️ 這是為了讓工具 schema 裡的來源清單跟得上。**不重掛的話，新加的來源在模型
        眼裡不存在**——它會回「沒有這個來源」，而使用者看到的是自己剛剛才加過的名字。
        """
        self._drop_tools()
        self._tools = [
            self.ctx.tools.register(tool) for tool in tools_for(self.ctx.datasource)
        ]

    def _drop_tools(self) -> None:
        for disposer in self._tools:
            disposer()
        self._tools = []


__all__ = ["DataSources"]
