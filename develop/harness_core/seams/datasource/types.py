"""[Service Definition] 結構化資料來源接縫（``ctx.datasource``）。

**註冊表型**：一家工廠會同時有產線 MES、品質系統、ERP。查哪一個是**使用者的業務
決定**，而且要並存——所以是註冊表。

⚠️ **這一層存在的理由是「受控的查詢」，不是「方便」。** 資料庫檔案如果放在工作區裡，
agent 用 `read` 就整個讀走了，這層就白做。所以資料庫跟 `state/` 一樣住在工作區外面，
模型**只能**透過這裡問問題。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ...core.json_value import JsonValue


class DataSourceError(RuntimeError):
    """查詢被拒絕，或執行失敗。"""


@dataclass(frozen=True, slots=True)
class Column:
    """一個欄位。"""

    name: str
    type: str = ""
    note: str = ""
    """給模型看的業務註解——「不良數，不含重工」這種。

    **它是內容不是能力**，所以真正的來源是 skills 包裡的語意層，不是這裡。這個欄位
    只是讓 provider 有地方放它。見 ``product-architecture.md`` §3。
    """


@dataclass(frozen=True, slots=True)
class Table:
    """一張表。"""

    name: str
    columns: tuple[Column, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class Rows:
    """一次查詢的結果。"""

    columns: tuple[str, ...] = ()
    rows: tuple[tuple[JsonValue, ...], ...] = field(default_factory=tuple)
    truncated: bool = False
    """有沒有被列數上限砍掉。

    **一定要讓模型知道。** 把截斷過的結果當成全部，它會算出一個看起來很合理的錯誤
    平均值，而且沒有任何跡象顯示哪裡出錯。
    """


Dialect = str
"""查詢語言。``sql``｜``flux``（InfluxDB）｜``mongo``。

⚠️ **不要為了統一而發明一個「通用查詢物件」。** SQL、Flux、Mongo 的心智模型不一樣，
包成一層之後模型要先學我們自己發明的語法——而它本來就會前面三種。所以註冊表是共用的
（一個地方查得到所有來源），**工具是分開的**：`data_query` 只列 SQL 的來源，
`influx_query` 只列 Influx 的，依此類推。見 `product-architecture.md`。
"""


class DataSource(ABC):
    """一個可以問問題的結構化資料來源。"""

    dialect: Dialect = "sql"
    """這個來源吃哪一種查詢語言。決定它會出現在哪個工具的清單裡。"""

    @property
    @abstractmethod
    def description(self) -> str:
        """這是什麼資料，一句話。會寫進工具描述給模型看。"""

    @abstractmethod
    async def describe(self) -> tuple[Table, ...]:
        """有哪些表、哪些欄位。

        **模型不能靠猜。** 沒有這個，它會拿學到的通用 schema 去湊，然後每次查詢都
        因為欄位名不對而失敗一輪。
        """

    @abstractmethod
    async def query(self, sql: str, limit: int) -> Rows:
        """跑一個唯讀查詢。

        :param sql: 查詢語句。
        :param limit: 最多回幾列。
        :returns: 結果。
        :raises DataSourceError: 語句被拒絕或執行失敗。
        """


__all__ = ["Column", "DataSource", "DataSourceError", "Dialect", "Rows", "Table"]
