"""排程的命令列入口。

用法（在 `develop/` 裡）::

    .venv/bin/python -m harness_core.app.jobs --state-dir state list
    .venv/bin/python -m harness_core.app.jobs --state-dir state run daily-report
    .venv/bin/python -m harness_core.app.jobs --state-dir state serve

``run`` 是**現在就跑一次**。它跟 ``serve`` 一樣重要——排程最糟的失敗模式是「設好了，
然後每天安靜地什麼都沒發生」，而那件事你要等到隔天早上才會發現。先 ``run`` 一次確認
job 真的做得出你要的東西，再交給 ``serve``。

job 從 ``<state-dir>/jobs.json`` 讀。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from pathlib import Path

from ..seams.scheduler.types import Job, SchedulerError
from .compose import compose
from .config import AppConfig

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"

JOBS_FILE = "jobs.json"


def load_jobs(path: Path) -> tuple[Job, ...]:
    """從 JSON 讀 job 設定。

    **每一項都當場 validate**，不等到觸發才發現設定錯——那時候是清晨五點，而且症狀
    是「什麼都沒發生」。

    :param path: jobs.json 的路徑。
    :returns: 讀好並檢查過的 job；檔案不存在時是空的。
    :raises SchedulerError: JSON 壞了，或有 job 設定不合法。
    """
    if not path.exists():
        return ()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SchedulerError(f"{path} 不是合法 JSON：{exc}") from exc
    if not isinstance(raw, list):
        raise SchedulerError(f"{path} 最外層要是一個陣列")

    jobs = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise SchedulerError(f"{path} 第 {index + 1} 項不是物件")
        unknown = set(item) - _FIELDS
        if unknown:
            # 不認得的欄位大聲失敗：`allowed` 打成 `allow` 這種錯，靜默忽略的結果是
            # 一個什麼工具都不能用的 job，而它看起來完全正常。
            raise SchedulerError(f"{path} 第 {index + 1} 項有不認得的欄位：{sorted(unknown)}")
        job = Job(
            id=str(item.get("id", "")),
            prompt=str(item.get("prompt", "")),
            allow=tuple(item.get("allow", ())),
            every_seconds=item.get("every_seconds"),
            at=item.get("at"),
            route=item.get("route"),
            model=item.get("model"),
            notify_on_error=item.get("notify_on_error"),
            metadata=dict(item.get("metadata", {})),
        )
        job.validate()
        jobs.append(job)
    return tuple(jobs)


_FIELDS = {
    "id",
    "prompt",
    "allow",
    "every_seconds",
    "at",
    "route",
    "model",
    "notify_on_error",
    "metadata",
}


async def main(argv: list[str] | None = None) -> int:
    """跑一個排程子命令。

    :param argv: 命令列參數；省略則用 ``sys.argv``。
    :returns: 行程的離開碼。
    """
    args = _parse(argv)
    base = AppConfig.from_env(args.workspace)
    state_dir = Path(args.state_dir) if args.state_dir else base.state_dir

    try:
        jobs = load_jobs((state_dir or Path(".")) / JOBS_FILE)
    except SchedulerError as exc:
        print(f"{BOLD}✗{RESET} {exc}", file=sys.stderr)
        return 2
    if not jobs:
        print(f"{(state_dir or Path('.')) / JOBS_FILE} 裡沒有 job。", file=sys.stderr)
        return 2

    import dataclasses

    config = dataclasses.replace(base, state_dir=state_dir, jobs=jobs)
    ctx = await compose(config)
    try:
        if args.command == "list":
            for job in ctx.scheduler.jobs():
                when = f"每 {job.every_seconds} 秒" if job.every_seconds else f"每天 {job.at}"
                print(f"{job.id:<20} {when:<14} 可用工具 {', '.join(job.allow) or '（無）'}")
                print(f"{DIM}  {job.prompt.splitlines()[0][:80]}{RESET}")
            return 0

        if args.command == "run":
            run = await ctx.scheduler.trigger(args.id)
            mark = "✓" if run.ok else "✗"
            print(f"{mark} {run.job.id}：{run.reason}｜session {run.session_id}")
            return 0 if run.ok else 1

        return await _serve(ctx)
    except SchedulerError as exc:
        print(f"{BOLD}✗{RESET} {exc}", file=sys.stderr)
        return 2
    finally:
        await ctx.dispose()


async def _serve(ctx) -> int:
    """守著時間迴圈，直到收到中斷。"""
    for job in ctx.scheduler.jobs():
        when = f"每 {job.every_seconds} 秒" if job.every_seconds else f"每天 {job.at}"
        print(f"{DIM}排著 {job.id}（{when}）{RESET}")
    print(f"{DIM}Ctrl-C 離開{RESET}")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in (signal.SIGINT, signal.SIGTERM):
        # 用 signal handler 而不是等 KeyboardInterrupt：後者會在任意一行中斷，
        # 可能剛好落在某個 job 跑到一半的時候。
        loop.add_signal_handler(name, stop.set)
    try:
        await stop.wait()
    finally:
        for name in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(name)
    print("\n收工。")
    return 0


def _parse(argv: list[str] | None):
    parser = argparse.ArgumentParser(prog="harness-jobs", description="排程")
    parser.add_argument("--workspace", help="工作區路徑")
    parser.add_argument("--state-dir", help="狀態目錄（jobs.json 在這裡）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出排著的 job")
    run = sub.add_parser("run", help="現在就跑一次")
    run.add_argument("id", help="job id")
    sub.add_parser("serve", help="守著時間迴圈")

    args = parser.parse_args(argv)
    if not hasattr(args, "id"):
        args.id = None
    return args


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
