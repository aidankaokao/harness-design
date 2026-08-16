"""同一批輸入跑 N 次，統計出穩定度。

## 為什麼要有這個

實測踩到的（`rerun-design.md` §12）：同一題「L1 8/3 的不良率是多少？」跑四次，**兩次
對、兩次把日期講成別天**。每一次的 SQL 都是對的，錯在讀自己工具結果那一步。另一題跑
兩次，一次載入技能、一次沒有——同樣的問題、同樣的設定。

只跑一次的話，結論會是「這個功能好了」或「這個功能壞了」，而**兩個都不對**。

> **評測不是為了知道「行不行」，是為了知道「多常行」。**

## ⚠️ 它量的是穩定度，不是正確率

比對只做篩選不評分（`compare.py` 開頭就寫了）。所以這裡能算的是「**這一次跟原始紀錄
一不一樣**」，不是「這一次答得對不對」——原始紀錄本身可能就是錯的。

分母是**跑了幾次**，不是幾個 turn。「10 個 turn 有 9 個一致」跟「跑 10 次每次都有一個
turn 不一致」是完全不同的兩件事，而後者才是模型不穩定的樣子。

要真的量正確率，需要一個評審（`rerun-design.md` §7 第 3 條），那是下一件事。**在那
之前，「跑 N 次得到幾種不同的答案」已經足夠告訴你能不能信這個結果。**
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import mean
from typing import Sequence

from .compare import Comparison, Verdict
from .judge import Verdict as Judgement

DIM, RESET = "\033[2m", "\033[0m"


@dataclass(frozen=True, slots=True)
class TurnStability:
    """一個 turn 在 N 次重跑裡的表現。"""

    index: int
    prompt: str
    runs: int
    verdicts: Counter = field(default_factory=Counter)
    """``{判定: 次數}``——`same` / `reply` / `tools` / `error` / `missing`。"""
    tool_sequences: Counter = field(default_factory=Counter)
    """``{帶參數的工具序列: 次數}``。**幾種**比**哪幾種**更重要：兩種就代表模型在分岔。"""
    tool_names: Counter = field(default_factory=Counter)
    """``{只有工具名的序列: 次數}``。

    ⚠️ **兩層要分開看。** 「每次都是 describe → query，只是 SQL 不一樣」跟「有時候查
    有時候不查」是完全不同的兩件事，而前者在帶參數的序列上長得跟後者一樣（都是 N 種）。
    第一次跑真實資料就撞到這個：五次五種序列，但工具名的序列**五次都一樣**。
    """
    replies: tuple[str, ...] = ()
    similarities: tuple[float, ...] = ()
    judged: int = 0
    """這個 turn 被評審評過幾次（沒開評審就是 0）。"""
    passes: int = 0
    """評審判定通過幾次。**這才是「答對率」**——一致率只講「跟當初一不一樣」。"""
    missing: Counter = field(default_factory=Counter)
    """``{沒滿足的要點: 次數}``。修東西的人真正要看的就是這一欄。"""
    reasons: tuple[str, ...] = ()
    """評審給的理由，依次序。**沒有理由的通過跟沒評一樣**，所以要留著給人看。"""

    @property
    def pass_rate(self) -> float:
        return self.passes / self.judged if self.judged else 0.0

    @property
    def matched(self) -> int:
        """跟原始紀錄一致的次數。"""
        return self.verdicts.get("same", 0)

    @property
    def rate(self) -> float:
        return self.matched / self.runs if self.runs else 0.0

    @property
    def stable_tools(self) -> bool:
        """N 次的工具序列完全一樣。"""
        return len(self.tool_sequences) <= 1


@dataclass(frozen=True, slots=True)
class RepeatReport:
    """N 次重跑的統計。"""

    runs: int
    failures: tuple[str, ...] = ()
    """跑不完的那幾次（例外訊息）。**要報出來**——跑 10 次只成功 3 次而分母還是 3，
    統計會漂亮得離譜。"""
    clean_runs: int = 0
    """整場完全一致的次數。"""
    turns: tuple[TurnStability, ...] = ()
    tool_calls: tuple[int, ...] = ()
    """每一次總共呼叫了幾次工具。"""
    misses: tuple[int, ...] = ()
    """每一次有幾個呼叫**沒錄到**。

    ⚠️ **這個數字決定整份統計能不能信。** 工具替身只答得出錄音裡有的呼叫；模型一旦走
    上錄音沒走過的路（換了 SQL、多載入一個 skill），它拿到的是「沒錄到」的失敗，然後
    整個 turn 就卡在死路上。

    那種情況下低一致率量到的是「**harness 跟當初不一樣了**」，不是「模型不穩」——
    第一次跑真實資料就撞到（錄音那場還沒啟用 `data-analysis`，重跑第一件事就是載入它）。
    """
    session_ids: tuple[str, ...] = ()

    @property
    def unusable(self) -> int:
        """有幾次是被「沒錄到」擋住的。"""
        return sum(1 for count in self.misses if count)

    judge_errors: tuple[str, ...] = ()
    """評審自己出錯的次數與訊息。**要分開報**：評審掛掉不等於回答錯了。"""

    @property
    def clean_rate(self) -> float:
        return self.clean_runs / self.runs if self.runs else 0.0

    @property
    def judged(self) -> bool:
        return any(t.judged for t in self.turns)

    @property
    def passed_runs(self) -> int:
        """**每個 turn 都通過**的次數。分母同樣是次數。"""
        if not self.judged:
            return 0
        # 一次跑裡只要有一個 turn 沒過，那一次就不算過——使用者拿到的是整份回答。
        return min((t.passes for t in self.turns if t.judged), default=0)

    @property
    def flaky(self) -> tuple[TurnStability, ...]:
        """**時好時壞**的 turn——這是這份報告最有價值的東西。

        每次都一致（穩定的對）跟每次都不一致（穩定的錯）都好處理；難查的是十次裡錯
        兩次的那種，而它只在跑很多次的時候才看得見。
        """
        return tuple(t for t in self.turns if 0 < t.matched < t.runs)


def summarize(
    comparisons: Sequence[Comparison],
    *,
    session_ids: Sequence[str] = (),
    failures: Sequence[str] = (),
    runs: int | None = None,
    verdicts: Sequence[dict[int, Judgement]] = (),
    judge_errors: Sequence[str] = (),
) -> RepeatReport:
    """把 N 次比對結果摺成一份統計。

    :param comparisons: 每一次重跑的比對結果。
    :param session_ids: 每一次產生的 session id（要能點進去看）。
    :param failures: 跑不完的那幾次的錯誤訊息。
    :param runs: 總共嘗試了幾次；省略則用 ``len(comparisons) + len(failures)``。
    :param verdicts: 每一次的評審判定（``{turn: Verdict}``），跟 ``comparisons`` 對齊。
    :param judge_errors: 評審自己出錯的訊息。
    :returns: 統計結果。
    """
    total = runs if runs is not None else len(comparisons) + len(failures)
    by_index: dict[int, list] = {}
    for comparison in comparisons:
        for diff in comparison.turns:
            by_index.setdefault(diff.index, []).append(diff)

    graded: dict[int, list[Judgement]] = {}
    for one in verdicts:
        for index, verdict in one.items():
            graded.setdefault(index, []).append(verdict)

    turns = []
    for index in sorted(by_index):
        diffs = by_index[index]
        judgements = graded.get(index, [])
        turns.append(
            TurnStability(
                index=index,
                prompt=diffs[0].prompt,
                runs=len(diffs),
                verdicts=Counter(d.verdict for d in diffs),
                tool_sequences=Counter(
                    " → ".join(d.produced_calls) or "（沒有工具）" for d in diffs
                ),
                tool_names=Counter(
                    " → ".join(_name_of(c) for c in d.produced_calls) or "（沒有工具）"
                    for d in diffs
                ),
                replies=tuple(d.produced_reply for d in diffs),
                similarities=tuple(d.similarity for d in diffs),
                judged=len(judgements),
                passes=sum(1 for v in judgements if v.passed),
                missing=Counter(item for v in judgements for item in v.missing),
                reasons=tuple(v.reason for v in judgements),
            )
        )

    return RepeatReport(
        runs=total,
        failures=tuple(failures),
        clean_runs=sum(1 for c in comparisons if c.clean),
        turns=tuple(turns),
        tool_calls=tuple(
            sum(len(t.calls) for t in c.produced.turns) for c in comparisons
        ),
        misses=tuple(len(c.replay.misses) for c in comparisons),
        session_ids=tuple(session_ids),
        judge_errors=tuple(judge_errors),
    )


def render(report: RepeatReport, *, width: int = 60) -> str:
    """把統計畫成終端機報告。

    :param report: :func:`summarize` 的產物。
    :param width: 提示字截到多寬。
    :returns: 可以直接 print 的多行文字。
    """
    done = report.runs - len(report.failures)
    lines = [
        f"跑了 {report.runs} 次"
        + (f"（{len(report.failures)} 次沒跑完）" if report.failures else ""),
        f"整場完全一致：{report.clean_runs}/{done}（{report.clean_rate:.0%}）",
    ]
    if report.tool_calls:
        lines.append(
            f"工具呼叫次數：平均 {mean(report.tool_calls):.1f}"
            f"（{min(report.tool_calls)}–{max(report.tool_calls)}）"
        )
    if report.judged:
        # ⚠️ 這一行放在一致率**上面**：使用者要的是「答對率」，一致率只是它的替代品。
        judged = max(t.judged for t in report.turns)
        lines.insert(
            1,
            f"判準通過（每個 turn 都過）：{report.passed_runs}/{judged}"
            f"（{report.passed_runs / judged if judged else 0:.0%}）",
        )
    if report.unusable:
        # ⚠️ 這一段要在最前面。看到 0% 一致率就去查模型，而真正的原因常常是這個。
        lines.append("")
        lines.append(
            f"⚠️ {report.unusable}/{done} 次踩到「沒錄到的呼叫」"
            f"（共 {sum(report.misses)} 個）——模型走上了錄音沒走過的路，"
            "拿到的是失敗而不是結果。"
        )
        lines.append(
            "   這種情況下低一致率量到的是**harness 跟當初不一樣了**，不是模型抖動。"
        )
    lines.append("")

    for turn in report.turns:
        mark = "  " if turn.matched == turn.runs else ("⚠️" if turn.matched else " ✗")
        lines.append(
            f"{mark} turn {turn.index}  {_clip(turn.prompt, width)}"
            f"    {turn.matched}/{turn.runs} 次一致"
        )
        if turn.matched != turn.runs:
            spread = "、".join(
                f"{verdict}×{count}" for verdict, count in turn.verdicts.most_common()
            )
            lines.append(f"    判定  {spread}")
        if not turn.stable_tools:
            # 兩層分開講。走了不同的路（工具名不同）比同一條路帶不同參數嚴重得多，
            # 而只看帶參數的序列，兩者長得一模一樣。
            if len(turn.tool_names) > 1:
                lines.append(f"    ⚠️ 走了 {len(turn.tool_names)} 條不同的路：")
                for names, count in turn.tool_names.most_common():
                    lines.append(f"        ×{count}  {_clip(names, width + 10)}")
            else:
                lines.append(
                    f"    ⚠️ 路徑一樣（{_clip(next(iter(turn.tool_names)), width)}），"
                    f"但參數有 {len(turn.tool_sequences)} 種："
                )
                for detail in _argument_spread(turn.tool_sequences):
                    lines.append(f"        {detail}")
        if turn.judged:
            lines.append(
                f"    判準  {turn.passes}/{turn.judged} 次通過（{turn.pass_rate:.0%}）"
            )
            for item, count in turn.missing.most_common(5):
                lines.append(f"        ✗ ×{count}  {_clip(item, width + 10)}")
            # 只印一則理由：全部印出來就變成一面牆，而它們通常在講同一件事。
            if turn.reasons:
                lines.append(f"        {DIM}評審說：{_clip(turn.reasons[0], width + 20)}{RESET}")
        if turn.similarities:
            lines.append(
                f"    回覆相似度  平均 {mean(turn.similarities):.0%}"
                f"（最低 {min(turn.similarities):.0%}）"
            )

    flaky = report.flaky
    lines.append("")
    if report.judge_errors:
        # 評審掛掉**不等於**回答錯了。混在一起會讓一次 API 逾時看起來像模型退步。
        lines.append(f"評審自己出錯 {len(report.judge_errors)} 次（不計入通過率）：")
        lines.extend(f"    {_clip(m, width + 20)}" for m in report.judge_errors[:3])
    if report.failures:
        lines.append("跑不完的：")
        lines.extend(f"    {_clip(message, width + 20)}" for message in report.failures[:5])
    if flaky:
        # 這句話是整份報告的重點：時好時壞才是要查的東西。
        lines.append(
            f"**{len(flaky)} 個 turn 時好時壞**"
            f"（{ '、'.join(f'turn {t.index} {t.matched}/{t.runs}' for t in flaky) }）"
            "——這種只跑一次會得到隨機的結論。"
        )
    elif report.clean_rate == 1.0:
        lines.append(f"{report.runs} 次全部一致。")
    else:
        lines.append("每一次都不一致——那是穩定的差異，不是抖動（改了東西？）。")

    if report.session_ids:
        lines.append(f"{DIM}每一次都是一場正常的對話：{'、'.join(report.session_ids)}{RESET}")
    return "\n".join(lines)


def _name_of(signature: str) -> str:
    """``read({"path":"a"})`` → ``read``。"""
    return signature.split("(", 1)[0]


def _argument_spread(sequences: Counter, limit: int = 4) -> list[str]:
    """路徑一樣時，把**第幾個呼叫**開始分岔講出來。

    整串印出來的話，五個只差一個 SQL 的序列看起來完全一樣（前面都被截掉了），而那正是
    第一次跑真實資料時發生的事——報告說「有 5 種」，但畫面上五行長得一模一樣。
    """
    variants = [seq.split(" → ") for seq in sequences]
    length = min(len(v) for v in variants)
    lines: list[str] = []
    for position in range(length):
        distinct = {v[position] for v in variants}
        if len(distinct) > 1:
            lines.append(f"第 {position + 1} 個呼叫（{_name_of(variants[0][position])}）有 {len(distinct)} 種：")
            lines.extend(f"    {_clip(one, 100)}" for one in sorted(distinct)[:limit])
    return lines or ["（長度不同，逐一列出）"] + [
        f"×{count}  {_clip(seq, 100)}" for seq, count in sequences.most_common(limit)
    ]


def _clip(text: str, width: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


__all__ = ["RepeatReport", "TurnStability", "Verdict", "render", "summarize"]
