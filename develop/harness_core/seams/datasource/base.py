"""所有 SQL 資料來源共用的那一層。

一開始只有 SQLite，這些邏輯就寫在它裡面。接第二個（Postgres）的時候如果各寫一次，
**兩份會慢慢分岔**——而分岔的方式特別難發現：某一個 provider 忘了回報截斷、某一個的
唯讀檢查漏了一個關鍵字，症狀都是「平常都對，某一次結果怪怪的」。

## 共用的是「規矩」，不是「怎麼連線」

| 共用（這裡） | 各自的（provider） |
|---|---|
| 只接受 SELECT / WITH | 怎麼開連線 |
| 明顯的寫入關鍵字擋掉 | **驅動層的唯讀怎麼設**（`mode=ro` vs `READ ONLY`） |
| 列數上限、**截斷要說出來** | 怎麼列出表與欄位 |
| 名字猜錯時把有哪些接在錯誤後面 | 錯誤訊息長什麼樣（每家不一樣） |
| 儲存格轉成無損 JSON | |

⚠️ **關鍵字檢查永遠是第二層。** 主線是「那件事在這條連線上做不到」——SQLite 用
``mode=ro``，Postgres 用唯讀交易。少了那一層，這裡的正則就是唯一防線，而正則擋不住
一個想繞的人。
"""

from __future__ import annotations

import re
from abc import abstractmethod
from typing import Any

from .types import DataSource, DataSourceError, Rows

FORBIDDEN = re.compile(
    r"\b(attach|detach|pragma|vacuum|insert|update|delete|drop|alter|create|replace|"
    r"grant|revoke|copy|truncate|call|do)\b",
    re.IGNORECASE,
)
"""明顯不該出現在查詢裡的關鍵字。

比 SQLite 那版多了幾個 Postgres 才有的（``copy`` 可以寫檔案、``do`` 可以跑
PL/pgSQL、``call`` 可以叫預存程序）——**擋得住的東西要一起擋**，不要讓「這個 provider
比較寬鬆」變成一件要記住的事。
"""

MAX_ROWS = 500
"""單次查詢的列數上限。

不是怕慢，是**怕 context 被灌爆**——一次 SELECT * 回三萬列，模型後面什麼都做不了，
而且那三萬列會永遠留在 session log 裡，之後每一次請求都重送一遍。
"""

QUERY_TIMEOUT = 15.0


class SqlSource(DataSource):
    """吃 SQL 的資料來源的共同骨架。

    子類別只要實作「怎麼連、怎麼看結構、錯誤要怎麼補充」，其餘的規矩由這裡保證。
    """

    @abstractmethod
    async def _run(self, sql: str, limit: int) -> Rows:
        """真的去跑查詢。**已經過了語句檢查**，限制也夾好了。"""

    async def query(self, sql: str, limit: int = MAX_ROWS) -> Rows:
        """跑一個唯讀查詢。

        :param sql: 查詢語句。
        :param limit: 最多回幾列。
        :returns: 結果。
        :raises DataSourceError: 語句不是唯讀的，或執行失敗。
        """
        statement = check_statement(sql)
        return await self._run(statement, max(1, min(limit, MAX_ROWS)))


def check_statement(sql: str) -> str:
    """把語句檢查一遍，回傳正規化之後的版本。

    :param sql: 模型給的語句。
    :returns: 去掉前後空白與尾端分號的語句。
    :raises DataSourceError: 空的、不是 SELECT / WITH 開頭、或含有寫入類關鍵字。
    """
    statement = sql.strip().rstrip(";").strip()
    if not statement:
        raise DataSourceError("查詢是空的")
    if not re.match(r"^(select|with)\b", statement, re.IGNORECASE):
        raise DataSourceError("只接受 SELECT / WITH 開頭的查詢")
    found = FORBIDDEN.search(statement)
    if found:
        raise DataSourceError(f"查詢裡不能出現 '{found.group(0)}'")
    return statement


def truncate(rows: list[tuple], limit: int) -> tuple[tuple[tuple, ...], bool]:
    """切到上限，並回報有沒有被切。

    呼叫端要多抓一列（``limit + 1``）——不然「剛好 limit 列」跟「還有更多」分不出來。

    :param rows: 抓回來的列（比 limit 多一列）。
    :param limit: 上限。
    :returns: ``(切好的列, 有沒有被截斷)``。
    """
    cut = len(rows) > limit
    return tuple(tuple(jsonable(cell) for cell in row) for row in rows[:limit]), cut


def jsonable(cell: Any) -> Any:
    """把儲存格轉成無損 JSON 放得下的東西。

    工具結果必須是 JSON（不變式 #1：進到模型的東西要能從 log 重建）。而資料庫回得出
    bytes、Decimal、date、UUID——**每一種都要有明確的處理**，不能靠 `str()` 兜底之後
    才發現日期變成了看不懂的格式。
    """
    import datetime
    import decimal
    import uuid

    if cell is None or isinstance(cell, (str, int, float, bool)):
        return cell
    if isinstance(cell, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(cell))} bytes>"
    if isinstance(cell, decimal.Decimal):
        # ⚠️ 轉 float 會掉精度，而這裡最常見的就是金額與比率。用字串保留原樣。
        return str(cell)
    if isinstance(cell, (datetime.datetime, datetime.date, datetime.time)):
        return cell.isoformat()
    if isinstance(cell, uuid.UUID):
        return str(cell)
    if isinstance(cell, (list, tuple)):
        return [jsonable(one) for one in cell]
    if isinstance(cell, dict):
        return {str(key): jsonable(value) for key, value in cell.items()}
    return str(cell)


def tables_hint(names: list[str]) -> str:
    """表名猜錯時接在錯誤後面的那句話。

    **實測三次、三次都先猜表名。** 工具描述裡寫「不要猜」沒有用——模型是照它學過的命名
    慣例猜，不是照描述填。擋不住猜，但可以讓**一次撞牆就夠**。
    """
    return f"。這個來源有這些表：{', '.join(names) or '（一張都沒有）'}"


def columns_hint(columns: dict[str, list[str]]) -> str:
    """欄位猜錯時的那句話。

    **只列查詢提到的那些表**——把整個資料庫的欄位都倒出來，等於用另一種方式把 context
    塞爆。
    """
    parts = [f"{table}({', '.join(cols)})" for table, cols in columns.items() if cols]
    return f"。可用的欄位：{'；'.join(parts)}" if parts else ""


def tables_in(sql: str) -> list[str]:
    """從 SQL 裡撈出提到的表名。

    ⚠️ 要從 **SQL** 撈，不是從錯誤訊息——訊息裡通常只有欄位名。
    """
    found = re.findall(r"\b(?:from|join)\s+[\"'`]?([\w.]+)", sql, re.IGNORECASE)
    return list(dict.fromkeys(found))


__all__ = [
    "FORBIDDEN",
    "MAX_ROWS",
    "QUERY_TIMEOUT",
    "SqlSource",
    "check_statement",
    "columns_hint",
    "jsonable",
    "tables_hint",
    "tables_in",
    "truncate",
]
