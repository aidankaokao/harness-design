"""[Consumer] 模型看得到的檔案工具：``read`` / ``write`` / ``edit`` / ``list`` / ``grep``。

**Consumer 不 import Provider**——全部經由 ``ctx.fs``。這是「換 provider 不用改工具」
的結構保證。

呈現意圖全部是**純函數**：需要的東西（改之前、改之後）在執行當下就存進 ``meta``。
現場去讀檔的話，三個月後重播畫出來的 diff 會是「當時的舊版 vs 今天的版本」——一個
從沒發生過的變更，而使用者不會知道畫面是錯的。
"""

from __future__ import annotations

from typing import Any

from ...core.context import Context, plugin
from ...core.tools import define_tool, text_content
from ...core.tools.presentation import (
    DiffCall,
    DiffResult,
    FileDiff,
    FileLocation,
    GenericCall,
    ReadFileLine,
    ReadResult,
    SearchResult,
)
from ...core.tools.schema import object_schema
from ...core.tools.types import ToolError
from .types import FsError, FileSystem

DEFAULT_GREP_LIMIT = 100
"""grep 預設回幾筆。

比 provider 的硬上限（200）小：搜尋的價值在**縮小範圍**，一次回兩百筆等於沒縮小，
而且那兩百行會一直留在 session log 裡，之後每一次請求都重送一遍。
"""

_LANGS = {
    ".py": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript",
    ".json": "json", ".md": "markdown", ".yml": "yaml", ".yaml": "yaml",
    ".sh": "bash", ".sql": "sql", ".html": "html", ".css": "css", ".toml": "toml",
}


def _lang(path: str) -> str | None:
    for suffix, lang in _LANGS.items():
        if path.endswith(suffix):
            return lang
    return None


def _wrap(exc: FsError) -> ToolError:
    return ToolError(exc.code, exc.message)


# ── read ────────────────────────────────────────────────────────────────


def _read_tool(fs: FileSystem):
    async def run(args: Any, _ctx: Any) -> Any:
        try:
            window = await fs.read(
                args["path"], offset=args.get("offset", 1), limit=args.get("limit")
            )
        except FsError as exc:
            raise _wrap(exc) from None
        return {
            "path": args["path"],
            "offset": window.offset,
            "total_lines": window.total_lines,
            "truncated": window.truncated,
            "lines": list(window.lines),
        }

    def render(_args: Any, value: Any):
        numbered = "\n".join(
            f"{value['offset'] + i:>6}\t{line}" for i, line in enumerate(value["lines"])
        )
        note = f"\n（共 {value['total_lines']} 行，尚未讀完）" if value["truncated"] else ""
        return text_content(numbered + note)

    def presentation_meta(_args: Any, value: Any) -> Any:
        # 呈現要用的東西必須進 meta——value 不會寫進 tool/result 事件，重播時拿不到。
        # 代價是行內容在 log 裡出現兩次（一次是 render 的帶行號文字，一次在這裡）。
        return {
            "path": value["path"],
            "offset": value["offset"],
            "total_lines": value["total_lines"],
            "lines": value["lines"],
        }

    def present_result(_args: Any, projection: Any):
        meta = projection.meta
        if projection.is_error or not isinstance(meta, dict):
            return None
        return ReadResult(
            path=meta["path"],
            offset=meta["offset"],
            lines=tuple(
                ReadFileLine(number=meta["offset"] + i, text=line)
                for i, line in enumerate(meta["lines"])
            ),
            total_lines=meta["total_lines"],
            lang=_lang(meta["path"]),
        )

    return define_tool(
        name="read",
        description=(
            "讀取工作區內一個檔案的內容。回傳帶行號的文字。"
            "用 offset（1-based 起始行）與 limit 分段讀大檔。"
        ),
        parameters=object_schema(
            {
                "path": {"type": "string", "description": "相對於工作區的路徑"},
                "offset": {"type": "integer", "description": "起始行，1-based"},
                "limit": {"type": "integer", "description": "最多讀幾行"},
            },
            required=["path"],
        ),
        output_schema=object_schema(
            {
                "path": {"type": "string"},
                "offset": {"type": "integer"},
                "total_lines": {"type": "integer"},
                "truncated": {"type": "boolean"},
                "lines": {"type": "array", "items": {"type": "string"}},
            },
            required=["path", "offset", "total_lines", "truncated", "lines"],
        ),
        execute=run,
        render=render,
        presentation_meta=presentation_meta,
        # 只讀不寫，可以跟別的呼叫並行
        is_concurrency_safe=lambda _a: True,
        present_call=lambda a: GenericCall(
            title=f"read {a.get('path', '')}",
            kind="read",
            locations=(FileLocation(path=a.get("path", "")),),
        ),
        present_result=present_result,
    )


