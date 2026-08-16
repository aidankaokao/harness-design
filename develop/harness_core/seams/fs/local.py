"""[Service Provider] 本機檔案系統。

所有 IO 走 ``asyncio.to_thread``——同步的檔案操作在 event loop 上會卡住整個 agent。
"""

from __future__ import annotations

import asyncio
import os
import re
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from ...core.context import Context, plugin
from ..world import ExecutionWorld, WorldError
from .types import FileSystem, FileWindow, FsError, SearchMatch

MAX_BYTES = 2_000_000
"""單檔讀取上限。超過就拒絕——把 20MB 的檔案塞進 context 沒有意義。"""

MAX_LINE_CHARS = 400
"""搜尋結果單行的上限。

壓縮過的 JS 是一行三百萬字元。不截的話，一筆命中就能把整個 context 吃光。
"""

SKIP_DIRECTORIES = frozenset(
    {
        ".git", ".hg", ".svn",
        "node_modules", "__pycache__", ".venv", "venv", ".tox",
        ".mypy_cache", ".pytest_cache", ".ruff_cache",
        "dist", "build", ".next", ".cache",
    }
)
"""搜尋時不進去的目錄。

不是為了快而已：這些目錄裡的東西**不是使用者寫的**，搜到了只會把真正的命中淹掉。
"""


