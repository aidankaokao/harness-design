import pytest

from harness_core.core.context import Context
from harness_core.core.ids import CallId, SessionId
from harness_core.core.message import (
    AssistantMessage,
    MessageSource,
    TextBlock,
    ToolResultBlock,
    text_message,
)
from harness_core.core.session import (
    ReplaceOp,
    Session,
    SessionError,
    SessionHeader,
    SessionStore,
    SurfaceError,
    ends_outside_turn,
)


def new_session(id: str = "s1") -> Session:
    return Session(SessionHeader(id=SessionId(id)))


def add_user(session: Session, text: str, *, mid: str, source=None) -> int:
    message = text_message(text, id=mid, source=source or MessageSource("user"))
    return session.append("user/message", message.to_json(), surface_op="append").seq


def add_assistant(session: Session, text: str, *, turn=1, step=1) -> int:
    message = AssistantMessage(
        content=(TextBlock(text=text),), provider="deepseek", model="v4"
    )
    return session.append(
        "assistant/message",
        {"turn": turn, "step": step, "message": message.to_json()},
        surface_op="append",
    ).seq


# ── append 的契約 ───────────────────────────────────────────────────────


def test_seq_連續且等於_log_長度():
    session = new_session()

    a = session.append("turn/start", {"turn": 1})
    b = session.append("step/start", {"turn": 1, "step": 1})

    assert (a.seq, b.seq) == (0, 1)
    assert session.seq == 2


def test_未註冊的事件型別大聲失敗():
    session = new_session()

    with pytest.raises(SessionError) as exc:
        session.append("我自己發明的", {})

    assert "未註冊" in str(exc.value)


def test_資料在寫入點就驗證():
    session = new_session()

    with pytest.raises(Exception):
        session.append("turn/start", {"bad": {1, 2}})

    # 壞事件不可以進 log
    assert session.seq == 0


def test_append_後改呼叫端的資料不影響_log():
    session = new_session()
    data = {"turn": 1, "items": [{"n": 1}]}

    event = session.append("todo/write", data)
    data["items"][0]["n"] = 999

    assert event.data["items"][0]["n"] == 1
    assert session.events[0].data["items"][0]["n"] == 1


def test_surface_事件必須宣告_surface_op():
    session = new_session()

    with pytest.raises(SessionError) as exc:
        session.append("user/message", text_message("嗨", id="m1").to_json())

    assert "surface_op" in str(exc.value)


def test_非_surface_事件不可帶_surface_op():
    session = new_session()

    with pytest.raises(SessionError):
        session.append("turn/start", {"turn": 1}, surface_op="append")


def test_source_event_seqs_必須指向更早的事件():
    session = new_session()

    with pytest.raises(SessionError):
        session.append(
            "user/message",
            text_message("嗨", id="m1").to_json(),
            surface_op="append",
            source_event_seqs=[99],
        )


# ── surface ─────────────────────────────────────────────────────────────


def test_只有三種事件進_surface():
    session = new_session()
    session.append("turn/start", {"turn": 1})
    add_user(session, "讀 config.py", mid="m1")
    session.append("assistant/chunk", {"turn": 1, "step": 1, "chunk": {"t": "我"}})
    add_assistant(session, "好")
    session.append("turn/end", {"turn": 1, "reason": "completed"})

    assert session.surface.nodes == (1, 3)
    assert len(session.events) == 5


def test_chunk_不進推導出的_history():
    session = new_session()
    add_user(session, "嗨", mid="m1")
    session.append("assistant/chunk", {"turn": 1, "step": 1, "chunk": {"t": "好"}})
    add_assistant(session, "好")

    messages = session.derive_messages()

    # chunk 已經被組裝成 assistant/message，再進去會重複
    assert [m.text for m in messages] == ["嗨", "好"]


def test_空內容的_assistant_訊息不進_history():
    session = new_session()
    add_user(session, "嗨", mid="m1")
    empty = AssistantMessage(content=(), provider="deepseek", model="v4")
    session.append(
        "assistant/message",
        {"turn": 1, "step": 1, "message": empty.to_json(), "usage": {"output": 0}},
        surface_op="append",
        source_event_seqs=[],
    )

    messages = session.derive_messages()

    # 記錄它是為了帳務與路由；送給模型則沒有意義
    assert [m.text for m in messages] == ["嗨"]
    assert session.events[1].data["usage"] == {"output": 0}


