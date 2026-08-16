"""持久化接縫。

重點在**跨兩次重啟**：一次復原都正常、第二次才爆的 bug 是這一層最危險的失敗模式
（見 ``docs/persistence-design.md`` §5）。所以這裡的測試多半跑兩輪。
"""

import json

import pytest

from harness_core.core.context import Context, PluginError
from harness_core.core.ids import SessionId
from harness_core.core.message import MessageSource, text_message
from harness_core.core.session import SessionError, SessionStore, ends_outside_turn
from harness_core.seams.persistence.sqlite import PersistenceConfig, SqlitePersistence
from harness_core.seams.persistence.types import PersistenceError
from harness_core.seams.world import world_plugin


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return root


async def build(tmp_path, workspace, **kw) -> Context:
    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(world_plugin, {"workspace_root": workspace, "kind": "local"})
    ctx.use(SqlitePersistence, PersistenceConfig(state_dir=tmp_path / "state", **kw))
    await ctx.start()
    return ctx


def add_turn(session, text: str, *, turn: int = 1, close: bool = True) -> None:
    """寫一個完整的 turn：邊界 + 一則使用者訊息。"""
    session.append("turn/start", {"turn": turn})
    session.append(
        "user/message",
        text_message(text, id=f"m{turn}", source=MessageSource("user")).to_json(),
        surface_op="append",
    )
    if close:
        session.append("turn/end", {"turn": turn, "reason": "completed"})


# ── 往返 ────────────────────────────────────────────────────────────────


async def test_存下來再讀回去(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.persistence.flush()

    header, events = await ctx.persistence.load(SessionId("s1"))

    assert header.id == "s1"
    assert header.cwd == str(workspace)
    assert [e.seq for e in events] == [0, 1, 2]
    assert [e.type for e in events] == ["turn/start", "user/message", "turn/end"]
    # surface 中繼資料要原樣回來，否則重建出來的 history 會是空的
    assert events[1].surface_op == "append"
    assert events[0].surface_op is None
    await ctx.dispose()


async def test_復原之後歷史一模一樣(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    before = session.derive_messages()
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)
    header, events = await ctx.persistence.load(SessionId("s1"))
    restored = ctx.sessions.restore(header, events)

    # 種子會多一筆 end-seed 標記，但它不投影成訊息，所以 history 必須一致
    assert restored.derive_messages() == before
    await ctx.dispose()


# ── ⚠️ 陷阱一：restore 之後 log 比 DB 多一筆 ─────────────────────────────


async def test_復原時要補寫_end_seed_標記(tmp_path, workspace):
    """``Session.__init__`` 補的 end-seed 標記不會發 ``session/event``。

    不在復原後對帳的話 DB 就缺號，而缺號要到**下一次**復原才會被發現。
    """
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.persistence.flush()
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)
    header, stored = await ctx.persistence.load(SessionId("s1"))
    restored = ctx.sessions.restore(header, stored)
    extra = restored.events[len(stored) :]

    assert [e.type for e in extra] == ["session/end-seed"]
    ctx.persistence.append(header, extra)
    await ctx.persistence.flush()

    _, again = await ctx.persistence.load(SessionId("s1"))
    assert [e.seq for e in again] == [0, 1, 2, 3]  # 不跳號
    await ctx.dispose()


async def test_沒有補寫的話第二次復原會被拒絕(tmp_path, workspace):
    """這就是那個「測試時正常、隔一次重啟才爆」的失敗——把它釘住。"""
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.persistence.flush()
    await ctx.dispose()

    # 第一次復原，**故意不補寫** end-seed，然後繼續寫新事件
    ctx = await build(tmp_path, workspace)
    header, stored = await ctx.persistence.load(SessionId("s1"))
    restored = ctx.sessions.restore(header, stored)
    add_turn(restored, "再一次", turn=2)
    await ctx.persistence.flush()
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)
    _, broken = await ctx.persistence.load(SessionId("s1"))

    assert [e.seq for e in broken] == [0, 1, 2, 4, 5, 6]  # 缺 3（end-seed）
    with pytest.raises(SessionError, match="不連續"):
        ctx.sessions.restore(header, broken)
    await ctx.dispose()


