"""[Service Definition] 壓縮接縫（``ctx.compaction``）。

**單一實作型**：怎麼摘要是部署決定（雲端模型、本機小模型、之後的規則式），不是使用者
的業務決定。

## 壓縮到底是什麼

log 是 append-only，**一筆都不刪**。壓縮是在 surface 上做一次 ``replace``：一則新的
摘要訊息宣告遮蔽某一段。所以同一份 log 有兩種投影——模型讀 surface 看到摘要，人讀
逐字稿看到完整原文（``surface.py`` 的開頭就寫了這件事，這裡是它的第一個使用者）。

## ⚠️ 只在 turn 邊界切

切在 turn 中間會把 `assistant/message`（帶 tool-use 區塊）跟它的 `tool/result` 拆開。
留下一個沒有呼叫的結果，多數 provider 會直接拒絕整個請求——**而那個錯誤訊息不會告訴
你是壓縮弄的**。

一個完整的 turn 裡，呼叫與結果一定成對。所以「只在 turn 邊界切」不是保守，是**讓
拆開這件事變成不可能**。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Sequence

from ...core.message import Message


COMPACTION_SOURCE = "compaction"
"""摘要訊息的 ``MessageSource.kind``。

兩個地方靠它：規劃時要認出「這個節點是上一次的摘要」（見 :func:`plan_compaction`），
重跑時要認出「這不是使用者說的話」。所以它住在接縫的詞彙裡，不是插件裡。
"""


class CompactionError(RuntimeError):
    """摘要做不出來。"""


@dataclass(frozen=True, slots=True)
class CompactionPlan:
    """要遮蔽哪一段。

    ``start`` / ``end`` 是**surface 節點的 seq**（給 ``ReplaceOp`` 用），
    ``shadowed`` 是那一段裡的每一個節點（``append`` 時必須完整列出）。
    """

    start: int
    end: int
    shadowed: tuple[int, ...]
    kept: tuple[int, ...]
    """壓縮後還留在 surface 上的節點，依序。"""
    turns: int
    """這次要摘掉幾個 turn。"""


class Compactor(ABC):
    """把一段對話變成一段摘要。"""

    @abstractmethod
    async def summarize(self, messages: Sequence[Message], *, agent: Any = None) -> str:
        """把這些訊息摘要成一段文字。

        :param messages: 要摘要的訊息，依序。
        :param agent: 發起的 agent，供 provider 決定用哪條路由。
        :returns: 摘要文字。
        :raises CompactionError: 做不出來。**不要回空字串**——空摘要會把一整段歷史
            換成沒有內容的訊息，而且看起來像成功了。
        """


# ── 規劃（純函數，跟 provider 無關）──────────────────────────────────────


def plan_compaction(
    events: Sequence[Any], nodes: Sequence[int], *, keep_turns: int = 2
) -> CompactionPlan | None:
    """決定要遮蔽 surface 的哪一段。

    **只在 turn 邊界切**（見模組開頭），而且遮蔽的一定是 surface 的**前綴**。

    ⚠️ **不能用 seq 大小判斷「哪些算舊的」。** replace 過的 surface 上，seq 順序跟位置
    順序不一致——上一次的摘要 seq 很高（它是後來才寫的），位置卻在最前面（它站在被它
    取代的那段歷史的位置上）。拿 seq 比大小會算出一個「中間有洞」的範圍，然後在
    ``SurfaceManager.validate`` 那裡爆掉。

    所以這裡走的是**位置**：把每個節點歸到它所屬的 turn，摘要節點一律算成最舊的
    turn 0（它代表的就是最舊那段），再從頭切一刀。

    :param events: 完整的 log。
    :param nodes: 目前 surface 上的節點 seq，**依位置順序**。
    :param keep_turns: 至少留幾個 turn 不動。
    :returns: 計畫；沒有東西可壓縮時為 ``None``。
    """
    if keep_turns < 1:
        raise ValueError("keep_turns 至少要 1——把當前的 turn 也摘掉沒有意義")

    by_seq = {event.seq: event for event in events}
    turn_of, total = _turns_by_seq(events)
    if total <= keep_turns:
        # 連 keep_turns + 1 個 turn 都沒有，切了也只是把剛剛的對話摘掉。
        return None

    keep_from = total - keep_turns + 1
    cut = 0
    for index, seq in enumerate(nodes):
        if turn_of.get(seq, 0) >= keep_from:
            break
        cut = index + 1

    shadowed, kept = tuple(nodes[:cut]), tuple(nodes[cut:])
    if not shadowed:
        return None

    # ⚠️ 只有**真的會投影成訊息**的節點值得摘。全部都投不出訊息（例如只有空的
    # assistant 訊息）的話，摘要會是一段對空氣的總結。
    if not any(_is_meaningful(by_seq.get(seq)) for seq in shadowed):
        return None

    turns = len({turn_of.get(seq, 0) for seq in shadowed if turn_of.get(seq, 0) > 0})
    return CompactionPlan(
        start=shadowed[0],
        end=shadowed[-1],
        shadowed=shadowed,
        kept=kept,
        turns=max(turns, 1),
    )


def _turns_by_seq(events: Sequence[Any]) -> tuple[dict[int, int], int]:
    """每個事件屬於第幾個 turn（1-based），以及一共幾個 turn。

    **摘要節點一律歸到 turn 0。** 它是在某個晚近的 turn 裡寫出來的，但它代表的是最舊
    那一段——照寫入時間歸類，下一次壓縮就會把它判成「要保留的近期內容」，然後想去摘
    它後面那些**更舊**的節點，切出一個中間有洞的範圍。
    """
    turn_of: dict[int, int] = {}
    current = 0
    for event in events:
        if event.type == "turn/start":
            current += 1
        turn_of[event.seq] = 0 if is_summary(event) else current
    return turn_of, current


def is_summary(event: Any) -> bool:
    """這筆事件是不是一則壓縮摘要。

    :param event: 要判斷的事件。
    :returns: 是摘要為 ``True``。
    """
    if event.type != "user/message":
        return False
    data = getattr(event, "data", None)
    if not isinstance(data, dict):
        return False
    source = data.get("source")
    return isinstance(source, dict) and source.get("kind") == COMPACTION_SOURCE


def _is_meaningful(event: Any) -> bool:
    if event is None:
        return False
    return event.type in ("user/message", "assistant/message", "tool/result")


__all__ = [
    "COMPACTION_SOURCE",
    "CompactionError",
    "CompactionPlan",
    "Compactor",
    "is_summary",
    "plan_compaction",
]
