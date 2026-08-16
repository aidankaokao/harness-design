"""修剪同一個 turn 裡的舊工具結果。

## 為什麼 turn 級壓縮救不了這個

壓縮（`plugins/compaction.py`）只在 turn 邊界動作，切掉的是**整個 turn**。但真正會爆
context 的樣態常常是**單一個 turn 裡面**：模型 grep 出三百個檔案、讀了六個大檔、跑了
一次輸出很長的指令——這些全部發生在同一個 turn 裡，而那個 turn 還沒結束。

壓縮那邊遇到這種情況只會在 log 裡留一句「沒有可以壓縮的完整 turn」然後什麼都不做。
這個插件就是那句話的解法。

## 分工：一個管過去，一個管現在

* **壓縮** —— turn 邊界，摘掉**已經結束**的 turn
* **修剪** —— turn 中間，丟掉**正在跑的這個 turn**裡比較舊的工具結果

所以兩者不會搶同一段歷史，也不需要互相知道對方存在。第一個 step 一定沒有工具結果，
修剪自然不會在壓縮的時機動作。

## ⚠️ 丟內容，不丟結構

被修剪的事件仍然是一則 ``tool/result``、仍然帶著同一個 ``call_id``、``is_error``
照舊。**少一個 tool result，多數 provider 會直接拒絕整個請求**——而那個錯誤訊息不會
告訴你是修剪弄的。

`is_error` 要留還有第二個理由：把當初的失敗變成一段中性的「內容已移除」，模型會以為
那次呼叫成功過，然後接著往下推理。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Sequence

from ..core.context import Context, plugin
from ..core.session.types import ReplaceOp
from .compaction import DEFAULT_RATIO, context_window, last_input_tokens

logger = logging.getLogger(__name__)

PRUNED_FLAG = "pruned"
"""事件 data 上的標記。認得出「已經修過的」才不會一直重修同一則。"""

DEFAULT_KEEP_RECENT = 3
"""最近幾則工具結果不動。

