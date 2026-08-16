"""[Consumer] 模型看得到的 ``data_describe`` 與 ``data_query`` 工具。

**兩個工具而不是一個。** 沒有 describe，模型只能拿它學過的通用 schema 去猜欄位名，
然後每次查詢都因為欄位不對而失敗一輪——那一輪的成本比多一個工具高得多。
"""

from __future__ import annotations

from typing import Any

from ...core.context import Context, plugin
from ...core.tools import define_tool, text_content
from ...core.tools.schema import object_schema
from .registry import DataSourceRegistry
from .base import MAX_ROWS

MAX_CELL_CHARS = 200
"""單格文字上限。一個欄位塞了整份 JSON 的話，表格會把 context 撐爆。"""


def _source_schema(sources: DataSourceRegistry, dialect: str = "sql") -> Any:
    return {
        "type": "string",
        "description": "要查哪一個資料來源",
        # ⚠️ 只列**這個工具吃得下**的來源。把一個要用 Flux 查的來源列進 `data_query`
        # 的 enum，模型會很合理地對它寫 SQL，然後拿到一個看不懂的錯誤。
        "enum": list(sources.names(dialect)),
    }


def describe_tool(sources: DataSourceRegistry):
    async def run(args: Any, _ctx: Any) -> Any:
        tables = await sources.schema(str(args["source"]))
        return {
            "source": str(args["source"]),
            "tables": [
                {
                    "name": t.name,
                    "note": t.note,
                    "columns": [
                        {"name": c.name, "type": c.type, "note": c.note} for c in t.columns
                    ],
                }
                for t in tables
            ],
        }

    return define_tool(
        name="data_describe",
        description=(
            "列出一個資料來源有哪些表、哪些欄位。**查詢之前先看這個**，不要猜欄位名。\n"
            "可用的資料來源：\n"
            + "\n".join(f"- {name}：{what}" for name, what in sources.describe("sql").items())
        ),
        parameters=object_schema({"source": _source_schema(sources)}, required=["source"]),
        output_schema=object_schema({"source": {"type": "string"}, "tables": {"type": "array"}}),
        execute=run,
        render=lambda _args, value: text_content(_render_schema(value)),
        # 純讀取、沒有副作用，可以跟別的呼叫並行。
        is_concurrency_safe=lambda _args: True,
    )


def query_tool(sources: DataSourceRegistry):
    async def run(args: Any, _ctx: Any) -> Any:
        result = await sources.query(
            str(args["source"]),
            str(args["sql"]),
            int(args.get("limit") or MAX_ROWS),
        )
        return {
            "columns": list(result.columns),
            "rows": [list(row) for row in result.rows],
            "row_count": len(result.rows),
            "truncated": result.truncated,
        }

    return define_tool(
        name="data_query",
        description=(
            "對一個資料來源跑唯讀 SQL 查詢（SQLite 語法）。只接受 SELECT / WITH。\n"
            f"最多回 {MAX_ROWS} 列——要看全貌請用 GROUP BY 或聚合函數，不要撈明細。"
        ),
        parameters=object_schema(
            {
                "source": _source_schema(sources),
                "sql": {"type": "string", "description": "SELECT 或 WITH 開頭的查詢"},
                "limit": {"type": "integer", "description": f"最多回幾列（上限 {MAX_ROWS}）"},
            },
            required=["source", "sql"],
        ),
        output_schema=object_schema(
            {
                "columns": {"type": "array"},
                "rows": {"type": "array"},
                "row_count": {"type": "integer"},
                "truncated": {"type": "boolean"},
            },
            required=["columns", "rows", "row_count", "truncated"],
        ),
        execute=run,
        render=lambda _args, value: text_content(_render_rows(value)),
        is_concurrency_safe=lambda _args: True,
    )


# ── 呈現 ────────────────────────────────────────────────────────────────


def _render_schema(value: Any) -> str:
    lines: list[str] = []
    for table in value["tables"]:
        head = table["name"] + (f"  — {table['note']}" if table["note"] else "")
        lines.append(head)
        for column in table["columns"]:
            note = f"  — {column['note']}" if column["note"] else ""
            lines.append(f"  {column['name']}  {column['type']}{note}")
        lines.append("")
    return "\n".join(lines).strip() or "（沒有表）"


def _render_rows(value: Any) -> str:
    columns, rows = value["columns"], value["rows"]
    if not columns:
        return "（沒有欄位）"
    lines = [" | ".join(str(c) for c in columns)]
    lines.append("-" * len(lines[0]))
    lines.extend(" | ".join(_cell(c) for c in row) for row in rows)
    if not rows:
        lines.append("（沒有資料）")
    if value["truncated"]:
        # ⚠️ 一定要講。把截斷過的結果當成全部，模型會算出一個看起來很合理的錯誤平均值。
        lines.append(f"\n⚠️ 只回了前 {value['row_count']} 列，還有更多沒回。")
    return "\n".join(lines)


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= MAX_CELL_CHARS else text[: MAX_CELL_CHARS - 1] + "…"


FLUX_EXAMPLE = """from(bucket: "%s")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "溫度")
  |> aggregateWindow(every: 1h, fn: mean)"""


