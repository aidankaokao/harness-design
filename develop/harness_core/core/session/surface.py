"""Surface：log 裡會投影成模型訊息的那個子集。

log 什麼都有——turn 邊界、token 碎片、請求信封。**只有三種會變成訊息**，它們構成
「surface」（水面上露出來的部分）。

壓縮就是在 surface 上做一次 ``replace``：新的摘要事件宣告遮蔽某一段，**原始事件
一筆都不刪**。所以同一份 log 有兩種投影：

* 模型讀 surface → 看到摘要
* 人讀逐字稿 → 讀 ``append`` 來源的事件 → 看到完整原文
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ..ids import CallId, MessageId
from ..message import (
    Message,
    MessageSource,
    ToolResultBlock,
    UserMessage,
    block_from_json,
    message_from_json,
)
from .types import ReplaceOp, SessionEvent, SurfaceError, SurfaceOp, is_surface_type

TOOL_RESULT_SOURCE = MessageSource("tool-result")
"""工具結果投影成的 user 訊息帶這個來源，跟人類輸入區分開。"""


class SurfaceManager:
    """surface 的增量投影，同時負責在提交前驗證候選事件。

    驗證與推進走同一份狀態，所以「能不能加進來」跟「加進來之後長怎樣」不可能不一致。
    """

    __slots__ = ("_nodes", "_replace_generation")

    def __init__(self, nodes: Iterable[int] = ()) -> None:
        self._nodes: list[int] = list(nodes)
        self._replace_generation = 0

    @property
    def nodes(self) -> tuple[int, ...]:
        """目前 surface 上的事件 seq，依模型可見順序。"""
        return tuple(self._nodes)

    @property
    def replace_generation(self) -> int:
        """已提交的位置性取代次數。

        增量消費者靠它區分「單純長尾巴」與「歷史被改寫」——後者要重建快取。
        """
        return self._replace_generation

    def validate(
        self,
        surface_op: SurfaceOp,
        source_event_seqs: tuple[int, ...] | None,
    ) -> None:
        """檢查一個候選的 surface 操作，**在它進 log 之前**。

        :param surface_op: 候選事件宣告的加入方式。
        :param source_event_seqs: 候選事件引用的更早事件。
        :raises SurfaceError: 取代範圍不存在、順序顛倒，或沒有完整列出被遮蔽的節點。
        """
        if not isinstance(surface_op, ReplaceOp):
            if surface_op != "append":
                raise SurfaceError(f"未知的 surface 操作：{surface_op!r}")
            return

        start_index = self._index_of(surface_op.start)
        end_index = self._index_of(surface_op.end)
        if start_index > end_index:
            raise SurfaceError(
                f"取代範圍顛倒：seq {surface_op.start} 在 surface 上位於 "
                f"seq {surface_op.end} 之後"
            )

        shadowed = set(self._nodes[start_index : end_index + 1])
        declared = set(source_event_seqs or ())
        missing = shadowed - declared
        if missing:
            raise SurfaceError(
                f"source_event_seqs 沒有列出被遮蔽的節點：{sorted(missing)}"
            )

    def commit(self, seq: int, surface_op: SurfaceOp) -> None:
        """把一個已驗證的事件推進 surface。

        :param seq: 事件的 seq。
        :param surface_op: 它宣告的加入方式。
        """
        if surface_op == "append":
            self._nodes.append(seq)
            return
        assert isinstance(surface_op, ReplaceOp)
        start_index = self._index_of(surface_op.start)
        end_index = self._index_of(surface_op.end)
        self._nodes[start_index : end_index + 1] = [seq]
        self._replace_generation += 1

    def _index_of(self, seq: int) -> int:
        try:
            return self._nodes.index(seq)
        except ValueError:
            raise SurfaceError(f"seq {seq} 不在目前的 surface 上") from None


@dataclass(frozen=True, slots=True)
class SurfaceFoldResult:
    """重播一份 log 的 surface 操作後的完整結果。"""

    nodes: tuple[int, ...]
    replacements: tuple[tuple[int, tuple[int, ...]], ...]
    """每次取代：``(取代者的 seq, 實際被遮蔽的 seq)``，依事件順序。"""


def fold_surface(events: Iterable[SessionEvent]) -> SurfaceFoldResult:
    """從一份完整的 log 重播出 surface。

    :param events: 依序的事件。
    :returns: 目前的節點與每一次取代實際遮蔽了誰。
    """
    manager = SurfaceManager()
    replacements: list[tuple[int, tuple[int, ...]]] = []
    for event in events:
        if event.surface_op is None:
            continue
        if isinstance(event.surface_op, ReplaceOp):
            start = manager._index_of(event.surface_op.start)
            end = manager._index_of(event.surface_op.end)
            replacements.append((event.seq, tuple(manager._nodes[start : end + 1])))
        manager.commit(event.seq, event.surface_op)
    return SurfaceFoldResult(nodes=manager.nodes, replacements=tuple(replacements))


def derive_event_message(event: SessionEvent) -> Message | None:
    """把一筆事件投影成一則模型訊息。

    這是 :meth:`Session.derive_messages` 對每個 surface 節點套用的純函數。公開它是
    為了讓外部重建器用**完全相同的規則**投影，不可能跟快取版本各說各話。

    :param event: 要投影的事件。
    :returns: 投影出的訊息，或 ``None``（這筆事件不產生訊息）。
    """
    if not is_surface_type(event.type):
        return None

    data = event.data
    assert isinstance(data, dict)

    if event.type == "user/message":
        return message_from_json(data)

    if event.type == "assistant/message":
        message = message_from_json(data["message"])
        # 空內容的 assistant 訊息仍要留在 log（它保存 usage 與路由），但送給模型
        # 是沒有意義的，有些 provider 甚至會拒絕。
        if not message.content:
            return None
        return message

    if event.type == "tool/result":
        return UserMessage(
            id=MessageId(f"tool-result:{data['call_id']}"),
            content=(
                ToolResultBlock(
                    call_id=CallId(data["call_id"]),
                    content=tuple(block_from_json(b) for b in data["content"]),
                    is_error=bool(data.get("is_error", False)),
                ),
            ),
            source=TOOL_RESULT_SOURCE,
        )

    # 可擴充的聯集：插件註冊的 surface 型別由它自己的投影器處理。
    return None


def is_append_origin(event: SessionEvent) -> bool:
    """這筆事件是不是以 ``append`` 進入 surface 的。

    人看的逐字稿讀這些事件——因為 surface 刻意遮蔽了被摘要的範圍，而逐字稿要顯示
    完整原文。

    :param event: 要判斷的事件。
    :returns: 是 append 來源為 ``True``。
    """
    return event.surface_op == "append"


__all__ = [
    "TOOL_RESULT_SOURCE",
    "SurfaceFoldResult",
    "SurfaceManager",
    "derive_event_message",
    "fold_surface",
    "is_append_origin",
]
