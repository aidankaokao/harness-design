"""Event-sourced 的 session log。

一個 :class:`Session` 是一條 **append-only 的事件序列**——agent 互動歷史的唯一真相
來源。模型的 message history **不儲存**，是用 :meth:`Session.derive_messages` 從
log 推導出來的；重播就是重新推導同一份事件。

這帶來四件用 ``messages: list`` 做不到的事：

* **壓縮不毀原文** —— 摘要是一次 surface ``replace``，被遮蔽的事件一筆都沒刪
* **Fork 就是取前綴** —— 邊界必須落在 turn 外，不靜默裁切
* **UI 與模型是同一份 log 的兩種投影** —— 不用同步兩份狀態
* **可稽核** —— 「模型為什麼知道這件事」有一筆帶 seq 與 time 的紀錄可查
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, replace as dataclass_replace
from typing import Any, Callable, Iterable

from ..context import Service
from ..disposable import Disposer, once
from ..ids import SessionId
from ..json_value import JsonValue, snapshot_json
from ..message import Message
from .surface import (
    SurfaceManager,
    derive_event_message,
    fold_surface,
    is_append_origin,
)
from .types import (
    TITLE,
    ReplaceOp,
    SessionEvent,
    SurfaceError,
    SurfaceOp,
    TurnEndReason,
    event_spec,
    is_surface_type,
)

SESSION_FORMAT_VERSION = 0
"""on-disk 格式版本。目前**沒有相容承諾**——backend 直接拒絕不認得的版本。"""


class SessionError(ValueError):
    """一筆候選事件或一次 session 操作違反了核心契約。"""


@dataclass(frozen=True, slots=True)
class SessionHeader:
    """建立時就固定的中繼資料。

    刻意**不放進事件 log**——它是儲存層的事，不是可重播的對話狀態。
    """

    id: SessionId
    version: int = SESSION_FORMAT_VERSION
    created_at: int = 0
    cwd: str | None = None
    parent_session: SessionId | None = None
    seed_length: int = 0
    """持久的 fork 血緣邊界。跟 :attr:`Session.first_live_seq` 不同——後者是這次
    行程內的建構事實，resume 時等於整份 log 的長度。"""
    delegation_depth: int = 0
    """血緣是**資料**，永遠不影響可見性。想限制委派深度就讀這個數字。"""


def _now_ms() -> int:
    return int(time.time() * 1000)


class Session:
    """一條 append-only 的 :class:`SessionEvent` 序列。

    普通類別，不是 Service——活的實例透過 ``ctx.sessions.create()`` 產生。
    """

    __slots__ = (
        "_header",
        "_log",
        "_surface",
        "_first_live_seq",
        "_publish",
        "_message_cache",
        "_cached_generation",
        "_request_header",
    )

    def __init__(
        self,
        header: SessionHeader,
        seed: Iterable[SessionEvent] | None = None,
    ) -> None:
        """
        :param header: 建立中繼資料。
        :param seed: 用來 replay / fork / resume 的既有事件。
        """
        self._header = header
        self._log: list[SessionEvent] = list(seed or ())
        self._verify_seed()
        self._surface = SurfaceManager(fold_surface(self._log).nodes)
        self._first_live_seq = len(self._log)
        self._publish: Callable[[Session, SessionEvent], None] | None = None
        self._message_cache: dict[int, Message | None] = {}
        self._cached_generation = -1
        self._request_header: JsonValue | None = None
        for event in self._log:
            if event.type == "request/header":
                self._request_header = event.data

        # 種子歷史與本次執行的寫入在位元組層級一模一樣，所以要一個邊界標記。少了它
        # 就分不出「上次崩在壓縮中途」和「現在正在壓縮」。已經以標記結尾的種子不再
        # 補標記，否則每次打開一個沒動過的 session 都會讓 log 長一筆。
        if seed is not None and not (
            self._log and self._log[-1].type == "session/end-seed"
        ):
            self.append("session/end-seed", {})

    def _verify_seed(self) -> None:
        for index, event in enumerate(self._log):
            if event.seq != index:
                raise SessionError(
                    f"種子事件的 seq 不連續：位置 {index} 的事件 seq 是 {event.seq}"
                )

    # ── 讀取 ────────────────────────────────────────────────────────────

    @property
    def id(self) -> SessionId:
        """session 身分，來自 header 的唯一一份。"""
        return self._header.id

    @property
    def header(self) -> SessionHeader:
        """建立中繼資料。"""
        return self._header

    @property
    def events(self) -> tuple[SessionEvent, ...]:
        """append-only log 的快照。"""
        return tuple(self._log)

    @property
    def seq(self) -> int:
        """下一筆事件的 seq——永遠等於 log 長度（``seq == len(log)`` 契約）。"""
        return len(self._log)

    @property
    def surface(self) -> SurfaceManager:
        """會投影成模型訊息的節點。"""
        return self._surface

    @property
    def first_live_seq(self) -> int:
        """**這個行程**寫入的第一個 seq；沒有種子時是 0。

        比它小的 seq 是透過建構進來的（replay / fork / resume），從來沒有publish 過。
        """
        return self._first_live_seq

    def request_header(self) -> JsonValue | None:
        """最新的 ``request/header`` 快照——下一次請求要拿來比對的那一份。

        每個請求的完整信封（call config、system prompt、工具 schema）都在 log 裡，
        所以**每一次對話請求都是 log 的純函數**。只在變了的時候記完整快照，靠取最新
        的一筆重建（不是記差異——delta 要正確 fold 太容易出錯）。

        :returns: 最新的快照，還沒有任何 header 事件則為 ``None``。
        """
        return self._request_header

    @property
    def title(self) -> str | None:
        """目前的標題，從 log 推導。

        取**最後一筆** ``session/title``——改名是 append 新的一筆，不是改舊的那筆，
        所以改名歷史是免費附帶的。

        :returns: 標題；從來沒命名過則為 ``None``（呼叫端自己決定要顯示什麼）。
        """
        for event in reversed(self._log):
            if event.type == TITLE:
                text = event.data.get("title") if isinstance(event.data, dict) else None
                return str(text) if text else None
        return None

    def transcript(self) -> tuple[SessionEvent, ...]:
        """人看的逐字稿：以 ``append`` 進入 surface 的事件。

        跟 :meth:`derive_messages` 是**同一份 log 的另一種投影**——surface 刻意遮蔽
        被摘要的範圍，但逐字稿要顯示完整原文。

        :returns: 依序的 append 來源事件。
        """
        return tuple(e for e in self._log if is_append_origin(e))

    # ── 寫入 ────────────────────────────────────────────────────────────

    def append(
        self,
        type: str,
        data: Any,
        *,
        surface_op: SurfaceOp | None = None,
        source_event_seqs: Iterable[int] | None = None,
        ignorable: bool | None = None,
    ) -> SessionEvent:
        """把一筆事件加到 log 尾端。

        所有驗證都在這裡做完才提交——log 是持久的真相來源，壞事件必須在寫入點就爆，
        不能拖到 backend flush 才爆。

        :param type: 事件型別；必須先用 ``register_event_type`` 宣告過。
        :param data: 事件內容；必須是無損 JSON，會被深拷貝快照。
        :param surface_op: 怎麼加入 surface。surface 型別**必要**，其他型別**禁止**。
        :param source_event_seqs: 這筆事件引用的更早事件。
        :param ignorable: 覆寫型別宣告的預設值。
        :returns: 已記錄的事件，帶指派好的 ``seq`` / ``time`` 與資料快照。
        :raises SessionError: 型別未註冊、資料不是無損 JSON、surface 中繼資料錯誤，
            或引用了不存在／不在更早位置的事件。
        :raises SurfaceError: 取代範圍在目前的 surface 上無效。
        """
        spec = event_spec(type)
        if spec is None:
            raise SessionError(
                f"事件型別 '{type}' 未註冊。新的模型可見輸入必須先宣告型別。"
            )

        is_surface = is_surface_type(type)
        if is_surface and surface_op is None:
            raise SessionError(f"'{type}' 是 surface 事件，必須宣告 surface_op")
        if not is_surface and surface_op is not None:
            raise SessionError(f"'{type}' 不是 surface 事件，不可帶 surface_op")

        seqs = tuple(source_event_seqs) if source_event_seqs is not None else None
        if seqs is not None:
            self._verify_source_seqs(seqs)

        if surface_op is not None:
            self._surface.validate(surface_op, seqs)

        snapshot = snapshot_json(data)

        event = SessionEvent(
            type=type,
            seq=len(self._log),
            time=_now_ms(),
            data=snapshot,
            ignorable=spec.ignorable if ignorable is None else ignorable,
            source_event_seqs=seqs,
            surface_op=surface_op,
        )

        self._log.append(event)
        if surface_op is not None:
            self._surface.commit(event.seq, surface_op)
        if type == "request/header":
            self._request_header = snapshot

        if self._publish is not None:
            self._publish(self, event)
        return event

    def _verify_source_seqs(self, seqs: tuple[int, ...]) -> None:
        if len(set(seqs)) != len(seqs):
            raise SessionError("source_event_seqs 有重複")
        limit = len(self._log)
        for seq in seqs:
            if not 0 <= seq < limit:
                raise SessionError(
                    f"source_event_seqs 引用了不存在的更早事件：{seq}"
                )

    # ── 推導 ────────────────────────────────────────────────────────────

    def derive_messages(self) -> list[Message]:
        """從 log 推導出模型看的 history。

        **增量快取**：每個 surface 節點只投影一次，所以一次呼叫的成本是 O(新節點數)。
        surface 被改寫（壓縮）時整份重建。

        :returns: 每次呼叫都是新的 list；裡面的訊息物件是 frozen 且共用的。
        """
        generation = self._surface.replace_generation
        if generation != self._cached_generation:
            self._message_cache.clear()
            self._cached_generation = generation

        out: list[Message] = []
        for seq in self._surface.nodes:
            if seq not in self._message_cache:
                self._message_cache[seq] = derive_event_message(self._log[seq])
            message = self._message_cache[seq]
            if message is not None:
                out.append(message)
        return out

    def derive_event_message(self, event: SessionEvent) -> Message | None:
        """把單一事件投影成訊息，用的是跟 :meth:`derive_messages` 完全相同的規則。

        :param event: 要投影的事件。
        :returns: 投影出的訊息，或 ``None``。
        """
        return derive_event_message(event)

    # ── 內部：由 store 使用 ─────────────────────────────────────────────

    def _attach(self, publish: Callable[[Session, SessionEvent], None]) -> Disposer:
        if self._publish is not None:
            raise SessionError("這個 session 已經掛上發布 hook 了")
        self._publish = publish

        def detach() -> None:
            self._publish = None

        return once(detach)


def ends_outside_turn(events: Iterable[SessionEvent]) -> bool:
    """這段前綴是不是結束在一個 turn 之外。

    只有 turn 邊界是安全的切點：step 中間可能有 ``tool/call`` 還沒配對到
    ``tool/result``，切下去會得到一段殘缺歷史，讓模型看到「呼叫了工具但永遠沒有結果」。

    :param events: 候選的前綴。
    :returns: 結束在 turn 之外為 ``True``。
    """
    depth = 0
    for event in events:
        if event.type == "turn/start":
            depth += 1
        elif event.type == "turn/end":
            depth -= 1
    return depth == 0


class SessionStore(Service):
    """記憶體內的 session 註冊表（``ctx.sessions``）。

    持久化刻意不在這裡實作——持久層插件訂閱 ``session/event``，並在 ``session/flush``
    時把緩衝刷出去。
    """

    name = "sessions"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._sessions: dict[SessionId, Session] = {}
        self._removers: dict[SessionId, Disposer] = {}
        self._counter = 0

    # ── 建立 ────────────────────────────────────────────────────────────

    def create(
        self,
        id: SessionId | None = None,
        *,
        seed: Iterable[SessionEvent] | None = None,
        cwd: str | None = None,
        parent_session: SessionId | None = None,
        seed_length: int = 0,
        delegation_depth: int = 0,
    ) -> Session:
        """建立一個活的 session 並發布它。

        :param id: session 身分；省略則由 store 產生。
        :param seed: 用來 replay / fork / resume 的既有事件。
        :param cwd: 工作目錄；有值時必須是絕對路徑（backend 會用它分目錄）。
        :param parent_session: fork 來源的血緣紀錄。
        :param seed_length: 持久的 fork 邊界。
        :param delegation_depth: 委派層數，是資料不是結構。
        :returns: 已發布的活 session。
        :raises SessionError: 這個 id 已經存在，或 ``cwd`` 不是絕對路徑。
        """
        if cwd is not None and not os.path.isabs(cwd):
            raise SessionError(f"cwd 必須是絕對路徑：{cwd!r}")

        session_id = id if id is not None else self._mint_id()
        if session_id in self._sessions:
            raise SessionError(f"session '{session_id}' 已經存在")

        header = SessionHeader(
            id=session_id,
            created_at=_now_ms(),
            cwd=cwd,
            parent_session=parent_session,
            seed_length=seed_length,
            delegation_depth=delegation_depth,
        )
        session = Session(header, seed)
        self._enter(session)
        self.ctx.emit("session/created", session)
        return session

    def restore(self, header: SessionHeader, events: Iterable[SessionEvent]) -> Session:
        """從持久層把一個既有 session 叫回來。

        **跟 :meth:`create` 分開，不是多加幾個可選參數。** ``create`` 會自己產生
        ``created_at`` 與 ``version``——復原時走它，舊對話的建立時間每次重啟都會變成
        現在，格式版本也會被悄悄「升級」成當前值，那正好讓 ``version`` 失去意義。

        ⚠️ **回傳的 log 可能比 ``events`` 長一筆**：種子存在時 :class:`Session` 會補一個
        ``session/end-seed`` 標記，而那次 append 發生在發布器掛上之前，不會發
        ``session/event``。呼叫端**必須**自己把差額寫回持久層，否則 log 會缺號，下一次
        復原時 ``_verify_seed`` 會拒絕整個 session。

        :param header: 從持久層讀回來的中繼資料，原樣使用。
        :param events: 依 ``seq`` 排好的既有事件。
        :returns: 已發布的活 session。
        :raises SessionError: 這個 id 已經活著，或版本對不上，或種子的 seq 不連續。
        """
        if header.id in self._sessions:
            raise SessionError(f"session '{header.id}' 已經存在")
        if header.version != SESSION_FORMAT_VERSION:
            # 不要猜。格式變了就要有明確的遷移，靜默讀進來會得到一份意義不明的歷史。
            raise SessionError(
                f"session '{header.id}' 的格式版本是 {header.version}，"
                f"這個版本只認得 {SESSION_FORMAT_VERSION}"
            )
        session = Session(header, events)
        self._enter(session)
        self.ctx.emit("session/restored", session)
        return session

    def fork(
        self,
        source: Session | SessionId,
        boundary: int | None = None,
        child_id: SessionId | None = None,
    ) -> Session:
        """從一段穩定的前綴建立子 session。

        :param source: 來源 session 或它的 id。
        :param boundary: 要 fork 到哪一筆（含）；省略表示來源目前的最後一筆。
        :param child_id: 子 session 的 id；省略則由 store 產生。
        :returns: 建立好的子 session。
        :raises SessionError: 來源不存在、邊界超出範圍，或前綴結束在一個未關閉的
            turn 之內——**不靜默裁切**，因為呼叫端該明確知道自己要切在哪。
        """
        parent = source if isinstance(source, Session) else self._require(source)
        events = parent.events
        end = len(events) - 1 if boundary is None else boundary

        if end < -1 or end >= len(events):
            raise SessionError(f"fork 邊界 {end} 超出來源 session 的範圍")

        prefix = events[: end + 1]
        if not ends_outside_turn(prefix):
            raise SessionError(
                f"fork 邊界 {end} 落在一個未關閉的 turn 之內；請選一個 turn/end 之後的位置"
            )

        return self.create(
            child_id,
            seed=[dataclass_replace(e) for e in prefix],
            cwd=parent.header.cwd,
            parent_session=parent.id,
            seed_length=len(prefix),
            delegation_depth=parent.header.delegation_depth,
        )

    # ── 讀取 ────────────────────────────────────────────────────────────

    def get(self, id: SessionId) -> Session | None:
        """查一個活的 session。

        :param id: session 身分。
        :returns: session，不存在則為 ``None``。
        """
        return self._sessions.get(id)

    def list(self) -> list[Session]:
        """所有活的 session，依建立順序。

        :returns: 新的 list；改它不影響 store。
        """
        return list(self._sessions.values())

    # ── 生命週期 ────────────────────────────────────────────────────────

    async def flush(self, session: Session) -> bool:
        """派發持久化屏障，等所有持久層 listener 跑完。

        :param session: 要確保寫入持久層的 session。
        :returns: 是否有任何持久層 listener 參與。
        """
        has_listener = self.ctx.has_listeners("session/flush")
        await self.ctx.parallel("session/flush", session)
        return has_listener

    def dispose(self, id: SessionId) -> None:
        """把一個 session 移出 store 並發布 ``session/disposed``。

        :param id: 要移除的 session 身分。不存在時是 no-op。
        """
        remove = self._removers.pop(id, None)
        if remove is not None:
            remove()

    def _enter(self, session: Session) -> None:
        self._sessions[session.id] = session

        def publish(s: Session, event: SessionEvent) -> None:
            self.ctx.emit("session/event", s, event)

        detach = session._attach(publish)

        def remove() -> None:
            detach()
            if self._sessions.get(session.id) is session:
                del self._sessions[session.id]
                self._removers.pop(session.id, None)
                self.ctx.emit("session/disposed", session)

        remover = once(remove)
        self._removers[session.id] = remover
        self.ctx.effect(remover)

    def _require(self, id: SessionId) -> Session:
        session = self._sessions.get(id)
        if session is None:
            raise SessionError(f"沒有活的 session '{id}'")
        return session

    def _mint_id(self) -> SessionId:
        self._counter += 1
        return SessionId(f"session-{self._counter}")


__all__ = [
    "SESSION_FORMAT_VERSION",
    "TITLE",
    "ReplaceOp",
    "Session",
    "SessionError",
    "SessionEvent",
    "SessionHeader",
    "SessionStore",
    "SurfaceError",
    "SurfaceOp",
    "TurnEndReason",
    "ends_outside_turn",
]
