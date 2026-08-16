"""重跑的命令列入口。

用法::

    cd develop
    .venv/bin/python -m harness_core.eval list                 # 有哪些對話可以重跑
    .venv/bin/python -m harness_core.eval show web-3           # 會送出去的是哪幾則
    .venv/bin/python -m harness_core.eval run web-3            # 用現在的設定重跑
    .venv/bin/python -m harness_core.eval run web-3 --model gpt-5
    .venv/bin/python -m harness_core.eval run web-3 --repeat 10 --live       # 統計穩定度
    .venv/bin/python -m harness_core.eval run web-3 --repeat 10 --rubric r.json  # 統計答對率
    .venv/bin/python -m harness_core.eval run dump.jsonl       # 從匯出檔重跑

``show`` 是**乾跑**：不打模型、不花錢，先確認抽出來的輸入是你想重跑的那幾則。挑錯
session 或篩選寫錯的成本在這裡是零，跑下去才發現就不是了。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
from pathlib import Path

from ..app.compose import compose
from ..app.config import AppConfig
from ..core.ids import SessionId
from .compare import Comparison, compare, render
from .judge import Judge, JudgeError, load_rubrics, rubrics_for
from .repeat import RepeatReport, summarize
from .repeat import render as repeat_render
from .rerun import RerunOptions, rerun
from .transcript import Transcript, TranscriptError, from_events, from_jsonl

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"


async def main(argv: list[str] | None = None) -> int:
    """跑一個重跑子命令。

    :param argv: 命令列參數；省略則用 ``sys.argv``。
    :returns: 行程的離開碼——**有差異就回 1**，這樣它可以直接當 CI 的一個步驟。
    """
    args = _parse(argv)
    config = _config(args)

    ctx = await compose(config)
    try:
        if args.command == "list":
            return await _list(ctx)

        source = await _load(ctx, args.ref)
        if args.command == "show":
            print(_describe(source))
            return 0

        times = max(1, int(args.repeat or 1))
        if args.live:
            print(
                f"{BOLD}⚠ 真跑模式{RESET}：工具會真的執行（權限已降到 read-only）。",
                file=sys.stderr,
            )
        print(
            f"{DIM}重跑 {source.id}：{len(source.turns)} 個 turn"
            + (f"、{times} 次" if times > 1 else "")
            + f"{RESET}\n"
        )
        if times == 1:
            result = await rerun(
                ctx,
                source,
                cwd=str(config.workspace),
                options=RerunOptions(
                    session_id=args.id,
                    provider=args.provider,
                    model=args.model,
                    live=bool(args.live),
                ),
            )
            comparison = compare(result)
            print(render(comparison))
            passed = await _judge_once(ctx, args, source, comparison)
            print(f"\n{DIM}新的一場存成 {result.session_id}{RESET}")
            # 有評審的話**以評審為準**：一致率只講「跟當初一不一樣」，而當初可能就是錯的。
            if passed is not None:
                return 0 if passed else 1
            return 0 if comparison.clean else 1

        report = await _repeat(ctx, config, source, args, times)
        print(repeat_render(report))
        # 有一次不一致就回 1。**分母是次數**：跑十次成功九次不是「幾乎沒問題」，
        # 是「每十次會有一次給使用者錯的東西」。
        return 0 if report.clean_rate == 1.0 else 1
    except (TranscriptError, ValueError) as exc:
        print(f"{BOLD}✗{RESET} {exc}", file=sys.stderr)
        return 2
    finally:
        # dispose 會把持久層的緩衝刷進去。少了它，重跑的那一場只存在記憶體裡。
        await ctx.dispose()


# ── 子命令 ──────────────────────────────────────────────────────────────


def _judge_of(ctx, args) -> Judge | None:
    """要不要評審、用哪條路由評。

    ⚠️ **評審模型可以（而且通常應該）跟被評的不同**——同一個模型答錯的原因，評審是
    同一個模型的話很可能會照著錯一次。
    """
    if not (args.judge or args.rubric):
        return None
    return Judge(ctx, provider=args.judge_provider or "", model=args.judge_model or "")


async def _grade(judge: Judge, comparison: Comparison, rubrics: dict[int, str]) -> tuple[dict, list[str]]:
    """評一場的每個 turn。

    有判準才評**那一個 turn**；沒有判準的 turn 直接跳過——硬評會得到「這個回答看起來
    很完整」，而那不是資訊。
    """
    verdicts, errors = {}, []
    for diff in comparison.turns:
        expect = rubrics.get(diff.index)
        if not expect:
            continue
        try:
            verdicts[diff.index] = await judge.grade(diff.prompt, diff.produced_reply, expect)
        except JudgeError as exc:
            # 評審掛掉不等於回答錯了。記下來，不要算成不通過。
            errors.append(f"turn {diff.index}：{exc}")
    return verdicts, errors


async def _judge_once(ctx, args, source: Transcript, comparison: Comparison) -> bool | None:
    """單跑時評一次，並把結果印出來。

    :returns: 全部通過為 ``True``；沒有開評審則是 ``None``（跟「沒通過」要分得開）。
    """
    judge = _judge_of(ctx, args)
    rubrics = rubrics_for(
        load_rubrics(args.rubric) if args.rubric else {},
        [t.index for t in source.turns],
    )
    if not judge or not rubrics:
        return None

    verdicts, errors = await _grade(judge, comparison, rubrics)
    print("")
    for index, verdict in sorted(verdicts.items()):
        mark = "  " if verdict.passed else " ✗"
        print(f"{mark} turn {index}  {'通過' if verdict.passed else '沒過'}：{verdict.reason}")
        for item in verdict.missing:
            print(f"       ✗ {item}")
    for message in errors:
        print(f" ? 評審自己出錯 {message}")
    return bool(verdicts) and all(v.passed for v in verdicts.values())


async def _repeat(ctx, config, source: Transcript, args, times: int) -> RepeatReport:
    """同一批輸入跑 N 次。

    **一次一次跑，不併發。** 併發會撞到 API 的速率限制，而被限流的那幾次會以「錯誤」
    的形式進統計——那是量到基礎設施，不是量到模型。

    ⚠️ 每一次的 id 都不一樣（`--id` 只當前綴），因為 N 次全部是要留著給人點進去看的
    正常對話。
    """
    judge = _judge_of(ctx, args)
    rubrics = rubrics_for(
        load_rubrics(args.rubric) if args.rubric else {},
        [t.index for t in source.turns],
    )
    if judge and not rubrics:
        print(
            f"{DIM}  沒有判準檔（--rubric），評審不會啟動——"
            f"沒有判準的評分量不到正確率{RESET}",
            file=sys.stderr,
        )
    comparisons, ids, failures, verdicts, judge_errors = [], [], [], [], []
    for index in range(1, times + 1):
        print(f"{DIM}  第 {index}/{times} 次…{RESET}", file=sys.stderr)
        try:
            result = await rerun(
                ctx,
                source,
                cwd=str(config.workspace),
                options=RerunOptions(
                    session_id=f"{args.id}-{index}" if args.id else None,
                    provider=args.provider,
                    model=args.model,
                    live=bool(args.live),
                ),
            )
        except Exception as exc:  # noqa: BLE001 —— 一次掛掉不該讓整批統計消失
            failures.append(f"第 {index} 次：{type(exc).__name__}: {exc}")
            continue
        comparison = compare(result)
        comparisons.append(comparison)
        ids.append(str(result.session_id))
        if judge and rubrics:
            graded, errors = await _grade(judge, comparison, rubrics)
            verdicts.append(graded)
            judge_errors.extend(errors)
    return summarize(
        comparisons,
        session_ids=ids,
        failures=failures,
        runs=times,
        verdicts=verdicts,
        judge_errors=judge_errors,
    )


async def _list(ctx) -> int:
    if not ctx.has("persistence"):
        print("沒有持久層，沒有東西可以列（HARNESS_PERSISTENCE=0？）", file=sys.stderr)
        return 2
    rows = await ctx.persistence.list_sessions()
    if not rows:
        print("還沒有存過任何對話。")
        return 0
    for row in rows:
        name = row.title or "（未命名）"
        print(f"{row.header.id:<28} {name[:40]:<42} {row.event_count} 個事件")
    return 0


async def _load(ctx, ref: str) -> Transcript:
    """從檔案或持久層讀一份紀錄。

    判斷方式是**這個路徑存不存在**，不是看副檔名——session id 本來就可以長得像檔名。
    """
    path = Path(ref)
    if path.exists():
        return from_jsonl(path.read_text(encoding="utf-8").splitlines())
    if not ctx.has("persistence"):
        raise TranscriptError(f"'{ref}' 不是檔案，而且沒有持久層可以查")
    header, events = await ctx.persistence.load(SessionId(ref))
    return from_events(header, events)


def _describe(source: Transcript) -> str:
    lines = [
        f"{source.id}" + (f"（{source.title}）" if source.title else ""),
        f"  原始模型 {source.provider}/{source.model}" if source.model else "",
        f"  {len(source.turns)} 個 turn、{len(source.calls)} 次工具呼叫",
        "",
    ]
    for turn in source.turns:
        flag = f"  {DIM}[有 {turn.extra_inputs} 則 steering 不會重送]{RESET}" if turn.extra_inputs else ""
        lines.append(f"  {turn.index}. {_clip(turn.prompt, 72)}{flag}")
        for call in turn.calls:
            lines.append(f"     {DIM}▸ {call.name}{' ✗' if call.is_error else ''}{RESET}")
    return "\n".join(line for line in lines if line != "")


# ── 設定 ────────────────────────────────────────────────────────────────


def _config(args) -> AppConfig:
    """組出重跑用的設定。

    兩個刻意的偏離：

    * **不自動命名** —— 每個 turn 結束都打一次模型只是花錢，而重跑的名字不重要。
    * **權限開到 allow、核可自動過** —— 重跑的工具**根本不會執行**（替身掛在
      ``tools/execute`` 上短路），所以問核可只會讓非互動的重跑卡死。這是**組合期**
      的決定，不是在管線裡開後門：守衛照跑，不變式 #4 沒有被繞過。
    """
    base = AppConfig.from_env(args.workspace, provider=args.provider, model=args.model)
    overrides = {
        "auto_title": False,
        # 替身模式下工具**根本不會執行**，所以 allow 不是開後門。真跑模式就不一樣了
        # ——降到 read-only，寫檔與指令會被拒絕。要真的讓它改東西是另一個決定。
        "permission_mode": "read-only" if getattr(args, "live", False) else "allow",
        "auto_approve": True,
        "approval": "cli",
    }
    if args.state_dir:
        overrides["state_dir"] = Path(args.state_dir)
    return dataclasses.replace(base, **overrides)


def _parse(argv: list[str] | None):
    parser = argparse.ArgumentParser(
        prog="harness-eval", description="拿舊 log 的輸入重跑一遍"
    )
    parser.add_argument("--workspace", help="工作區路徑（預設同互動 CLI）")
    parser.add_argument("--state-dir", help="狀態目錄；要跟後端指同一個才看得到那些對話")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出存過的對話")

    show = sub.add_parser("show", help="乾跑：看看會重送哪幾則輸入")
    show.add_argument("ref", help="session id 或匯出的 .jsonl 檔")

    run = sub.add_parser("run", help="重跑並比對")
    run.add_argument("ref", help="session id 或匯出的 .jsonl 檔")
    run.add_argument("--model", help="換一個模型")
    run.add_argument("--provider", help="換一條路由")
    run.add_argument("--id", help="新 session 的 id（預設從來源衍生）")
    run.add_argument(
        "--rubric",
        metavar="檔案",
        help="判準檔（JSON）。**有它才量得到「答對率」**——見 eval/judge.py",
    )
    run.add_argument(
        "--judge",
        action="store_true",
        help="開 LLM 評審（給了 --rubric 就自動開）",
    )
    run.add_argument("--judge-model", help="評審用哪個模型（建議跟被評的不同）")
    run.add_argument("--judge-provider", help="評審用哪條路由")
    run.add_argument(
        "--live",
        action="store_true",
        help="工具**真的執行**（不用替身）。權限自動降到 read-only",
    )
    run.add_argument(
        "--repeat",
        type=int,
        metavar="N",
        help="同一批輸入跑 N 次，統計穩定度（**一次跑產生的是軼事**）",
    )

    args = parser.parse_args(argv)
    for name in (
        "ref", "model", "provider", "id", "repeat", "live",
        "rubric", "judge", "judge_model", "judge_provider",
    ):
        if not hasattr(args, name):
            setattr(args, name, None)
    return args


def _clip(text: str, width: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
