"""[Service Definition] 檔案系統接縫（``ctx.fs``）。

**單一實作型**：一個 context 只有一個 provider。因為「用哪個檔案系統」是**部署決定**，
呼叫端不需要指定——``read(path)`` 就好，不會說「用 local 讀這個檔」。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


class FsError(Exception):
    """檔案系統操作失敗，帶結構化分類。"""

    def __init__(self, code: str, message: str) -> None:
        """
        :param code: 分類，例如 ``NOT_FOUND`` / ``IS_DIRECTORY``。
        :param message: 人看的說明。
        """
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class FileWindow:
    """一次讀取的結果。

    ``offset`` / ``total_lines`` 讓呼叫端知道自己只看到一部分——UI 才不會把被截斷的
    內容呈現成完整的。
    """

    path: Path
    lines: tuple[str, ...]
    offset: int
    """視窗的第一行，1-based。即使 ``lines`` 是空的也保留。"""
    total_lines: int
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class SearchMatch:
    """內容搜尋的一筆命中。"""

    path: str
    """相對於工作區。"""
    line: int
    """1-based 行號。"""
    text: str
    """那一行的內容（可能已截短）。"""


class FileSystem(ABC):
    """檔案存取。provider 負責把「本機 / 容器 / 遠端」的差異**全部關在自己裡面**。"""

    @abstractmethod
    async def read(
        self, path: str, *, offset: int = 1, limit: int | None = None
    ) -> FileWindow:
        """讀一個檔案的一段。

        :param path: 工作區內的路徑。
        :param offset: 起始行，1-based。
        :param limit: 最多讀幾行；``None`` 表示讀到底。
        :returns: 讀到的視窗。
        :raises FsError: 檔案不存在、是目錄，或路徑逃出工作區。
        """

    @abstractmethod
    async def read_text(self, path: str) -> str:
        """讀一個檔案的**完整原文**，一個位元組都不改。

        跟 :meth:`read` 不同：那個回傳的是行視窗，``splitlines()`` 已經丟失了結尾
        換行之類的確切資訊。要改檔案就必須用這個——不然 ``edit`` 會悄悄改掉檔案的
        結尾換行，是一種很難察覺的破壞。

        :param path: 工作區內的路徑。
        :returns: 完整內容。
        :raises FsError: 檔案不存在、是目錄，或路徑逃出工作區。
        """

    @abstractmethod
    async def write(self, path: str, content: str) -> str | None:
        """整份寫入一個檔案，需要時建立父目錄。

        :param path: 工作區內的路徑。
        :param content: 新的完整內容。
        :returns: **寫入前**的內容；新建檔案時為 ``None``。呈現層需要它才能畫出正確
            的 diff——而且必須在寫入當下就取得，事後再讀就不是當時的樣子了。
        :raises FsError: 路徑逃出工作區，或目標是目錄。
        """

    @abstractmethod
    async def exists(self, path: str) -> bool:
        """檔案或目錄存不存在。

        :param path: 工作區內的路徑。
        :returns: 存在為 ``True``。
        """

    @abstractmethod
    async def glob(self, pattern: str, *, limit: int = 200) -> tuple[list[str], bool]:
        """依 glob 樣式列出工作區內的檔案。

        :param pattern: glob 樣式，相對於工作區。
        :param limit: 最多回傳幾筆。
        :returns: ``(相對路徑, 是否被截斷)``。
        """

    @abstractmethod
    async def search(
        self,
        pattern: str,
        *,
        path: str = ".",
        glob: str | None = None,
        case_insensitive: bool = False,
        limit: int = 200,
    ) -> tuple[list[SearchMatch], bool]:
        """在檔案內容裡找正規表達式。

        **為什麼這屬於接縫，不是工具自己走檔案。** 換到容器或遠端時，搜尋的做法完全
        不同（容器裡可以直接跑 ripgrep，快好幾個數量級）。工具自己 walk 的話，那份
        差異就洩漏到 Consumer 層，接縫就白做了。

        :param pattern: Python 正規表達式。
        :param path: 從工作區內的哪個目錄開始找。
        :param glob: 只找符合這個樣式的檔名，例如 ``*.py``。
        :param case_insensitive: 忽略大小寫。
        :param limit: 最多回傳幾筆命中。
        :returns: ``(命中, 是否被截斷)``。
        :raises FsError: 樣式不合法，或路徑逃出工作區。
        """


__all__ = ["FileSystem", "FileWindow", "FsError", "SearchMatch"]
