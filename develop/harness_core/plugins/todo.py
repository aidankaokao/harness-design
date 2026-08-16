"""待辦清單：讓模型在多步任務裡不失焦。

`todo/write` 這個事件型別**從一開始就註冊了**，工具卻一直沒做。補上它的理由不只是
「dsh 有」——現成的 skill 大量假設有一個 TodoWrite 之類的東西可用，而且沒有它的話，
一個十二步的任務跑到第七步時，模型已經忘記第三步答應過什麼。

## ⚠️ 清單住在 session log，不是插件的變數裡

不變式 #7：共享的服務不准持有 per-session 狀態。一個插件實例服務所有 session，
把清單存在插件上，第二個對話就會看到第一個對話的待辦。

存進 log 還順便換到三件事：持久化、fork 繼承、匯出——全部免費，跟
``approval/always`` 與 ``session/title`` 同一個手法。

## 為什麼是「整份取代」而不是「加一筆 / 改一筆」

增量 API 需要 id，而模型很會把 id 弄錯。整份送出去的話，狀態永遠是自洽的，代價只是
多送幾十個 token。

**清單也不進 system prompt。** 它以工具結果的身分留在對話裡，模型自然看得到；再塞進
system prompt 只會讓每一步都產生一份新的 ``request/header``。
"""

from __future__ import annotations

from typing import Any

from ..core.context import Context, plugin
from ..core.session.types import TODO_WRITE
from ..core.tools import define_tool, text_content
from ..core.tools.schema import object_schema
from ..core.tools.types import ToolError

TODO_EVENT = TODO_WRITE.name
"""事件型別名稱。``register_event_type`` 回的是**宣告物件**，不是名字——直接把它傳給
``session.append()`` 會被大聲拒絕（不變式 #5 生效的地方）。"""

STATUSES = ("pending", "in_progress", "completed")
MAX_ITEMS = 40
"""一次最多幾項。

比這多的清單模型自己也追不動，而且它會把每一步的工具結果撐大——那份清單會留在 log 裡，
之後每一次請求都重送一遍。
"""

MARKS = {"pending": "☐", "in_progress": "▸", "completed": "☑"}


def _todo_tool():
    async def run(args: Any, ctx: Any) -> Any:
        items = _validate(args.get("todos"))
        session = getattr(ctx.agent, "session", None)
        if session is None:
            # 沒有 session 就沒有地方放。**大聲失敗**——安靜地成功但什麼都沒記，
            # 症狀會是「模型以為它記下來了」。
            raise ToolError("NO_SESSION", "這次呼叫沒有所屬 session，無法記錄待辦")
        session.append(TODO_EVENT, {"todos": items})
        done = sum(1 for one in items if one["status"] == "completed")
        return {"todos": items, "total": len(items), "completed": done}

    def render(_args: Any, value: Any):
        if not value["todos"]:
            return text_content("（清單已清空）")
        lines = [f"{MARKS[one['status']]} {one['content']}" for one in value["todos"]]
        lines.append(f"\n{value['completed']}/{value['total']} 完成")
        return text_content("\n".join(lines))

    return define_tool(
        name="todo_write",
        description=(
            "記錄或更新這次任務的待辦清單。**每次都送完整的清單**，不是只送有變的那幾項。\n"
            "三步以上的任務就該用它：開工前先列出來，做完一項就把它標成 completed。\n"
            "狀態：pending（還沒開始）、in_progress（正在做，同時只能有一項）、completed（做完了）。"
        ),
        parameters=object_schema(
            {
                "todos": {
                    "type": "array",
                    "description": "完整的待辦清單",
                    "items": object_schema(
                        {
                            "content": {"type": "string", "description": "要做的事"},
                            "status": {"type": "string", "enum": list(STATUSES)},
                        },
                        required=["content", "status"],
                    ),
                }
            },
            required=["todos"],
        ),
        output_schema=object_schema(
            {
                "todos": {"type": "array"},
                "total": {"type": "integer"},
                "completed": {"type": "integer"},
            },
            required=["todos", "total", "completed"],
        ),
        execute=run,
        render=render,
        # 刻意**不**宣告可並行：兩次寫入是整份取代，並行的話後寫的贏，而「誰後寫」不可控。
    )


def _validate(raw: Any) -> list[dict[str, str]]:
    """檢查並正規化模型送來的清單。

    :raises ToolError: 格式不對、狀態不認得、或同時有兩項在進行中。
    """
    if not isinstance(raw, list):
        raise ToolError("INVALID_ARGS", "todos 要是一個陣列")
    if len(raw) > MAX_ITEMS:
        raise ToolError("INVALID_ARGS", f"最多 {MAX_ITEMS} 項，收到 {len(raw)} 項")

    items: list[dict[str, str]] = []
    for index, one in enumerate(raw, start=1):
        if not isinstance(one, dict):
            raise ToolError("INVALID_ARGS", f"第 {index} 項不是物件")
        content = str(one.get("content") or "").strip()
        status = str(one.get("status") or "")
        if not content:
            raise ToolError("INVALID_ARGS", f"第 {index} 項沒有 content")
        if status not in STATUSES:
            raise ToolError(
                "INVALID_ARGS", f"第 {index} 項的 status '{status}' 不認得（{', '.join(STATUSES)}）"
            )
        items.append({"content": content, "status": status})

    running = [one for one in items if one["status"] == "in_progress"]
    if len(running) > 1:
        # 「同時做三件事」在清單上看起來很有效率，實際上是失焦的樣子。擋掉它，
        # 模型就必須決定現在到底在做哪一件。
        raise ToolError(
            "INVALID_ARGS",
            f"同時只能有一項 in_progress，收到 {len(running)} 項：{running[0]['content']} …",
        )
    return items


def current_todos(session: Any) -> list[dict[str, str]]:
    """從 log 推導出目前的清單。

    取**最後一筆** ``todo/write``——整份取代的語意讓這件事只需要一次反向掃描。

    :param session: 要看的 session。
    :returns: 目前的清單；沒寫過則是空的。
    """
    for event in reversed(session.events):
        if event.type == TODO_EVENT and isinstance(event.data, dict):
            todos = event.data.get("todos")
            return list(todos) if isinstance(todos, list) else []
    return []


@plugin("tools")
def todo_plugin(ctx: Context, config: Any = None) -> None:
    """註冊 ``todo_write`` 工具。

    :param ctx: 這個插件的 context。
    :param config: 目前沒有可調參數。
    """
    ctx.tools.register(_todo_tool())


__all__ = ["MARKS", "MAX_ITEMS", "STATUSES", "TODO_EVENT", "current_todos", "todo_plugin"]