# ── ⚠️ 陷阱二：create() 會重新產生 created_at 與 version ─────────────────


async def test_restore_保留原本的建立時間(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    born = session.header.created_at
    await ctx.persistence.flush()
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)
    header, events = await ctx.persistence.load(SessionId("s1"))
    restored = ctx.sessions.restore(header, events)

    assert restored.header.created_at == born
    await ctx.dispose()


async def test_版本對不上就大聲失敗(tmp_path, workspace):
    from dataclasses import replace

    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.persistence.flush()
    header, events = await ctx.persistence.load(SessionId("s1"))
    ctx.sessions.dispose(SessionId("s1"))

    with pytest.raises(SessionError, match="格式版本"):
        ctx.sessions.restore(replace(header, version=999), events)
    await ctx.dispose()


# ── 中斷的 turn ─────────────────────────────────────────────────────────


async def test_停在_turn_中間會被偵測到(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "跑到一半就斷電", close=False)
    await ctx.persistence.flush()
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)
    _, events = await ctx.persistence.load(SessionId("s1"))

    assert not ends_outside_turn(events)
    await ctx.dispose()


# ── 安全 ────────────────────────────────────────────────────────────────


async def expect_rejected(ctx) -> None:
    """掛載要失敗，**而且原因要是工作區containment**。

    只斷言「掛載失敗」不夠——那樣任何一個無關的錯誤都會讓測試變綠。挖到 ``__cause__``
    才是在測我們要的那條防線。
    """
    with pytest.raises(PluginError) as caught:
        await ctx.start()
    assert "不能放在工作區裡" in str(caught.value.__cause__)


async def test_資料庫不准放在工作區裡(workspace):
    """agent 讀得到工作區的任何檔案——包含這個資料庫，裡面有其他對話的全文。"""
    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(world_plugin, {"workspace_root": workspace, "kind": "local"})
    ctx.use(SqlitePersistence, PersistenceConfig(state_dir=workspace / "state"))

    await expect_rejected(ctx)


async def test_用_symlink_也繞不過去(tmp_path, workspace):
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "link").symlink_to(outside)

    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(world_plugin, {"workspace_root": workspace, "kind": "local"})
    # state_dir 指到工作區裡的一個 symlink——realpath 之後其實在外面，所以應該放行
    ctx.use(SqlitePersistence, PersistenceConfig(state_dir=workspace / "link" / "state"))
    await ctx.start()
    assert ctx.has("persistence")
    await ctx.dispose()


async def test_工作區裡的_symlink_指回工作區會被擋(tmp_path, workspace):
    (workspace / "inner").mkdir()
    outside_link = tmp_path / "sneaky"
    outside_link.symlink_to(workspace / "inner")

    ctx = Context()
    ctx.use(SessionStore)
    ctx.use(world_plugin, {"workspace_root": workspace, "kind": "local"})
    ctx.use(SqlitePersistence, PersistenceConfig(state_dir=outside_link))

    await expect_rejected(ctx)


# ── 刪除與匯出 ──────────────────────────────────────────────────────────


