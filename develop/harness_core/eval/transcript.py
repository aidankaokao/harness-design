"""把 session log 讀成「重跑需要的東西」。

重跑跟忠實重播**不是同一件事**，別混用一個名字：

============  ================================  ==============================
              忠實重播                          重跑
============  ================================  ==============================
用途          給人看當時的畫面                  給評測用
做法          把 log 摺成訊息（``derive_messages``）  **只取使用者輸入**，其餘重新產生
============  ================================  ==============================

所以這個模組做的是**減法**。它把 log 拆成三堆：

1. **輸入** —— 使用者真的打了什麼。這是重跑唯一會餵進去的東西。
2. **工具結果** —— 降級成「上次的答案」，只當替身與比對基準。
3. **模型回覆** —— 只當比對基準，**絕不餵回模型**。

⚠️ **不是每一則 ``user/message`` 都是使用者說的話。** 動態 prompt context 物化、
工具的 ``additional_contexts`` 都走同一個事件型別，靠 ``source.kind`` 區分。把它們
一起當輸入重跑，等於自己編了一段對話——所以這裡只認 ``kind == "user"``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from ..core.ids import SessionId
from ..core.json_value import JsonValue
from ..core.message import ContentBlock, TextBlock, block_from_json
from ..core.session import SessionHeader
from ..core.session.types import ReplaceOp, SessionEvent

USER_KIND = "user"
"""``MessageSource.kind`` 是這個才算人類輸入。"""


class TranscriptError(ValueError):
    """log 讀不成一份可重跑的紀錄。"""


@dataclass(frozen=True, slots=True)
class RecordedCall:
    """上一次跑的時候，某個工具被這樣呼叫、回了這個。

    ``content`` 是**模型看得到的那份**，不是工具的回傳值——不變式 #6 說 ``value``
    不進 ``tool/result`` 事件，所以 log 裡本來就沒有它。重跑當替身用剛好夠：模型
    當初看到什麼，這次就讓它看到什麼。
    """

    name: str
    arguments: JsonValue
    content: tuple[ContentBlock, ...]
    is_error: bool
    meta: JsonValue = None
    turn: int = 0
    call_id: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """配對用的鍵：工具名 + 正規化後的參數。

        **不能用 ``call_id``**——重跑會產生全新的 id。用「呼叫長什麼樣子」配對才有
        意義：同樣的問題問同樣的工具，就該拿到同樣的答案。
        """
        return (self.name, canonical(self.arguments))


@dataclass(frozen=True, slots=True)
class RecordedTurn:
    """一個 turn：使用者說了什麼，模型做了什麼。"""

    index: int
    """turn 編號，從 1 開始。"""
    prompt: str
    """使用者輸入的文字。"""
    calls: tuple[RecordedCall, ...] = ()
    reply: str = ""
    """模型最後說的話（這個 turn 所有 assistant 文字串起來）。"""
    end_reason: str = "completed"
    extra_inputs: int = 0
    """這個 turn 裡除了第一則以外，還有幾則人類輸入（steering）。

    ⚠️ **重跑不會送它們。** steering 的意義綁在時機上——「模型正要做 X 的時候我插嘴」
    ——而重跑的模型未必會走到同一步。硬送會製造一場現實中沒發生過的對話。所以記下
    筆數，讓報告能說「這個 turn 不完全可比」，而不是假裝沒這回事。
    """


@dataclass(frozen=True, slots=True)
class Transcript:
    """一場對話裡「可以重跑的部分」。"""

    id: SessionId
    header: SessionHeader
    turns: tuple[RecordedTurn, ...] = ()
    title: str | None = None
    model: str = ""
    """當初是哪個模型跑的（第一則 assistant 訊息記的）。比對報告要寫這個。"""
    provider: str = ""

    @property
    def calls(self) -> tuple[RecordedCall, ...]:
        """所有 turn 的工具呼叫，依發生順序。"""
        return tuple(call for turn in self.turns for call in turn.calls)

    @property
    def prompts(self) -> tuple[str, ...]:
        """重跑會送出去的那幾則輸入。"""
        return tuple(turn.prompt for turn in self.turns)


# ── 讀取 ────────────────────────────────────────────────────────────────


def from_events(header: SessionHeader, events: Sequence[SessionEvent]) -> Transcript:
    """把一串 session 事件讀成 :class:`Transcript`。

    :param header: session 中繼資料。
    :param events: 依 ``seq`` 排好的事件。
    :returns: 只含輸入與比對基準的紀錄。
    """
    builder = _Builder()
    for event in _visible(events):
        builder.feed(event)
    turns = tuple(t for t in builder.finish() if t.prompt)
    return Transcript(
        id=header.id,
        header=header,
        turns=turns,
        title=builder.title,
        model=builder.model,
        provider=builder.provider,
    )


def from_jsonl(lines: Iterable[str]) -> Transcript:
    """讀匯出的 JSONL。

    格式就是 ``PersistenceProvider.export_jsonl`` 吐出來的那份——**匯出是傾印，不是
    翻譯**，所以匯入也不翻譯。兩邊共用一個格式，去識別化才能當成「這個格式上的一個
    轉換」而不是各自長一個解析器。

    :param lines: JSONL 的每一行（結尾換行可有可無）。
    :returns: 只含輸入與比對基準的紀錄。
    :raises TranscriptError: 沒有 header 行，或有一行不是合法 JSON。
    """
    header: SessionHeader | None = None
    events: list[SessionEvent] = []
    for number, raw in enumerate(lines, start=1):
        text = raw.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TranscriptError(f"第 {number} 行不是合法 JSON：{exc}") from exc
        kind = row.get("kind")
        if kind == "header":
            header = _header_from_json(row)
        elif kind == "event":
            events.append(_event_from_json(row))
        else:
            # 不認得的 kind 大聲失敗：靜默跳過等於「重跑了一份殘缺的輸入」，
            # 而且會在比對階段變成看不懂的差異。
            raise TranscriptError(f"第 {number} 行的 kind 不認得：{kind!r}")
    if header is None:
        raise TranscriptError("這份 JSONL 沒有 header 行")
    return from_events(header, events)


# ── 內部 ────────────────────────────────────────────────────────────────


def _visible(events: Sequence[SessionEvent]) -> list[SessionEvent]:
    """套用 replace，讓被壓縮遮蔽掉的事件不進重跑。

    log 是 append-only，壓縮是用一筆 replace 蓋住舊的一段。重跑要的是**當時模型
    看得到的那份輸入**，所以被遮蔽的必須拿掉——否則被壓縮掉的提問會復活。
    """
    masked: set[int] = set()
    for event in events:
        op = event.surface_op
        if isinstance(op, ReplaceOp):
            lo, hi = sorted((op.start, op.end))
            masked.update(range(lo, hi + 1))
    return [e for e in events if e.seq not in masked]


@dataclass
class _Builder:
    turns: list[RecordedTurn] = field(default_factory=list)
    title: str | None = None
    model: str = ""
    provider: str = ""
    _index: int = 0
    _prompt: str = ""
    _extra: int = 0
    _reply: list[str] = field(default_factory=list)
    _calls: list[RecordedCall] = field(default_factory=list)
    _pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    _open: bool = False

    def feed(self, event: SessionEvent) -> None:
        handler = getattr(self, "_on_" + event.type.replace("/", "_"), None)
        if handler is not None:
            handler(event.data if isinstance(event.data, dict) else {})

    def finish(self) -> list[RecordedTurn]:
        # 崩潰時停在 turn 中間的 log 沒有 turn/end。照樣收下來——它的輸入一樣可以重跑。
        if self._open:
            self._close("interrupted")
        return self.turns

    # 事件 ──────────────────────────────────────────────────────────────

    def _on_turn_start(self, data: dict[str, Any]) -> None:
        if self._open:
            self._close("interrupted")
        self._open = True
        self._index = int(data.get("turn", len(self.turns) + 1))
        self._prompt = ""
        self._extra = 0
        self._reply = []
        self._calls = []

    def _on_turn_end(self, data: dict[str, Any]) -> None:
        if self._open:
            self._close(str(data.get("reason", "completed")))

    def _on_user_message(self, data: dict[str, Any]) -> None:
        if (data.get("source") or {}).get("kind") != USER_KIND:
            return  # 注入的 context、工具的後續補充——不是使用者說的話
        text = _text_of(data.get("content") or ())
        if not text:
            return
        if self._prompt:
            self._extra += 1
        else:
            self._prompt = text

    def _on_assistant_message(self, data: dict[str, Any]) -> None:
        raw = data.get("message")
        if not isinstance(raw, dict):
            return
        if not self.model:
            self.model = str(raw.get("model") or "")
            self.provider = str(raw.get("provider") or "")
        text = _text_of(raw.get("content") or ())
        if text:
            self._reply.append(text)

    def _on_tool_call(self, data: dict[str, Any]) -> None:
        call_id = str(data.get("call_id") or "")
        self._pending[call_id] = {
            "name": str(data.get("name") or ""),
            "arguments": _parse_arguments(data.get("arguments")),
        }

    def _on_tool_result(self, data: dict[str, Any]) -> None:
        call_id = str(data.get("call_id") or "")
        call = self._pending.pop(call_id, None)
        if call is None:
            return  # 配不到 tool/call 的孤兒結果：重跑沒有它也能跑，不值得整份拒絕
        self._calls.append(
            RecordedCall(
                name=call["name"],
                arguments=call["arguments"],
                content=tuple(
                    block_from_json(b) for b in (data.get("content") or ()) if isinstance(b, dict)
                ),
                is_error=bool(data.get("is_error")),
                meta=data.get("meta"),
                turn=self._index,
                call_id=call_id,
            )
        )

    def _on_session_title(self, data: dict[str, Any]) -> None:
        title = data.get("title")
        if isinstance(title, str) and title:
            self.title = title  # 最後一筆說了算

    # ──────────────────────────────────────────────────────────────────

    def _close(self, reason: str) -> None:
        self.turns.append(
            RecordedTurn(
                index=self._index,
                prompt=self._prompt,
                calls=tuple(self._calls),
                reply="".join(self._reply),
                end_reason=reason,
                extra_inputs=self._extra,
            )
        )
        self._open = False
        self._pending.clear()


def _text_of(blocks: Iterable[Any]) -> str:
    out: list[str] = []
    for raw in blocks:
        if not isinstance(raw, dict):
            continue
        block = block_from_json(raw)
        if isinstance(block, TextBlock):
            out.append(block.text)
    return "".join(out)


def _parse_arguments(raw: Any) -> JsonValue:
    """``tool/call`` 存的是**未解析的 JSON 字串**（就是模型產生的樣子）。

    解不開就原樣留著字串——模型吐了壞 JSON 也是一筆真實紀錄，配對時字串對字串比一樣
    有意義。
    """
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw


def canonical(value: JsonValue) -> str:
    """把參數壓成一個可比較的字串。

    鍵排序過，所以 ``{"a":1,"b":2}`` 與 ``{"b":2,"a":1}`` 是同一次呼叫——模型兩次
    產生的欄位順序不保證一樣，用原始字串比會把相同的呼叫算成不同的。
    """
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(value)


def _header_from_json(row: dict[str, Any]) -> SessionHeader:
    parent = row.get("parent_session")
    return SessionHeader(
        id=SessionId(row["id"]),
        version=int(row.get("version", 0)),
        created_at=int(row.get("created_at", 0)),
        cwd=row.get("cwd"),
        parent_session=SessionId(parent) if parent else None,
        seed_length=int(row.get("seed_length", 0)),
        delegation_depth=int(row.get("delegation_depth", 0)),
    )


def _event_from_json(row: dict[str, Any]) -> SessionEvent:
    raw_op = row.get("surface_op")
    if isinstance(raw_op, dict):
        surface_op: Any = ReplaceOp(start=int(raw_op["start"]), end=int(raw_op["end"]))
    elif raw_op == "append":
        surface_op = "append"
    else:
        surface_op = None
    seqs = row.get("source_event_seqs")
    return SessionEvent(
        type=str(row["type"]),
        seq=int(row["seq"]),
        time=int(row.get("time", 0)),
        data=row.get("data"),
        ignorable=bool(row.get("ignorable", False)),
        source_event_seqs=tuple(int(s) for s in seqs) if seqs is not None else None,
        surface_op=surface_op,
    )


__all__ = [
    "RecordedCall",
    "RecordedTurn",
    "Transcript",
    "TranscriptError",
    "canonical",
    "from_events",
    "from_jsonl",
]
