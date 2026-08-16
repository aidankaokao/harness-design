"""從 log 抽出「可重跑的輸入」這一層。

這裡的重點全都是**減法**：哪些東西不能當成使用者輸入。抽多了比抽少了危險——重跑
一段現實中沒發生過的對話，比對出來的差異全部沒有意義。
"""

import json

import pytest

from harness_core.core.ids import SessionId
from harness_core.core.session import SessionHeader
from harness_core.core.session.types import ReplaceOp, SessionEvent
from harness_core.eval.transcript import (
    TranscriptError,
    canonical,
    from_events,
    from_jsonl,
)

HEADER = SessionHeader(id=SessionId("s1"), version=0, created_at=0, cwd="/w")


def event(seq, type_, data, **kw):
    return SessionEvent(type=type_, seq=seq, time=seq, data=data, **kw)


def user(seq, text, kind="user"):
    return event(
        seq,
        "user/message",
        {
            "role": "user",
            "id": f"m{seq}",
            "content": [{"type": "text", "text": text}],
            "source": {"kind": kind},
        },
        surface_op="append",
    )


def assistant(seq, text, model="gpt-4o"):
    return event(
        seq,
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": text}],
                "provider": "openai",
                "model": model,
            },
        },
        surface_op="append",
    )


def one_turn(prompt="幫我看看", reply="好"):
    return [
        event(0, "turn/start", {"turn": 1}),
        event(1, "step/start", {"turn": 1, "step": 1}),
        user(2, prompt),
        assistant(3, reply),
        event(4, "step/end", {"turn": 1, "step": 1}),
        event(5, "turn/end", {"turn": 1, "reason": "completed"}),
    ]


# ── 什麼算輸入 ──────────────────────────────────────────────────────────


def test_抽出使用者的提問():
    transcript = from_events(HEADER, one_turn("config 開著嗎", "沒有"))

    assert transcript.prompts == ("config 開著嗎",)
    assert transcript.turns[0].reply == "沒有"
    assert transcript.model == "gpt-4o"


def test_注入的_context_不算使用者輸入():
    """動態 prompt context 物化成 ``user/message``，走的是同一個事件型別。

    把它一起重送，等於自己編了一段對話——而且那段 context 下次會被重新產生一份，
    等於同樣的東西進去兩次。
    """
    events = one_turn()
    events.insert(3, user(99, "（目前檔案清單：a.py）", kind="runtime-context"))

    transcript = from_events(HEADER, events)

    assert transcript.prompts == ("幫我看看",)


def test_同一個_turn_裡的第二則輸入被記下來但不重送():
    """steering 的意義綁在時機上，重跑的模型未必走到同一步，硬送會製造假對話。"""
    events = one_turn()
    events.insert(4, user(98, "等等，先看另一個檔"))

    turn = from_events(HEADER, events).turns[0]

    assert turn.prompt == "幫我看看"
    assert turn.extra_inputs == 1


def test_被壓縮遮蔽掉的提問不會復活():
    """log 是 append-only，壓縮用一筆 replace 蓋住舊的一段。

    重跑要的是「當時模型看得到的輸入」，被遮蔽的必須拿掉。
    """
    events = one_turn("原本的提問")
    events += [
        event(6, "turn/start", {"turn": 2}),
        event(7, "step/start", {"turn": 2, "step": 1}),
        # 壓縮：一筆 replace 蓋掉 turn 1 的提問與回覆
        event(
            8,
            "user/message",
            {
                "role": "user",
                "id": "sum",
                "content": [{"type": "text", "text": "（前面的摘要）"}],
                "source": {"kind": "user"},
            },
            surface_op=ReplaceOp(start=2, end=3),
        ),
        event(9, "turn/end", {"turn": 2, "reason": "completed"}),
    ]

    assert from_events(HEADER, events).prompts == ("（前面的摘要）",)


def test_沒有提問的_turn_不會變成一個空輸入():
    events = [
        event(0, "turn/start", {"turn": 1}),
        event(1, "turn/end", {"turn": 1, "reason": "blocked"}),
    ]

    assert from_events(HEADER, events).turns == ()


def test_停在一半的_turn_照樣收下來():
    """崩潰的 log 沒有 turn/end。它的輸入一樣可以重跑。"""
    events = one_turn()[:4]

    turns = from_events(HEADER, events).turns

    assert turns[0].prompt == "幫我看看"
    assert turns[0].end_reason == "interrupted"


# ── 工具呼叫 ────────────────────────────────────────────────────────────


def test_把_call_跟_result_配起來():
    events = one_turn()
    events.insert(
        4,
        event(
            90,
            "tool/call",
            {"turn": 1, "step": 1, "call_id": "c1", "name": "read", "arguments": '{"path":"a.py"}'},
        ),
    )
    events.insert(
        5,
        event(
            91,
            "tool/result",
            {
                "turn": 1,
                "step": 1,
                "call_id": "c1",
                "content": [{"type": "text", "text": "檔案內容"}],
                "is_error": False,
            },
            surface_op="append",
        ),
    )

    call = from_events(HEADER, events).calls[0]

    assert call.name == "read"
    assert call.arguments == {"path": "a.py"}
    assert call.content[0].text == "檔案內容"
    assert call.is_error is False


def test_參數的鍵順序不影響配對():
    """模型兩次產生的欄位順序不保證一樣，用原始字串比會把相同的呼叫算成不同的。"""
    assert canonical({"a": 1, "b": 2}) == canonical({"b": 2, "a": 1})


def test_壞掉的參數_JSON_原樣留著():
    """模型吐了壞 JSON 也是一筆真實紀錄，字串對字串比一樣有意義。"""
    events = one_turn()
    events.insert(
        4,
        event(90, "tool/call", {"call_id": "c1", "name": "read", "arguments": "{壞掉的"}),
    )
    events.insert(
        5,
        event(91, "tool/result", {"call_id": "c1", "content": [], "is_error": True}, surface_op="append"),
    )

    assert from_events(HEADER, events).calls[0].arguments == "{壞掉的"


# ── JSONL ───────────────────────────────────────────────────────────────


def test_讀得回匯出的格式():
    lines = [json.dumps({"kind": "header", "id": "s1", "version": 0, "created_at": 1, "cwd": "/w"})]
    lines += [
        json.dumps({"kind": "event", "seq": e.seq, "type": e.type, "time": e.time, "data": e.data})
        for e in one_turn("問題", "答案")
    ]

    transcript = from_jsonl(lines)

    assert transcript.id == "s1"
    assert transcript.prompts == ("問題",)


def test_沒有_header_就拒絕():
    with pytest.raises(TranscriptError, match="header"):
        from_jsonl([json.dumps({"kind": "event", "seq": 0, "type": "turn/start", "data": {}})])


def test_不認得的_kind_大聲失敗():
    """靜默跳過等於重跑了一份殘缺的輸入，而且會在比對階段變成看不懂的差異。"""
    with pytest.raises(TranscriptError, match="kind"):
        from_jsonl(
            [
                json.dumps({"kind": "header", "id": "s1"}),
                json.dumps({"kind": "檔案", "path": "x"}),
            ]
        )