# ── write ───────────────────────────────────────────────────────────────


def _write_tool(fs: FileSystem):
    async def run(args: Any, _ctx: Any) -> Any:
        try:
            before = await fs.write(args["path"], args["content"])
        except FsError as exc:
            raise _wrap(exc) from None
        return {"path": args["path"], "created": before is None}

    def presentation_meta(args: Any, value: Any) -> Any:
        # 呈現需要、模型不用看的資料。**只有這裡的東西重播時還在。**
        return {"new_text": args["content"], "created": value["created"]}

    def present_result(args: Any, projection: Any):
        meta = projection.meta
        if projection.is_error or not isinstance(meta, dict):
            return None
        return DiffResult(
            title=args["path"],
            diffs=(
                FileDiff(
                    path=args["path"],
                    old_text=None if meta["created"] else "",
                    new_text=meta["new_text"],
                ),
            ),
        )

    return define_tool(
        name="write",
        description="把完整內容寫入工作區內的一個檔案，需要時建立父目錄。會覆蓋既有內容。",
        parameters=object_schema(
            {
                "path": {"type": "string", "description": "相對於工作區的路徑"},
                "content": {"type": "string", "description": "完整的新內容"},
            },
            required=["path", "content"],
        ),
        output_schema=object_schema(
            {"path": {"type": "string"}, "created": {"type": "boolean"}},
            required=["path", "created"],
        ),
        execute=run,
        render=lambda a, v: text_content(
            f"{'已建立' if v['created'] else '已寫入'} {v['path']}"
        ),
        presentation_meta=presentation_meta,
        present_call=lambda a: DiffCall(
            title=a.get("path", ""),
            locations=(FileLocation(path=a.get("path", "")),),
        ),
        present_result=present_result,
    )


# ── edit ────────────────────────────────────────────────────────────────


def _edit_tool(fs: FileSystem):
    async def run(args: Any, _ctx: Any) -> Any:
        path, old, new = args["path"], args["old_string"], args["new_string"]
        try:
            # 用 read_text 而不是 read()：行視窗會丟失結尾換行之類的確切資訊，
            # 改檔案時那等於悄悄破壞使用者的檔案。
            before = await fs.read_text(path)
        except FsError as exc:
            raise _wrap(exc) from None

        occurrences = before.count(old)
        if occurrences == 0:
            raise ToolError("NO_MATCH", f"{path} 裡找不到要取代的內容")
        if occurrences > 1:
            raise ToolError(
                "AMBIGUOUS",
                f"{path} 裡有 {occurrences} 處相符，請加上更多上下文讓它唯一",
            )

        after = before.replace(old, new)
        try:
            await fs.write(path, after)
        except FsError as exc:
            raise _wrap(exc) from None
        return {"path": path, "replaced": 1}

    def presentation_meta(args: Any, _value: Any) -> Any:
        return {"old_string": args["old_string"], "new_string": args["new_string"]}

    def present_result(args: Any, projection: Any):
        meta = projection.meta
        if projection.is_error or not isinstance(meta, dict):
            return None
        return DiffResult(
            title=args["path"],
            diffs=(
                FileDiff(
                    path=args["path"],
                    old_text=meta["old_string"],
                    new_text=meta["new_string"],
                ),
            ),
        )

    return define_tool(
        name="edit",
        description=(
            "取代檔案裡的一段文字。old_string 必須在檔案中**剛好出現一次**——"
            "加上足夠的上下文讓它唯一。"
        ),
        parameters=object_schema(
            {
                "path": {"type": "string"},
                "old_string": {"type": "string", "description": "要被取代的完整文字"},
                "new_string": {"type": "string", "description": "取代成什麼"},
            },
            required=["path", "old_string", "new_string"],
        ),
        output_schema=object_schema(
            {"path": {"type": "string"}, "replaced": {"type": "integer"}},
            required=["path", "replaced"],
        ),
        execute=run,
        render=lambda a, v: text_content(f"已修改 {v['path']}"),
        presentation_meta=presentation_meta,
        present_call=lambda a: DiffCall(
            title=a.get("path", ""),
            locations=(FileLocation(path=a.get("path", "")),),
        ),
        present_result=present_result,
    )


# ── list ────────────────────────────────────────────────────────────────


