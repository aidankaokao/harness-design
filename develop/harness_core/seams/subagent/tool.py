"""[Consumer] 模型看得到的 ``subagent`` 工具。"""

from __future__ import annotations

from typing import Any

from ...core.context import Context, plugin
from ...core.tools import define_tool, text_content
from ...core.tools.schema import object_schema
from ...core.tools.types import ToolError
from .registry import SubagentRegistry
from .types import SubagentError


def _subagent_tool(subagents: SubagentRegistry):
    async def run(args: Any, ctx: Any) -> Any:
        try:
            result = await subagents.run(
                str(args["type"]), str(args.get("task") or ""), parent=ctx.agent
            )
        except SubagentError as exc:
            raise ToolError("SUBAGENT_ERROR", str(exc)) from None
        if not result.ok:
            # 失敗要說成失敗。回一段「（沒有結論）」當作成功，呼叫端會拿它去做事。
            raise ToolError(
                "SUBAGENT_FAILED",
                f"子 agent 沒有完成（{result.reason}）。session：{result.session_id}",
            )
        return {
            "type": str(args["type"]),
            "result": result.text,
            "session_id": result.session_id,
            "tool_calls": result.tool_calls,
        }

    return define_tool(
        name="subagent",
        description=(
            "把一件**過程很吵、結論很短**的任務交給一個乾淨的子 agent 去做，只把結論拿回來。"
            "適合「翻一批檔案找出某件事」這種——過程會塞滿你的脈絡，答案卻只有幾行。\n"
            "⚠️ **子 agent 看不到我們的對話**，所以任務描述要自足：把它需要知道的背景寫進去。\n"
            "可用的種類：\n"
            + "\n".join(f"- {name}：{what}" for name, what in subagents.describe().items())
        ),
        parameters=object_schema(
            {
                "type": {
                    "type": "string",
                    "description": "要派哪一種",
                    "enum": list(subagents.names()),
                },
                "task": {
                    "type": "string",
                    "description": "自足的任務描述——它看不到我們的對話",
                },
            },
            required=["type", "task"],
        ),
        output_schema=object_schema(
            {
                "type": {"type": "string"},
                "result": {"type": "string"},
                "session_id": {"type": "string"},
                "tool_calls": {"type": "integer"},
            },
            required=["type", "result", "session_id", "tool_calls"],
        ),
        execute=run,
        render=lambda _a, v: text_content(v["result"]),
        # 刻意**不**宣告可並行：子 agent 會用工具改變世界，兩個一起跑順序不可控。
    )


@plugin("tools", "subagents")
def subagent_tool_plugin(ctx: Context, config: Any = None) -> None:
    """註冊 ``subagent`` 工具。

    ⚠️ 一種都沒註冊就不掛工具——enum 是空陣列的參數只會讓模型每次呼叫都失敗。

    :param ctx: 這個插件的 context。
    :param config: 沒有用到。
    """
    if not ctx.subagents.names():
        return
    ctx.tools.register(_subagent_tool(ctx.subagents))


__all__ = ["subagent_tool_plugin"]