def test_工具結果投影成帶_tool_result_區塊的_user_訊息():
    session = new_session()
    session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "call_id": "c1",
            "content": [{"type": "text", "text": "檔案內容"}],
            "is_error": False,
        },
        surface_op="append",
    )

    (message,) = session.derive_messages()

    assert message.role == "user"
    assert message.source.kind == "tool-result"
    (block,) = message.content
    assert isinstance(block, ToolResultBlock)
    assert block.call_id == CallId("c1")


# ── 壓縮：replace ───────────────────────────────────────────────────────


def test_replace_遮蔽範圍但不刪原文():
    session = new_session()
    a = add_user(session, "第一則", mid="m1")
    b = add_assistant(session, "回覆一")
    c = add_user(session, "第二則", mid="m2")
    add_assistant(session, "回覆二")

    summary = text_message("先前對話摘要", id="sum", source=MessageSource("compaction"))
    session.append(
        "user/message",
        summary.to_json(),
        surface_op=ReplaceOp(start=a, end=c),
        source_event_seqs=[a, b, c],
    )

    # 模型讀 surface：看到摘要
    assert [m.text for m in session.derive_messages()] == ["先前對話摘要", "回覆二"]
    # 人讀逐字稿：完整原文都還在
    assert len(session.events) == 5
    assert session.transcript()[0].data["content"][0]["text"] == "第一則"


def test_replace_必須列出所有被遮蔽的節點():
    session = new_session()
    a = add_user(session, "第一則", mid="m1")
    b = add_assistant(session, "回覆一")

    with pytest.raises(SurfaceError) as exc:
        session.append(
            "user/message",
            text_message("摘要", id="sum").to_json(),
            surface_op=ReplaceOp(start=a, end=b),
            source_event_seqs=[a],  # 漏掉 b
        )

    assert str(b) in str(exc.value)


def test_replace_的範圍必須在_surface_上():
    session = new_session()
    boundary = session.append("turn/start", {"turn": 1}).seq  # 事件存在，但不是 surface
    message = add_user(session, "第一則", mid="m1")

    with pytest.raises(SurfaceError) as exc:
        session.append(
            "user/message",
            text_message("摘要", id="sum").to_json(),
            surface_op=ReplaceOp(start=boundary, end=message),
            source_event_seqs=[boundary, message],
        )

    assert "surface" in str(exc.value)


def test_replace_拒絕引用不存在的事件():
    session = new_session()
    add_user(session, "第一則", mid="m1")

    with pytest.raises(SessionError) as exc:
        session.append(
            "user/message",
            text_message("摘要", id="sum").to_json(),
            surface_op=ReplaceOp(start=0, end=99),
            source_event_seqs=[0, 99],
        )

    assert "99" in str(exc.value)


def test_replace_後_generation_遞增():
    session = new_session()
    a = add_user(session, "第一則", mid="m1")
    assert session.surface.replace_generation == 0

    session.append(
        "user/message",
        text_message("摘要", id="sum").to_json(),
        surface_op=ReplaceOp(start=a, end=a),
        source_event_seqs=[a],
    )

    # 增量消費者靠它區分「單純長尾巴」與「歷史被改寫」
    assert session.surface.replace_generation == 1


def test_replace_後推導出的_history_會重建():
    session = new_session()
    a = add_user(session, "原文", mid="m1")
    assert [m.text for m in session.derive_messages()] == ["原文"]

    session.append(
        "user/message",
        text_message("摘要", id="sum").to_json(),
        surface_op=ReplaceOp(start=a, end=a),
        source_event_seqs=[a],
    )

    assert [m.text for m in session.derive_messages()] == ["摘要"]


def test_推導有快取但每次回傳新的_list():
    session = new_session()
    add_user(session, "嗨", mid="m1")

    first = session.derive_messages()
    second = session.derive_messages()

    assert first == second
    assert first is not second
    assert first[0] is second[0]  # 訊息物件是共用且 frozen 的


# ── 種子與 end-seed ─────────────────────────────────────────────────────


def test_種子會標記_end_seed_邊界():
    source = new_session()
    source.append("turn/start", {"turn": 1})
    source.append("turn/end", {"turn": 1, "reason": "completed"})

    child = Session(SessionHeader(id=SessionId("child")), seed=source.events)

    assert child.first_live_seq == 2
    assert child.events[2].type == "session/end-seed"


def test_已標記的種子不再補標記():
    source = new_session()
    source.append("turn/start", {"turn": 1})
    source.append("turn/end", {"turn": 1, "reason": "completed"})
    first = Session(SessionHeader(id=SessionId("c1")), seed=source.events)

    second = Session(SessionHeader(id=SessionId("c2")), seed=first.events)

    # 每次打開一個沒動過的 session 都補一筆，log 會無限長大
    assert len(second.events) == len(first.events)


