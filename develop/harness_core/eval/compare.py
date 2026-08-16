"""把兩場對話並排，指出哪裡不一樣。

**這裡不評分，只做篩選。** 文字相似度回答不了「新版本比較好嗎」——同一件事換個說法
相似度就掉下來，而胡說八道的版本可能字面上跟原文很像。它能回答的是另一個問題：

    這 20 個 turn 裡，哪 3 個值得我親自看？

所以判定分成三種強度，強的在前：

1. **結束原因變了** —— 客觀事實。原本跑完的 turn 現在報錯，不必再看相似度。
2. **工具序列變了** —— 也是客觀事實，而且通常是真正的行為改變（少查了一次資料、
   多跑了一次指令）。
3. **回覆不像** —— 只是提示。

之後要接 LLM 當評審（「這兩個回答哪個正確」）就掛在第 3 條上面，前兩條不需要模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from .recorded_tools import ReplayReport
from .rerun import RerunResult
from .transcript import RecordedCall, Transcript, canonical

Verdict = Literal["same", "reply", "tools", "error", "missing"]
"""一個 turn 的判定。``missing`` 是重跑根本沒產生這個 turn。"""

SIMILAR_ENOUGH = 0.85
"""回覆相似度低於這個就標出來讓人看。

**這個數字是個門檻，不是真理。** 調高會多看幾個沒事的 turn，調低會漏掉真的變了的。
它只影響「要不要提醒你看」，不影響任何客觀判定。
"""


@dataclass(frozen=True, slots=True)
class TurnDiff:
    """一個 turn 的並排結果。"""

    index: int
    prompt: str
    verdict: Verdict
    similarity: float
    source_calls: tuple[str, ...]
    produced_calls: tuple[str, ...]
    source_reply: str = ""
    produced_reply: str = ""
    source_reason: str = ""
    produced_reason: str = ""
    note: str = ""

    @property
    def changed(self) -> bool:
        return self.verdict != "same"


@dataclass(frozen=True, slots=True)
class Comparison:
    """整場的比對結果。"""

    source: Transcript
    produced: Transcript
    turns: tuple[TurnDiff, ...]
    replay: ReplayReport

    @property
    def changed(self) -> tuple[TurnDiff, ...]:
        """需要人看的那幾個 turn。"""
        return tuple(t for t in self.turns if t.changed)

    @property
    def clean(self) -> bool:
        """完全沒有變化（工具序列一致、沒有錯誤、回覆夠像）。"""
        return not self.changed and not self.replay.diverged


def compare(result: RerunResult) -> Comparison:
    """並排兩場對話。

    :param result: :func:`~harness_core.eval.rerun.rerun` 的產物。
    :returns: 每個 turn 的判定與整體摘要。
    """
    produced_by_index = {t.index: t for t in result.produced.turns}
    diffs: list[TurnDiff] = []

    # 用**序號**配對，不是用位置：重跑的 turn 編號從 1 開始重新數，跟原始 log 的
    # 編號未必一樣（原始那場可能是從復原的 session 續跑的）。所以兩邊都按順序配。
    for position, before in enumerate(result.source.turns, start=1):
        after = produced_by_index.get(position)
        if after is None:
            diffs.append(
                TurnDiff(
                    index=position,
                    prompt=before.prompt,
                    verdict="missing",
                    similarity=0.0,
                    source_calls=_signature(before.calls),
                    produced_calls=(),
                    source_reply=before.reply,
                    source_reason=before.end_reason,
                    note="重跑沒有產生這個 turn",
                )
            )
            continue

        source_calls = _signature(before.calls)
        produced_calls = _signature(after.calls)
        similarity = _similarity(before.reply, after.reply)

        if after.end_reason != before.end_reason:
            verdict: Verdict = "error" if after.end_reason != "completed" else "reply"
        elif source_calls != produced_calls:
            verdict = "tools"
        elif similarity < SIMILAR_ENOUGH:
            verdict = "reply"
        else:
            verdict = "same"

        diffs.append(
            TurnDiff(
                index=position,
                prompt=before.prompt,
                verdict=verdict,
                similarity=similarity,
                source_calls=source_calls,
                produced_calls=produced_calls,
                source_reply=before.reply,
                produced_reply=after.reply,
                source_reason=before.end_reason,
                produced_reason=after.end_reason,
                note="這個 turn 原本有 steering，重跑沒有送，比對僅供參考"
                if before.extra_inputs
                else "",
            )
        )

    return Comparison(
        source=result.source,
        produced=result.produced,
        turns=tuple(diffs),
        replay=result.replay,
    )


def render(comparison: Comparison) -> str:
    """把比對結果畫成終端機報告。

    :param comparison: :func:`compare` 的產物。
    :returns: 可以直接 print 的多行文字。
    """
    source, produced = comparison.source, comparison.produced
    lines = [
        f"重跑 {source.id}" + (f"（{source.title}）" if source.title else ""),
        f"  原始：{source.provider}/{source.model}"
        if source.model
        else "  原始：（log 沒記模型）",
        f"  這次：{produced.provider}/{produced.model}",
        f"  turn：{len(comparison.turns)}",
        "",
    ]

    for diff in comparison.turns:
        lines.append(f"{_MARK[diff.verdict]} turn {diff.index}  {_clip(diff.prompt, 60)}")
        if diff.verdict == "same":
            continue
        if diff.source_calls != diff.produced_calls:
            lines.append(f"    工具  舊 {_calls(diff.source_calls)}")
            lines.append(f"          新 {_calls(diff.produced_calls)}")
        if diff.source_reason != diff.produced_reason:
            lines.append(f"    收尾  {diff.source_reason} → {diff.produced_reason}")
        if diff.verdict in ("reply", "tools", "error"):
            lines.append(f"    回覆  相似度 {diff.similarity:.0%}")
            lines.append(f"          舊 {_clip(diff.source_reply, 70)}")
            lines.append(f"          新 {_clip(diff.produced_reply, 70)}")
        if diff.note:
            lines.append(f"    ⚠ {diff.note}")

    replay = comparison.replay
    lines.extend(
        [
            "",
            f"工具替身  命中 {replay.hits}"
            + (f"｜重複用 {replay.repeats}" if replay.repeats else "")
            + (f"｜沒錄到 {len(replay.misses)}" if replay.misses else "")
            + (f"｜沒用到 {len(replay.unused)}" if replay.unused else ""),
        ]
    )
    for name, args in replay.misses[:5]:
        lines.append(f"    沒錄到  {name} {_clip(args, 60)}")
    for name, args in replay.unused[:5]:
        lines.append(f"    沒用到  {name} {_clip(args, 60)}")

    changed = comparison.changed
    lines.append("")
    lines.append(
        "沒有差異。" if comparison.clean else f"有 {len(changed)} 個 turn 值得看。"
    )
    return "\n".join(lines)


_MARK: dict[str, str] = {
    "same": "  ",
    "reply": " ~",
    "tools": " ≠",
    "error": " ✗",
    "missing": " ?",
}


def _signature(calls: tuple[RecordedCall, ...]) -> tuple[str, ...]:
    """一個 turn 的工具序列，可以直接比較。

    帶參數而不是只帶工具名：同樣呼叫兩次 ``read``，讀不同檔案是不同的行為。
    """
    return tuple(f"{c.name}({canonical(c.arguments)})" for c in calls)


def _similarity(before: str, after: str) -> float:
    if not before and not after:
        return 1.0
    if not before or not after:
        return 0.0
    return SequenceMatcher(None, before, after).ratio()


def _calls(signature: tuple[str, ...]) -> str:
    return "（無）" if not signature else "、".join(_clip(s, 40) for s in signature)


def _clip(text: str, width: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


__all__ = ["SIMILAR_ENOUGH", "Comparison", "TurnDiff", "Verdict", "compare", "render"]