模型正在用的就是最後那幾則——把它們丟掉，它會立刻再呼叫一次同樣的工具，context 沒省到
還多一輪。
"""

DEFAULT_MIN_CHARS = 2000
"""小於這個長度就不值得修。省下的空間補不上「內容不見了」造成的推理成本。"""


@dataclass(frozen=True, slots=True)
class PruningConfig:
    """什麼時候修、修哪些。"""

    enabled: bool = True
    ratio: float = DEFAULT_RATIO
    keep_recent: int = DEFAULT_KEEP_RECENT
    min_chars: int = DEFAULT_MIN_CHARS
    max_input_tokens: int | None = None


def result_text_length(data: Any) -> int:
    """一則工具結果在模型眼裡有多長。

    :param data: ``tool/result`` 事件的 data。
    :returns: 所有文字區塊的字數合計。
    """
    total = 0
    for block in (data or {}).get("content") or ():
        if isinstance(block, dict):
            total += len(str(block.get("text") or ""))
    return total


def plan_pruning(
    events: Sequence[Any],
    nodes: Sequence[int],
    *,
    turn: int,
    keep_recent: int = DEFAULT_KEEP_RECENT,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> tuple[int, ...]:
    """挑出這個 turn 裡該修剪的工具結果。

    :param events: 完整的 log。
    :param nodes: 目前 surface 上的節點 seq，依位置順序。
    :param turn: 正在跑的 turn 編號；**只修這個 turn 的**，更早的是壓縮的工作。
    :param keep_recent: 最近幾則不動。
    :param min_chars: 短於這個長度就不修。
    :returns: 要修剪的事件 seq，依位置順序；沒有就是空的。
    """
    by_seq = {event.seq: event for event in events}
    candidates: list[int] = []
    for seq in nodes:
        event = by_seq.get(seq)
        if event is None or event.type != "tool/result":
            continue
        data = event.data if isinstance(event.data, dict) else {}
        if int(data.get("turn", -1)) != turn:
            continue
        candidates.append(seq)

    # ⚠️ 保留數要從**這個 turn 的全部**工具結果算起，不是從「夠長的」算起：
    # 短的那幾則也佔著「最近」的位置，模型正在讀的就是它們。
    keepable = candidates[:-keep_recent] if keep_recent else candidates
    out = []
    for seq in keepable:
        data = by_seq[seq].data
        if data.get(PRUNED_FLAG):
            continue
        if result_text_length(data) < min_chars:
            continue
        out.append(seq)
    return tuple(out)


def pruned_data(data: Any, name: str = "") -> dict[str, Any]:
    """把一則工具結果換成一句「內容已移除」。

    :param data: 原本的事件 data。
    :param name: 這個結果是哪個工具產生的（查得到才填）。
    :returns: 新事件的 data。
    """
    size = result_text_length(data)
    which = f"`{name}` 的結果" if name else "工具結果"
    return {
        **{k: v for k, v in data.items() if k != "content"},
        "content": [
            {
                "type": "text",
                "text": (
                    f"（這則{which}原本有 {size} 個字，因為 context 快滿了已經移除。"
                    "內容還需要的話重新呼叫一次同樣的工具。）"
                ),
            }
        ],
        PRUNED_FLAG: True,
    }


class _Pruner:
    def __init__(self, ctx: Context, settings: PruningConfig) -> None:
        self._ctx = ctx
        self._settings = settings

    async def maybe_prune(self, agent: Any, turn: int) -> None:
        session = getattr(agent, "session", None)
        if session is None:
            return
        budget = self._budget(agent)
        used = last_input_tokens(session)
        if budget is None or used is None or used < budget:
            return

        seqs = plan_pruning(
            session.events,
            session.surface.nodes,
            turn=turn,
            keep_recent=self._settings.keep_recent,
            min_chars=self._settings.min_chars,
        )
        if not seqs:
            return

        names = _call_names(session.events)
        for seq in seqs:
            event = next(e for e in session.events if e.seq == seq)
            data = dict(event.data)
            session.append(
                "tool/result",
                pruned_data(data, names.get(str(data.get("call_id", "")), "")),
                # 一個節點換一個節點——換掉的是內容，不是它在對話裡的位置。
                surface_op=ReplaceOp(start=seq, end=seq),
                source_event_seqs=(seq,),
            )
        logger.info(
            "session %s 在 turn %d 修剪了 %d 則工具結果（原本 %d tokens）",
            session.id, turn, len(seqs), used,
        )

    def _budget(self, agent: Any) -> int | None:
        if self._settings.max_input_tokens:
            return self._settings.max_input_tokens
        window = context_window(self._ctx, agent)
        # 沒宣告脈絡長度時**安靜地不動作**——壓縮那邊已經喊過同一件事了，
        # 兩個插件對著同一個設定各喊一次只會讓 log 更難讀。
        return int(window * self._settings.ratio) if window else None


def _call_names(events: Sequence[Any]) -> dict[str, str]:
    """``call_id -> 工具名``。修剪後那句話要講得出「重新呼叫哪一個」。"""
    out: dict[str, str] = {}
    for event in events:
        if event.type == "tool/call" and isinstance(event.data, dict):
            out[str(event.data.get("call_id", ""))] = str(event.data.get("name", ""))
    return out


@plugin("agents")
def tool_result_pruning_plugin(ctx: Context, config: Any = None) -> None:
    """在 step 邊界修剪這個 turn 裡的舊工具結果。

    :param ctx: 這個插件的 context。
    :param config: :class:`PruningConfig`。
    """
    settings = config if isinstance(config, PruningConfig) else _coerce(config)
    if not settings.enabled:
        return
    pruner = _Pruner(ctx, settings)

    async def gate(payload: Any, next_: Any) -> Any:
        step = int(payload.get("step") or 0)
        # step 1 沒有這個 turn 的工具結果可修，而那一刻是壓縮的時機。
        if step > 1:
            await pruner.maybe_prune(payload.get("agent"), int(payload.get("turn") or 0))
        return await next_()

    ctx.on("agent/pre-step", gate)


def _coerce(config: Any) -> PruningConfig:
    settings = config or {}
    return PruningConfig(
        enabled=settings.get("enabled", True),
        ratio=float(settings.get("ratio", DEFAULT_RATIO)),
        keep_recent=int(settings.get("keep_recent", DEFAULT_KEEP_RECENT)),
        min_chars=int(settings.get("min_chars", DEFAULT_MIN_CHARS)),
        max_input_tokens=settings.get("max_input_tokens"),
    )


__all__ = [
    "DEFAULT_KEEP_RECENT",
    "DEFAULT_MIN_CHARS",
    "PRUNED_FLAG",
    "PruningConfig",
    "plan_pruning",
    "pruned_data",
    "result_text_length",
    "tool_result_pruning_plugin",
]
