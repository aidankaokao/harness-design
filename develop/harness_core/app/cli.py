"""最小的開發用 CLI。

**它只是 ``session/event`` 事件流的一個消費者**——網頁、桌面之後都是同一個位置的
另一個訂閱者。這是「一個 core 餵多套 UI」在最小規模下的樣子。

用法::

    export OPENAI_API_KEY=sk-...
    export HARNESS_MODEL=gpt-4o
    .venv/bin/python -m harness_core.app.cli [工作區路徑]
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from harness_core.core.agent import CancelCause
from harness_core.core.context import Context
from harness_core.core.conversation import chunk_from_json
from harness_core.core.message import text_message
from harness_core.core.tools.types import ToolResultProjection
from harness_core.core.tools.presentation import (
    DiffResult,
    ReadResult,
    SearchResult,
    TerminalResult,
)

from .compose import compose, create_agent
from .config import AppConfig

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"


class Printer:
    """把事件流畫成終端機輸出。"""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self._streaming = False

    def attach(self) -> None:
        """訂閱 ``session/event``。"""
        self._ctx.on("session/event", self._on_event)

    def _on_event(self, session, event) -> None:
        if event.type == "assistant/chunk":
            self._on_chunk(chunk_from_json(event.data["chunk"]))
        elif event.type == "tool/call":
            self._end_stream()
            print(f"{DIM}  ▸ {event.data['name']} {event.data['arguments'][:120]}{RESET}")
        elif event.type == "tool/result":
            self._print_result(session, event)
        elif event.type == "turn/end":
            self._end_stream()
            reason = event.data["reason"]
            if reason != "completed":
                print(f"{DIM}  [turn 結束：{reason}]{RESET}")

    def _on_chunk(self, chunk) -> None:
        text = getattr(chunk, "text", None)
        if text and chunk.type == "text-delta":
            if not self._streaming:
                print(f"{BOLD}agent{RESET} ", end="")
                self._streaming = True
            print(text, end="", flush=True)

    def _print_result(self, session, event) -> None:
        # 呈現意圖是**中性**的：CLI 決定怎麼畫那幾種卡片，工具不知道也不在乎。
        data = event.data
        call = self._find_call(session, data["call_id"])
        view = None
        if call is not None:
            # 直接從**持久事件**建投影——這就是三個月後從 log 重播會走的路徑。
            projection = ToolResultProjection(
                content=(),
                is_error=data["is_error"],
                meta=data.get("meta"),
            )
            view = self._ctx.tools.present_result(call["name"], call["args"], projection)

        # 「工具成功執行」與「指令成功」是兩件事：bash 跑完了但回 exit 5，打勾會誤導。
        failed = data["is_error"] or (
            isinstance(view, TerminalResult) and view.exit_code not in (0, None)
        )
        summary = self._summarize(view, data)
        print(f"{DIM}  {'✗' if failed else '✓'} {summary}{RESET}")

    @staticmethod
    def _summarize(view, data) -> str:
        if isinstance(view, TerminalResult):
            code = view.exit_code
            return f"exit {code}" if code not in (0, None) else "完成"
        if isinstance(view, DiffResult):
            return f"改了 {len(view.diffs)} 個檔案"
        if isinstance(view, ReadResult):
            return f"讀了 {len(view.lines)} 行 / 共 {view.total_lines}"
        if isinstance(view, SearchResult):
            return f"{view.total} 筆" + ("（已截斷）" if view.truncated else "")
        blocks = data.get("content") or []
        first = blocks[0].get("text", "") if blocks else ""
        return first.splitlines()[0][:100] if first else "完成"

    @staticmethod
    def _find_call(session, call_id: str):
        import json

        for event in reversed(session.events):
            if event.type == "tool/call" and event.data["call_id"] == call_id:
                try:
                    args = json.loads(event.data["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                return {"name": event.data["name"], "args": args}
        return None

    def _end_stream(self) -> None:
        if self._streaming:
            print()
            self._streaming = False


async def main(argv: list[str] | None = None) -> int:
    """跑一個互動式 session。

    :param argv: 命令列參數；省略則用 ``sys.argv``。
    :returns: 行程的離開碼。
    """
    parser = argparse.ArgumentParser(prog="harness", description="最小的開發用 CLI")
    parser.add_argument("workspace", nargs="?", help="工作區路徑（預設當前目錄）")
    parser.add_argument("--model", help="覆寫模型")
    parser.add_argument("--provider", help="覆寫路由")
    parser.add_argument(
        "--yes", action="store_true", help="自動核可所有工具呼叫（危險）"
    )
    parser.add_argument("-p", "--prompt", help="跑一次就結束，不進互動模式")
    args = parser.parse_args(argv)

    # 覆寫全部一次傳進去：換 provider 會連帶換掉路由設定，事後 replace 只改名字
    # 會留下一個對不上的路由。
    config = AppConfig.from_env(
        args.workspace,
        provider=args.provider,
        model=args.model,
        auto_approve=True if args.yes else None,
    )

    ctx = await compose(config)
    printer = Printer(ctx)
    printer.attach()
    agent = await create_agent(ctx, config)

    print(f"{DIM}工作區 {config.workspace}{RESET}")
    print(f"{DIM}模型 {config.provider}/{config.model}｜Ctrl-D 離開{RESET}\n")

    try:
        if args.prompt:
            await _turn(agent, args.prompt, 1)
            return 0
        counter = 0
        while True:
            try:
                line = await asyncio.to_thread(input, f"{BOLD}你{RESET} ")
            except EOFError:
                print()
                return 0
            if not line.strip():
                continue
            counter += 1
            await _turn(agent, line, counter)
    except KeyboardInterrupt:
        agent.cancel(CancelCause(kind="user"))
        await agent.when_idle()
        return 130
    finally:
        await ctx.dispose()


async def _turn(agent, text: str, index: int) -> None:
    agent.followup(text_message(text, id=f"cli-{index}"))
    await agent.when_idle()
    print()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
