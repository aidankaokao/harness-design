"""Session log 的事件詞彙。

架構不變式：**Model-visible ⟺ logged**——任何進到模型請求的東西都必須能從 log
重建。所以要加一種新的模型可見輸入，就必須加一個新的事件型別。

事件型別註冊表是**可擴充的**：插件用 :func:`register_event_type` 宣告自己的型別，
不必改核心。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Union

from ..json_value import JsonValue


class SurfaceError(ValueError):
    """候選事件違反了 surface 契約。"""


@dataclass(frozen=True, slots=True)
class ReplaceOp:
    """用這個事件取代 surface 上 ``start`` 到 ``end``（含兩端）的節點。

    ``start`` / ``end`` 是**surface 位置**的一對邊界，不是數值區間。前一次 replace
    會把一個高 seq 的節點放到舊位置上，所以 ``start`` 的數值可能大於 ``end``——
    比的是它們在 surface 上的位置。
    """

    start: int
    end: int


SurfaceOp = Union[Literal["append"], ReplaceOp]
"""一個事件怎麼加入 surface。``'append'`` 是接在尾端；:class:`ReplaceOp` 是遮蔽一段。"""


@dataclass(frozen=True, slots=True)
class SessionEvent:
    """log 裡的一筆不可變紀錄。

    ``surface_op`` 與 ``source_event_seqs`` 只在 surface 型別上有值——非 surface 的
    事件（邊界標記、chunk、request header）永遠不帶 surface 中繼資料。
    """

    type: str
    seq: int
    """log 內的單調位置。契約是 ``seq == len(log)``——不可跳號。"""
    time: int
    """Unix epoch 毫秒。"""
    data: JsonValue
    ignorable: bool = False
    """讀者不認得 ``type`` 時可否安全跳過。

    預設 ``False`` 表示**必要**：讀到不認得又沒標記的事件，必須拒絕重建整個 session，
    而不是靜默丟掉它——因為一個不認得的必要事件可能改變後面所有事件的解讀方式。
    忘了標記會造成「過度拒絕」（不方便），漏標記會造成「靜默地繼續一個殘缺的 session」
    （災難）。往安全的方向倒。
    """
    source_event_seqs: tuple[int, ...] | None = None
    """這筆事件引用了哪些更早的事件。

    兩個用途：replace 用它列出所有被遮蔽的節點（必須完整）；``assistant/message``
    用它列出組裝自己的那些 chunk，讓重播能還原打字效果。
    """
    surface_op: SurfaceOp | None = None


# ── 可擴充的事件型別註冊表 ──────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class EventTypeSpec:
    """一種 session 事件型別的宣告。"""

    name: str
    surface: bool = False
    """這個型別會不會投影成模型看得到的訊息。"""
    ignorable: bool = False
    """讀者不認得它時可否安全跳過。"""


_EVENT_TYPES: dict[str, EventTypeSpec] = {}


def register_event_type(
    name: str, *, surface: bool = False, ignorable: bool = False
) -> EventTypeSpec:
    """宣告一種 session 事件型別。

    :param name: 事件型別名稱，例如 ``'compaction/start'``。
    :param surface: 這個型別會投影成訊息（只有這種才能帶 ``surface_op``）。
    :param ignorable: 讀者不認得它時可以跳過。
    :returns: 註冊好的宣告。
    :raises ValueError: 同名但屬性不同的型別已經註冊過——重複註冊相同宣告是允許的
        （模組重載），衝突則大聲失敗。
    """
    spec = EventTypeSpec(name=name, surface=surface, ignorable=ignorable)
    existing = _EVENT_TYPES.get(name)
    if existing is not None and existing != spec:
        raise ValueError(f"事件型別 '{name}' 已用不同屬性註冊過：{existing}")
    _EVENT_TYPES[name] = spec
    return spec


def event_spec(name: str) -> EventTypeSpec | None:
    """查一種事件型別的宣告。

    :param name: 事件型別名稱。
    :returns: 宣告，未註冊則為 ``None``。
    """
    return _EVENT_TYPES.get(name)


def is_surface_type(name: str) -> bool:
    """這種事件型別會不會投影成訊息。

    :param name: 事件型別名稱。
    :returns: 是 surface 型別為 ``True``。
    """
    spec = _EVENT_TYPES.get(name)
    return spec is not None and spec.surface


def known_event_types() -> frozenset[str]:
    """目前已註冊的所有事件型別。

    :returns: 型別名稱集合。
    """
    return frozenset(_EVENT_TYPES)


# ── 核心事件型別 ────────────────────────────────────────────────────────
#
# 只有三種會投影成訊息。其他都是結構性的：邊界標記、重播素材、請求信封。

TURN_START = register_event_type("turn/start")
TURN_END = register_event_type("turn/end")
STEP_START = register_event_type("step/start")
STEP_END = register_event_type("step/end")

USER_MESSAGE = register_event_type("user/message", surface=True)
ASSISTANT_MESSAGE = register_event_type("assistant/message", surface=True)
TOOL_RESULT = register_event_type("tool/result", surface=True)

ASSISTANT_CHUNK = register_event_type("assistant/chunk")
TOOL_CALL = register_event_type("tool/call")
REQUEST_HEADER = register_event_type("request/header")
TODO_WRITE = register_event_type("todo/write")
END_SEED = register_event_type("session/end-seed")

TITLE = "session/title"
register_event_type(TITLE, ignorable=True)
"""這個對話叫什麼名字。

**存成事件而不是可變欄位**，理由跟 ``approval/always`` 一樣：log 是真相，標題就跟著
fork、跟著復原、跟著匯出走，不必另外做一份持久化。改名只是再 append 一筆，順便免費
得到改名歷史。

標成 ignorable 是因為它不影響訊息投影——只畫對話的讀者跳過它，重建出來的內容完全正確。"""

SURFACE_EVENT_TYPES = frozenset({"user/message", "assistant/message", "tool/result"})
"""會投影成訊息的三種型別。只有這些能帶 ``surface_op``。"""


# ── turn 的結束原因 ─────────────────────────────────────────────────────

TurnEndReason = Literal[
    "completed",
    "aborted",
    "blocked",
    "error",
    "max-tokens",
    "interrupted",
]
"""一個 turn 為什麼結束。

``interrupted`` 是唯一不由迴圈寫入的——它是崩潰復原時，替一個永遠沒關上的 turn
補上的收尾。
"""


__all__ = [
    "SURFACE_EVENT_TYPES",
    "EventTypeSpec",
    "ReplaceOp",
    "SessionEvent",
    "SurfaceError",
    "SurfaceOp",
    "TurnEndReason",
    "event_spec",
    "is_surface_type",
    "known_event_types",
    "register_event_type",
]
