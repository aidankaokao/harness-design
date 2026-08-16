"""[Consumer] 模型看得到的 ``bash`` 工具。"""

from __future__ import annotations

from typing import Any

from ...core.context import Context, plugin
from ...core.tools import define_tool, text_content
from ...core.tools.presentation import TerminalCall, TerminalResult
from ...core.tools.schema import object_schema
from .types import ShellExecutor

DEFAULT_TIMEOUT = 120.0


def _bash_tool(shell: ShellExecutor, *, default_timeout: float):
    async def run(args: Any, _ctx: Any) -> Any:
        result = await shell.run(
            args["command"],
            timeout_seconds=float(args.get("timeout_seconds") or default_timeout),
        )
        return {
            "stdout": result.stdout,
            "stderr": result.stderr,
            "exit_code": result.exit_code,
            "signal": result.signal,
            "truncated": result.truncated,
            "timed_out": result.timed_out,
        }

    def render(_args: Any, value: Any):
        parts = []
        if value["stdout"]:
            parts.append(value["stdout"])
        if value["stderr"]:
            parts.append(f"[stderr]\n{value['stderr']}")
        if value["timed_out"]:
            parts.append("[逾時]")
        elif value["exit_code"] not in (0, None):
            parts.append(f"[exit {value['exit_code']}]")
        elif value["signal"]:
            parts.append(f"[被 {value['signal']} 終止]")
        return text_content("\n".join(parts) or "（沒有輸出）")

    def presentation_meta(_args: Any, value: Any) -> Any:
        # 呈現要用的東西必須進 meta——value 不進 tool/result 事件，重播時拿不到。
        output = value["stdout"]
        if value["stderr"]:
            output = f"{output}\n[stderr]\n{value['stderr']}" if output else value["stderr"]
        return {
            "output": output,
            "exit_code": value["exit_code"],
            "signal": value["signal"],
        }

    def present_result(args: Any, projection: Any):
        meta = projection.meta
        if projection.is_error or not isinstance(meta, dict):
            return None
        return TerminalResult(
            title=args["command"],
            output=meta["output"],
            exit_code=meta["exit_code"],
            signal=meta["signal"],
        )

    return define_tool(
        name="bash",
        description=(
            "在工作區裡執行一個 shell 指令並回傳它的輸出。"
            "工作目錄固定是工作區根目錄；輸出過長會被截斷。"
        ),
        parameters=object_schema(
            {
                "command": {"type": "string", "description": "要執行的指令"},
                "description": {
                    "type": "string",
                    "description": "用一句話說明這個指令在做什麼（顯示給使用者看）",
                },
                "timeout_seconds": {"type": "number", "description": "等多久後放棄"},
            },
            required=["command"],
        ),
        output_schema=object_schema(
            {
                "stdout": {"type": "string"},
                "stderr": {"type": "string"},
                "exit_code": {"oneOf": [{"type": "integer"}, {"type": "null"}]},
                "signal": {"oneOf": [{"type": "string"}, {"type": "null"}]},
                "truncated": {"type": "boolean"},
                "timed_out": {"type": "boolean"},
            },
            required=["stdout", "stderr", "exit_code", "truncated", "timed_out"],
        ),
        execute=run,
        render=render,
        presentation_meta=presentation_meta,
        # 刻意**不**宣告可並行：指令會改變共享狀態，誤判成並行的代價遠大於慢一點。
        present_call=lambda a: TerminalCall(
            title=a.get("command", ""), description=a.get("description")
        ),
        present_result=present_result,
    )


@plugin("tools", "shell")
def shell_tools_plugin(ctx: Context, config: Any = None) -> None:
    """註冊 ``bash`` 工具。

    :param ctx: 這個插件的 context。
    :param config: ``{'default_timeout_seconds': float}``。
    """
    settings = config or {}
    ctx.tools.register(
        _bash_tool(
            ctx.shell,
            default_timeout=settings.get("default_timeout_seconds", DEFAULT_TIMEOUT),
        )
    )


__all__ = ["DEFAULT_TIMEOUT", "shell_tools_plugin"]