def _list_tool(fs: FileSystem):
    async def run(args: Any, _ctx: Any) -> Any:
        paths, truncated = await fs.glob(args.get("pattern", "**/*"))
        return {"paths": paths, "truncated": truncated, "total": len(paths)}

    def presentation_meta(_args: Any, value: Any) -> Any:
        return {"truncated": value["truncated"], "total": value["total"]}

    def present_result(_args: Any, projection: Any):
        meta = projection.meta
        if projection.is_error or not isinstance(meta, dict):
            return None
        return SearchResult(
            shape="paths", truncated=meta["truncated"], total=meta["total"]
        )

    return define_tool(
        name="list",
        description="用 glob 樣式列出工作區內的檔案，例如 `**/*.py` 或 `src/*`。",
        parameters=object_schema(
            {"pattern": {"type": "string", "description": "glob 樣式，預設 **/*"}},
        ),
        output_schema=object_schema(
            {
                "paths": {"type": "array", "items": {"type": "string"}},
                "truncated": {"type": "boolean"},
                "total": {"type": "integer"},
            },
            required=["paths", "truncated", "total"],
        ),
        execute=run,
        render=lambda _a, v: text_content(
            "\n".join(v["paths"]) + ("\n（結果已截斷）" if v["truncated"] else "")
            or "（沒有相符的檔案）"
        ),
        presentation_meta=presentation_meta,
        is_concurrency_safe=lambda _a: True,
        present_call=lambda a: GenericCall(
            title=f"list {a.get('pattern', '**/*')}", kind="search"
        ),
        present_result=present_result,
    )


def _grep_tool(fs: FileSystem):
    """在檔案內容裡找東西。

    ⚠️ **回的是行號，不是整個檔案。** 搜尋工具的價值在「縮小到該讀哪幾行」——直接回
    整份內容的話，模型還是得自己找，而且 context 已經被吃掉了。
    """

    async def run(args: Any, _ctx: Any) -> Any:
        matches, truncated = await fs.search(
            str(args["pattern"]),
            path=str(args.get("path") or "."),
            glob=str(args["glob"]) if args.get("glob") else None,
            case_insensitive=bool(args.get("case_insensitive")),
            limit=int(args.get("limit") or DEFAULT_GREP_LIMIT),
        )
        return {
            "matches": [{"path": m.path, "line": m.line, "text": m.text} for m in matches],
            "truncated": truncated,
            "total": len(matches),
        }

    def render(_a: Any, value: Any):
        if not value["matches"]:
            return text_content("（沒有找到）")
        lines = [f"{m['path']}:{m['line']}: {m['text']}" for m in value["matches"]]
        if value["truncated"]:
            lines.append(f"（只回了前 {value['total']} 筆，還有更多）")
        return text_content("\n".join(lines))

    def present_result(_a: Any, projection: Any):
        meta = projection.meta
        if projection.is_error or not isinstance(meta, dict):
            return None
        return SearchResult(
            shape="matches", truncated=meta["truncated"], total=meta["total"]
        )

    return define_tool(
        name="grep",
        description=(
            "用正規表達式搜尋工作區裡的檔案內容，回傳「檔案:行號: 該行」。"
            "要找某個符號、某段字串出現在哪裡時用它，不要先用 list 再一個一個 read。"
            f"預設最多 {DEFAULT_GREP_LIMIT} 筆。"
        ),
        parameters=object_schema(
            {
                "pattern": {"type": "string", "description": "正規表達式"},
                "path": {"type": "string", "description": "從哪個目錄開始找，預設整個工作區"},
                "glob": {"type": "string", "description": "只找這種檔名，例如 *.py"},
                "case_insensitive": {"type": "boolean", "description": "忽略大小寫"},
                "limit": {"type": "integer", "description": "最多回幾筆"},
            },
            required=["pattern"],
        ),
        output_schema=object_schema(
            {
                "matches": {"type": "array"},
                "truncated": {"type": "boolean"},
                "total": {"type": "integer"},
            },
            required=["matches", "truncated", "total"],
        ),
        execute=run,
        render=render,
        # 呈現要用的東西必須進 meta——value 不進 tool/result 事件，重播時拿不到。
        presentation_meta=lambda _a, v: {"truncated": v["truncated"], "total": v["total"]},
        is_concurrency_safe=lambda _a: True,
        present_call=lambda a: GenericCall(
            title=f"grep {a.get('pattern', '')}", kind="search"
        ),
        present_result=present_result,
    )


@plugin("tools", "fs")
def fs_tools_plugin(ctx: Context, config: Any = None) -> None:
    """註冊模型看得到的檔案工具。

    :param ctx: 這個插件的 context。
    :param config: 目前沒有可調參數。
    """
    fs: FileSystem = ctx.fs
    for build in (_read_tool, _write_tool, _edit_tool, _list_tool, _grep_tool):
        ctx.tools.register(build(fs))


__all__ = ["fs_tools_plugin"]