def influx_tool(sources: DataSourceRegistry):
    """[Consumer] `influx_query`——Flux 專用。

    **給樣板，不要只給規則。** Flux 幾乎每個查詢都要 `range()`，忘了寫就直接報錯；
    描述裡放一段可以照抄的東西，比寫「記得加時間範圍」有用得多。
    """

    async def run(args: Any, _ctx: Any) -> Any:
        result = await sources.query(
            str(args["source"]), str(args["flux"]), int(args.get("limit") or MAX_ROWS)
        )
        return {
            "columns": list(result.columns),
            "rows": [list(row) for row in result.rows],
            "row_count": len(result.rows),
            "truncated": result.truncated,
        }

    listed = sources.describe("flux")
    return define_tool(
        name="influx_query",
        description=(
            "對 InfluxDB 跑一段 **Flux** 查詢（不是 SQL）。時間序列資料用這個。\n"
            f"最多回 {MAX_ROWS} 列——要看趨勢請用 `aggregateWindow`，不要撈原始點。\n"
            "⚠️ 一定要有 `range()`，不然會直接報錯。樣板：\n"
            + FLUX_EXAMPLE % "你的bucket"
            + "\n可用的資料來源：\n"
            + "\n".join(f"- {name}：{what}" for name, what in listed.items())
        ),
        parameters=object_schema(
            {
                "source": _source_schema(sources, "flux"),
                "flux": {"type": "string", "description": "Flux 查詢"},
                "limit": {"type": "integer", "description": f"最多回幾列（上限 {MAX_ROWS}）"},
            },
            required=["source", "flux"],
        ),
        output_schema=object_schema(
            {
                "columns": {"type": "array"},
                "rows": {"type": "array"},
                "row_count": {"type": "integer"},
                "truncated": {"type": "boolean"},
            },
            required=["columns", "rows", "row_count", "truncated"],
        ),
        execute=run,
        render=lambda _args, value: text_content(_render_rows(value)),
        is_concurrency_safe=lambda _args: True,
    )


MONGO_EXAMPLE = (
    '{"collection": "orders", "filter": {"status": "done"}, '
    '"sort": {"date": -1}, "limit": 20}'
)


def mongo_tool(sources: DataSourceRegistry):
    """[Consumer] `mongo_find`——只做 find。

    ⚠️ **沒有 update / delete / aggregate 的入口**——不是擋掉，是根本沒實作。
    `aggregate` 的 `$out` 會寫回資料庫，要支援得先做一層 pipeline 檢查；
    **先誠實地少一個功能，不要先開一個要靠檢查才安全的門。**
    """

    async def run(args: Any, _ctx: Any) -> Any:
        result = await sources.query(
            str(args["source"]), str(args["query"]), int(args.get("limit") or MAX_ROWS)
        )
        return {
            "columns": list(result.columns),
            "rows": [list(row) for row in result.rows],
            "row_count": len(result.rows),
            "truncated": result.truncated,
        }

    listed = sources.describe("mongo")
    return define_tool(
        name="mongo_find",
        description=(
            "查 MongoDB。查詢是一段 **JSON**（不是 SQL），只支援 find：\n"
            + MONGO_EXAMPLE
            + f"\n最多回 {MAX_ROWS} 筆。**先用 `data_describe` 看有哪些 collection 與欄位**"
            "——那份欄位是抽樣推斷的，不保證完整。\n"
            "可用的資料來源：\n"
            + "\n".join(f"- {name}：{what}" for name, what in listed.items())
        ),
        parameters=object_schema(
            {
                "source": _source_schema(sources, "mongo"),
                "query": {"type": "string", "description": "JSON 查詢（見說明）"},
                "limit": {"type": "integer", "description": f"最多回幾筆（上限 {MAX_ROWS}）"},
            },
            required=["source", "query"],
        ),
        output_schema=object_schema(
            {
                "columns": {"type": "array"},
                "rows": {"type": "array"},
                "row_count": {"type": "integer"},
                "truncated": {"type": "boolean"},
            },
            required=["columns", "rows", "row_count", "truncated"],
        ),
        execute=run,
        render=lambda _args, value: text_content(_render_rows(value)),
        is_concurrency_safe=lambda _args: True,
    )


@plugin("tools", "datasource")
def datasource_tools_plugin(ctx: Context, config: Any = None) -> None:
    """註冊 ``data_describe`` 與 ``data_query``。

    ⚠️ 跟 ``notify`` 一樣，**來源清單在註冊當下就固定進 schema 了**。所以執行期
    才加的來源要靠 `plugins/datasources.py` 把工具整組重掛——這個插件只管「啟動時
    設定檔裡就有的那些」。

    :param ctx: 這個插件的 context。
    :param config: 沒有用到。
    """
    for tool in tools_for(ctx.datasource):
        ctx.tools.register(tool)


def tools_for(sources: DataSourceRegistry) -> list:
    """依現有的來源決定要註冊哪些工具。

    **有哪一種來源才給哪一個工具**：沒有 Mongo 就不該有 `mongo_find`——一個註定失敗的
    工具比沒有工具糟（模型會用它、失敗、再試一次）。

    :param sources: 資料來源註冊表。
    :returns: 要註冊的工具定義。
    """
    if not sources.names():
        return []
    # describe 列**全部**：不管哪一種來源，「有哪些表／欄位」都是同一個問題。
    tools = [describe_tool(sources)]
    if sources.names("sql"):
        tools.append(query_tool(sources))
    if sources.names("flux"):
        tools.append(influx_tool(sources))
    if sources.names("mongo"):
        tools.append(mongo_tool(sources))
    return tools


__all__ = [
    "MAX_CELL_CHARS",
    "datasource_tools_plugin",
    "describe_tool",
    "influx_tool",
    "mongo_tool",
    "query_tool",
    "tools_for",
]