class LocalFileSystem(FileSystem):
    """讀寫執行世界所指工作區裡的檔案。"""

    def __init__(self, world: ExecutionWorld) -> None:
        """
        :param world: fs 與 shell 共享的世界。**不自己吃 workspace 設定**——不然兩邊
            遲早會不一致。
        """
        self._world = world

    async def read(
        self, path: str, *, offset: int = 1, limit: int | None = None
    ) -> FileWindow:
        target = self._resolve(path)
        return await asyncio.to_thread(self._read_sync, target, offset, limit)

    def _read_sync(self, target: Path, offset: int, limit: int | None) -> FileWindow:
        if not target.exists():
            raise FsError("NOT_FOUND", f"檔案不存在：{self._world.relative(target)}")
        if target.is_dir():
            raise FsError("IS_DIRECTORY", f"這是目錄：{self._world.relative(target)}")
        if target.stat().st_size > MAX_BYTES:
            raise FsError(
                "TOO_LARGE",
                f"{self._world.relative(target)} 超過 {MAX_BYTES} bytes，請用 offset/limit 分段讀",
            )

        text = target.read_text(encoding="utf-8", errors="replace")
        all_lines = text.splitlines()
        start = max(offset, 1) - 1
        window = all_lines[start:] if limit is None else all_lines[start : start + limit]
        return FileWindow(
            path=target,
            lines=tuple(window),
            offset=max(offset, 1),
            total_lines=len(all_lines),
            truncated=start + len(window) < len(all_lines),
        )

    async def read_text(self, path: str) -> str:
        target = self._resolve(path)
        return await asyncio.to_thread(self._read_text_sync, target)

    def _read_text_sync(self, target: Path) -> str:
        if not target.exists():
            raise FsError("NOT_FOUND", f"檔案不存在：{self._world.relative(target)}")
        if target.is_dir():
            raise FsError("IS_DIRECTORY", f"這是目錄：{self._world.relative(target)}")
        if target.stat().st_size > MAX_BYTES:
            raise FsError(
                "TOO_LARGE", f"{self._world.relative(target)} 超過 {MAX_BYTES} bytes"
            )
        return target.read_text(encoding="utf-8", errors="replace")

    async def write(self, path: str, content: str) -> str | None:
        target = self._resolve(path)
        return await asyncio.to_thread(self._write_sync, target, content)

    def _write_sync(self, target: Path, content: str) -> str | None:
        if target.is_dir():
            raise FsError("IS_DIRECTORY", f"這是目錄：{self._world.relative(target)}")
        before = (
            target.read_text(encoding="utf-8", errors="replace")
            if target.exists()
            else None
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return before

    async def exists(self, path: str) -> bool:
        try:
            target = self._resolve(path)
        except FsError:
            return False
        return await asyncio.to_thread(target.exists)

    async def glob(self, pattern: str, *, limit: int = 200) -> tuple[list[str], bool]:
        return await asyncio.to_thread(self._glob_sync, pattern, limit)

    def _glob_sync(self, pattern: str, limit: int) -> tuple[list[str], bool]:
        root = Path(self._world.workspace_root)
        found: list[str] = []
        for match in sorted(root.glob(pattern)):
            if match.is_dir():
                continue
            found.append(self._world.relative(match))
            if len(found) > limit:
                return found[:limit], True
        return found, False

    async def search(
        self,
        pattern: str,
        *,
        path: str = ".",
        glob: str | None = None,
        case_insensitive: bool = False,
        limit: int = 200,
    ) -> tuple[list[SearchMatch], bool]:
        root = self._resolve(path)
        try:
            regex = re.compile(pattern, re.IGNORECASE if case_insensitive else 0)
        except re.error as exc:
            raise FsError("INVALID_PATTERN", f"正規表達式不合法：{exc}") from None
        return await asyncio.to_thread(self._search_sync, regex, root, glob, limit)

    def _search_sync(
        self, regex: re.Pattern, root: Path, glob: str | None, limit: int
    ) -> tuple[list[SearchMatch], bool]:
        if not root.exists():
            raise FsError("NOT_FOUND", f"路徑不存在：{self._world.relative(root)}")
        found: list[SearchMatch] = []
        for target in self._walk(root, glob):
            try:
                text = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                # 二進位檔與讀不到的檔直接跳過。搜到一堆亂碼比搜不到還糟。
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if not regex.search(line):
                    continue
                found.append(
                    SearchMatch(
                        path=self._world.relative(target),
                        line=number,
                        text=line[:MAX_LINE_CHARS],
                    )
                )
                if len(found) >= limit:
                    return found, True
        return found, False

    def _walk(self, root: Path, glob: str | None):
        """走訪要搜的檔案，跳過該跳的目錄與過大的檔案。"""
        if root.is_file():
            yield root
            return
        for parent, directories, names in os.walk(root):
            # **就地改 directories 才會真的不進去**（os.walk 的契約）。
            # 少了這行，一個有 node_modules 的專案會搜到天荒地老。
            directories[:] = [d for d in directories if d not in SKIP_DIRECTORIES]
            for name in sorted(names):
                target = Path(parent) / name
                if glob and not _matches(glob, name, self._world.relative(target)):
                    continue
                try:
                    if target.stat().st_size > MAX_BYTES:
                        continue
                except OSError:
                    continue
                yield target

    def _resolve(self, path: str) -> Path:
        try:
            return self._world.resolve(path)
        except WorldError as exc:
            raise FsError("OUTSIDE_WORKSPACE", str(exc)) from None


def _matches(glob: str, name: str, relative: str) -> bool:
    """檔名樣式比對，**三種寫法都吃**。

    模型很自然會傳 ``**/*.py``（那是別家搜尋工具的慣例），只拿檔名比對的話永遠不中，
    而它的反應是**再試一次**——真實跑出來就是連續三次空結果。

    工具的參數格式是模型猜的，不是它讀來的；**猜得合理的寫法就該接受**。
    """
    if fnmatch(name, glob) or fnmatch(relative, glob):
        return True
    bare = glob.removeprefix("**/")
    return bare != glob and fnmatch(name, bare)


@plugin("world")
def fs_local_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`LocalFileSystem` 發布到 ``ctx.fs``。

    :param ctx: 這個插件的 context。
    :param config: 目前沒有可調參數（工作區來自 ``ctx.world``）。
    """
    ctx.provide("fs", LocalFileSystem(ctx.world))


__all__ = ["MAX_BYTES", "LocalFileSystem", "fs_local_plugin"]
