"""工具的 UI 呈現意圖。

工具**不回傳畫面**，回傳「我是哪一類 + 我的資料」。裡面沒有 HTML、顏色、字體——
網頁、桌面、CLI 各自決定怎麼畫那幾種卡片。

好處是判斷邏輯從 UI 搬到工具身上：**UI 只要認識六種卡片（固定的），不用認識 N 個
工具**。加一個用既有卡片的新工具，三套 UI 一行都不用改。

⚠️ ``present_call`` / ``present_result`` **必須是純函數**——只准用手上有的東西算，
不准去外面查。因為它們會被呼叫兩次：即時串流一次，三個月後從 log 重播一次。現場去
讀檔案的話，重播畫出來的 diff 是「當時的舊版 vs 今天的版本」，一個從沒發生過的
變更，而且使用者不會知道畫面是錯的。要用的東西在執行當下就存進 ``meta``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Union

from ..json_value import JsonValue

ToolCallKind = Literal[
    "read", "edit", "delete", "move", "search", "execute", "fetch", "other"
]
"""generic 卡片上的圖示分類。"""


@dataclass(frozen=True, slots=True)
class FileLocation:
    """一個工具讀寫的位置，供編輯器跟隨。"""

    path: str
    line: int | None = None


@dataclass(frozen=True, slots=True)
class FileDiff:
    """一次檔案變更。``old_text`` 為 ``None`` 表示新建檔案。"""

    path: str
    old_text: str | None
    new_text: str


@dataclass(frozen=True, slots=True)
class ReadFileLine:
    """讀檔視窗裡的一行，``number`` 是 1-based。"""

    number: int
    text: str


# ── 進行中的卡片 ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GenericCall:
    """預設卡片。"""

    title: str
    kind: ToolCallKind = "other"
    raw_input: JsonValue = None
    locations: tuple[FileLocation, ...] = ()
    card: Literal["generic"] = "generic"


@dataclass(frozen=True, slots=True)
class TerminalCall:
    """要跑一個指令。"""

    title: str
    description: str | None = None
    cwd: str | None = None
    card: Literal["terminal"] = "terminal"


@dataclass(frozen=True, slots=True)
class DiffCall:
    """要改一個檔案。"""

    title: str
    diffs: tuple[FileDiff, ...] = ()
    locations: tuple[FileLocation, ...] = ()
    card: Literal["diff"] = "diff"


ToolCallView = Union[GenericCall, TerminalCall, DiffCall]
"""工具想讓「進行中」狀態被畫成什麼。"""


# ── 完成的卡片 ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GenericResult:
    """預設卡片。"""

    title: str | None = None
    content: str | None = None
    card: Literal["generic"] = "generic"


@dataclass(frozen=True, slots=True)
class TerminalResult:
    """指令跑完了。UI 沒有終端卡片時可退回渲染成 console 區塊。"""

    title: str | None = None
    output: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    card: Literal["terminal"] = "terminal"


@dataclass(frozen=True, slots=True)
class DiffResult:
    """檔案改完了。完成的卡片會取代進行中的卡片，所以即使跟呼叫時重複也要回傳。"""

    diffs: tuple[FileDiff, ...] = ()
    title: str | None = None
    card: Literal["diff"] = "diff"


@dataclass(frozen=True, slots=True)
class SearchResult:
    """搜尋完成。

    ``truncated`` / ``total`` 讓 UI **不會把被截斷的結果呈現成完整的**。
    """

    shape: Literal["matches", "paths"]
    truncated: bool = False
    total: int = 0
    title: str | None = None
    card: Literal["search"] = "search"


@dataclass(frozen=True, slots=True)
class ReadResult:
    """讀檔完成。``offset`` 是視窗要求的 1-based 起始行，即使 ``lines`` 是空的也保留。"""

    path: str
    offset: int = 1
    lines: tuple[ReadFileLine, ...] = ()
    total_lines: int = 0
    lang: str | None = None
    title: str | None = None
    content: str | None = None
    card: Literal["read"] = "read"


@dataclass(frozen=True, slots=True)
class WebResult:
    """網頁擷取完成。"""

    kind: Literal["search", "fetch"]
    url: str | None = None
    status_code: int | None = None
    truncated: bool = False
    title: str | None = None
    card: Literal["web"] = "web"


ToolResultView = Union[
    GenericResult, TerminalResult, DiffResult, SearchResult, ReadResult, WebResult
]
"""工具想讓「完成」狀態被畫成什麼。UI 不認得就退回顯示原始結果內容——不會壞，只是比較醜。"""


__all__ = [
    "DiffCall",
    "DiffResult",
    "FileDiff",
    "FileLocation",
    "GenericCall",
    "GenericResult",
    "ReadFileLine",
    "ReadResult",
    "SearchResult",
    "TerminalCall",
    "TerminalResult",
    "ToolCallKind",
    "ToolCallView",
    "ToolResultView",
    "WebResult",
]