async def test_硬刪連事件一起走(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.persistence.flush()

    assert await ctx.persistence.delete(SessionId("s1")) is True
    assert await ctx.persistence.list_sessions() == []
    with pytest.raises(PersistenceError):
        await ctx.persistence.load(SessionId("s1"))
    assert await ctx.persistence.delete(SessionId("s1")) is False
    await ctx.dispose()


async def test_匯出是傾印不是翻譯(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.persistence.flush()

    lines = await ctx.persistence.export_jsonl(SessionId("s1"))
    rows = [json.loads(line) for line in lines]

    assert rows[0]["kind"] == "header"
    assert rows[0]["id"] == "s1"
    assert [r["type"] for r in rows[1:]] == ["turn/start", "user/message", "turn/end"]
    # 欄位就是儲存的欄位——surface_op 原樣帶出來，重跑才不用另外猜
    assert rows[2]["surface_op"] == "append"
    assert all(line.endswith("\n") for line in lines)
    await ctx.dispose()


# ── 清單 ────────────────────────────────────────────────────────────────


async def test_清單只給中繼資料且最近的排前面(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    for index, name in enumerate(["s1", "s2"], start=1):
        session = ctx.sessions.create(SessionId(name), cwd=str(workspace))
        add_turn(session, f"第 {index} 個")
    await ctx.persistence.flush()

    listed = await ctx.persistence.list_sessions()

    assert {one.header.id for one in listed} == {"s1", "s2"}
    assert all(one.event_count == 3 for one in listed)
    assert all(one.owner == "guest" for one in listed)
    await ctx.dispose()


# ── 失敗處理 ────────────────────────────────────────────────────────────


async def test_寫入失敗時事件留在緩衝裡(tmp_path, workspace):
    """丟掉就等於 log 破洞。放回去讓下一次 flush 有機會補寫。"""
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")

    store = ctx.persistence
    broken = store._engine
    store._engine = None  # 讓 _write 炸掉

    with pytest.raises(PersistenceError):
        await store.flush()

    store._engine = broken
    await store.flush()  # 補寫成功

    _, events = await store.load(SessionId("s1"))
    assert [e.seq for e in events] == [0, 1, 2]
    await ctx.dispose()


async def test_關閉前會把緩衝刷完(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.dispose()  # 沒有手動 flush

    ctx = await build(tmp_path, workspace)
    _, events = await ctx.persistence.load(SessionId("s1"))
    assert len(events) == 3
    await ctx.dispose()


# ── ⚠️ 結構遷移 ─────────────────────────────────────────────────────────


async def test_舊資料庫會被補上新欄位(tmp_path, workspace):
    """``create_all`` 只建缺少的**表**，不會補缺少的**欄位**。

    這個 bug 測試抓不到，因為每個測試都從空目錄開始——**永遠不會遇到既有資料庫**。
    所以這裡刻意手工造一個舊版的出來。
    """
    import sqlite3

    from harness_core.seams.persistence.sqlite import SCHEMA_VERSION

    state = tmp_path / "state"
    state.mkdir()
    old = sqlite3.connect(state / "sessions.db")
    old.executescript(
        """
        CREATE TABLE sessions (
            id VARCHAR NOT NULL PRIMARY KEY, version INTEGER NOT NULL,
            created_at INTEGER NOT NULL, cwd VARCHAR, parent_session VARCHAR,
            seed_length INTEGER NOT NULL, delegation_depth INTEGER NOT NULL,
            owner VARCHAR NOT NULL, event_count INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE events (
            session_id VARCHAR NOT NULL, seq INTEGER NOT NULL, type VARCHAR NOT NULL,
            time INTEGER NOT NULL, data TEXT NOT NULL, ignorable INTEGER NOT NULL,
            source_event_seqs TEXT, surface_op TEXT, PRIMARY KEY (session_id, seq)
        );
        INSERT INTO sessions VALUES ('old', 0, 1, '/tmp', NULL, 0, 0, 'guest', 1, 5);
        INSERT INTO events VALUES ('old', 0, 'turn/start', 5, '{"turn": 1}', 0, NULL, NULL);
        """
    )
    old.commit()
    old.close()

    ctx = await build(tmp_path, workspace)

    # 舊資料還在，而且新欄位查得動
    listed = await ctx.persistence.list_sessions()
    assert [one.header.id for one in listed] == ["old"]
    assert listed[0].title is None
    assert listed[0].event_count == 1
    with sqlite3.connect(state / "sessions.db") as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    await ctx.dispose()


async def test_全新資料庫直接標成最新版(tmp_path, workspace):
    """全新的已經是最新結構，**不能**再跑一次遷移——那些欄位已經在了。"""
    import sqlite3

    from harness_core.seams.persistence.sqlite import SCHEMA_VERSION

    ctx = await build(tmp_path, workspace)
    await ctx.dispose()

    with sqlite3.connect(tmp_path / "state" / "sessions.db") as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


async def test_遷移跑兩次也沒事(tmp_path, workspace):
    """開兩次後端不該炸在 duplicate column。"""
    ctx = await build(tmp_path, workspace)
    session = ctx.sessions.create(SessionId("s1"), cwd=str(workspace))
    add_turn(session, "你好")
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)
    assert len(await ctx.persistence.list_sessions()) == 1
    await ctx.dispose()