def test_種子的_seq_必須連續():
    source = new_session()
    source.append("turn/start", {"turn": 1})
    source.append("turn/end", {"turn": 1, "reason": "completed"})
    broken = (source.events[0], source.events[0])

    with pytest.raises(SessionError):
        Session(SessionHeader(id=SessionId("bad")), seed=broken)


def test_種子的_surface_會被重播():
    source = new_session()
    source.append("turn/start", {"turn": 1})
    add_user(source, "嗨", mid="m1")
    source.append("turn/end", {"turn": 1, "reason": "completed"})

    child = Session(SessionHeader(id=SessionId("child")), seed=source.events)

    assert [m.text for m in child.derive_messages()] == ["嗨"]


# ── fork ────────────────────────────────────────────────────────────────


def test_ends_outside_turn():
    session = new_session()
    session.append("turn/start", {"turn": 1})
    assert not ends_outside_turn(session.events)

    session.append("turn/end", {"turn": 1, "reason": "completed"})
    assert ends_outside_turn(session.events)


async def compose() -> Context:
    ctx = Context()
    ctx.use(SessionStore)
    await ctx.start()
    return ctx


async def test_fork_取前綴並記錄血緣():
    ctx = await compose()
    parent = ctx.sessions.create(SessionId("p"), cwd="/tmp/work")
    parent.append("turn/start", {"turn": 1})
    add_user(parent, "第一輪", mid="m1")
    boundary = parent.append("turn/end", {"turn": 1, "reason": "completed"}).seq
    parent.append("turn/start", {"turn": 2})
    add_user(parent, "第二輪", mid="m2")

    child = ctx.sessions.fork(parent, boundary)

    assert [m.text for m in child.derive_messages()] == ["第一輪"]
    assert child.header.parent_session == SessionId("p")
    assert child.header.seed_length == boundary + 1
    assert child.header.cwd == "/tmp/work"


async def test_fork_拒絕落在未關閉的_turn_內():
    ctx = await compose()
    parent = ctx.sessions.create(SessionId("p"))
    parent.append("turn/start", {"turn": 1})
    add_user(parent, "進行中", mid="m1")

    with pytest.raises(SessionError) as exc:
        ctx.sessions.fork(parent)

    # 不靜默裁切——呼叫端該明確知道自己要切在哪
    assert "turn" in str(exc.value)


async def test_fork_的子_session_與父獨立():
    ctx = await compose()
    parent = ctx.sessions.create(SessionId("p"))
    parent.append("turn/start", {"turn": 1})
    parent.append("turn/end", {"turn": 1, "reason": "completed"})

    child = ctx.sessions.fork(parent)
    add_user(child, "只有子的", mid="m1")

    assert len(parent.events) == 2


# ── store ───────────────────────────────────────────────────────────────


async def test_store_發布事件():
    ctx = await compose()
    seen = []
    ctx.on("session/event", lambda s, e: seen.append(e.type))
    session = ctx.sessions.create(SessionId("s"))

    session.append("turn/start", {"turn": 1})

    assert seen == ["turn/start"]


async def test_建構種子時不發布():
    ctx = await compose()
    source = ctx.sessions.create(SessionId("src"))
    source.append("turn/start", {"turn": 1})
    source.append("turn/end", {"turn": 1, "reason": "completed"})

    seen = []
    ctx.on("session/event", lambda s, e: seen.append(e.type))
    ctx.sessions.fork(source, child_id=SessionId("child"))

    # 種子事件透過建構進來，從來沒有 publish 過
    assert seen == []


async def test_store_拒絕重複的_id():
    ctx = await compose()
    ctx.sessions.create(SessionId("dup"))

    with pytest.raises(SessionError):
        ctx.sessions.create(SessionId("dup"))


async def test_store_要求絕對路徑的_cwd():
    ctx = await compose()

    with pytest.raises(SessionError):
        ctx.sessions.create(SessionId("s"), cwd="relative/path")


async def test_dispose_移除並通知():
    ctx = await compose()
    seen = []
    ctx.on("session/disposed", lambda s: seen.append(s.id))
    ctx.sessions.create(SessionId("s"))

    ctx.sessions.dispose(SessionId("s"))

    assert seen == [SessionId("s")]
    assert ctx.sessions.get(SessionId("s")) is None


async def test_flush_回報有沒有持久層():
    ctx = await compose()
    session = ctx.sessions.create(SessionId("s"))

    assert await ctx.sessions.flush(session) is False

    ctx.on("session/flush", lambda s: None)

    assert await ctx.sessions.flush(session) is True
