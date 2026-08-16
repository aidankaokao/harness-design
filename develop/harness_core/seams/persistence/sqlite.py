"""[Service Provider] 用 SQLAlchemy Core + SQLite 存 session log。

只用 Core，不用 ORM——這裡的資料是 append-only 的事件列，沒有物件圖可映射。

同步 API 包在 :func:`asyncio.to_thread` 裡。存取樣態是「turn 邊界批次刷」而不是高並行，
用非同步驅動（aiosqlite）只是多一個依賴，換不到東西。之後換 Postgres 只要換 URL 加
psycopg，SQL 不用動。

設計理由與兩個陷阱見 ``docs/persistence-design.md``。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    create_engine,
    delete as sql_delete,
    event as sa_event,
    insert,
    inspect,
    select,
)

from ...core.context import Context, Service
from ...core.ids import SessionId
from ...core.session import SESSION_FORMAT_VERSION, SessionHeader
from ...core.session.types import TITLE
from ...core.session.types import ReplaceOp, SessionEvent
from .types import PersistenceError, PersistenceProvider, SessionSummary

DEFAULT_STATE_DIR = Path.home() / ".harness" / "state"

SCHEMA_VERSION = 2
"""資料庫結構的版本，存在 SQLite 內建的 ``PRAGMA user_version`` 裡。

⚠️ **改了 :data:`_sessions` / :data:`_events` 就要把這個數字 +1 並加一條遷移。**
``create_all`` 只建「缺少的表」，**不會補「缺少的欄位」**——沒有遷移的話，既有使用者
的資料庫會在下一次查詢時炸掉，而測試抓不到，因為測試永遠從空目錄開始。

版本歷史：
1. 初版
2. ``sessions.title``（自動命名）
"""

_metadata = MetaData()

_sessions = Table(
    "sessions",
    _metadata,
    Column("id", String, primary_key=True),
    Column("version", Integer, nullable=False),
    Column("created_at", Integer, nullable=False),
    Column("cwd", String),
    Column("parent_session", String),
    Column("seed_length", Integer, nullable=False, default=0),
    Column("delegation_depth", Integer, nullable=False, default=0),
    # 現在一律 'guest'。欄位先放進去，之後接帳號不必對著有資料的表做遷移。
    Column("owner", String, nullable=False, default="guest"),
    Column("title", String),
    Column("event_count", Integer, nullable=False, default=0),
    Column("updated_at", Integer, nullable=False, default=0),
)

_events = Table(
    "events",
    _metadata,
    Column("session_id", String, nullable=False),
    Column("seq", Integer, nullable=False),
    Column("type", String, nullable=False),
    Column("time", Integer, nullable=False),
    Column("data", Text, nullable=False),
    Column("ignorable", Integer, nullable=False, default=0),
    Column("source_event_seqs", Text),
    Column("surface_op", Text),
    # 讓資料庫自己守住「不可跳號、不可重複」，不必信任應用層。
    PrimaryKeyConstraint("session_id", "seq"),
)


@dataclass(frozen=True, slots=True)
class PersistenceConfig:
    """部署可調的持久化設定。"""

    url: str | None = None
    """SQLAlchemy URL；省略則用 ``state_dir`` 底下的 sessions.db。"""
    state_dir: Path | None = None
    owner: str = "guest"
    """還沒有帳號機制，所有 session 都掛在這個名字下。"""


class SqlitePersistence(Service, PersistenceProvider):
    """``ctx.persistence`` 的 SQLite 實作。

    寫入是訂閱者（``session/event`` → 緩衝，``session/flush`` → 落盤），讀取是服務呼叫。
    同一個物件兼任兩者。
    """

    name = "persistence"
    # world 不是為了存取檔案，是為了**檢查資料庫不在工作區裡**（見 start）。
    inject = ("world",)

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._settings = _coerce(config)
        self._engine: Any = None
        self._pending: dict[SessionId, list[SessionEvent]] = {}
        self._headers: dict[SessionId, SessionHeader] = {}
        self._lock = asyncio.Lock()

    # ── 生命週期 ────────────────────────────────────────────────────────

    async def start(self) -> None:
        url = self._resolve_url()
        self._engine = create_engine(url)

        @sa_event.listens_for(self._engine, "connect")
        def _pragmas(dbapi_connection: Any, _record: Any) -> None:
            cursor = dbapi_connection.cursor()
            # WAL：讓 CLI 與網頁同時開著時讀寫不互相擋。
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        await asyncio.to_thread(_prepare_schema, self._engine)

        self.ctx.on("session/event", self._on_event)
        self.ctx.on("session/flush", self._on_flush)

    async def stop(self) -> None:
        # 先刷再關。反過來就是「乾淨關機反而掉資料」。
        try:
            await self.flush()
        finally:
            if self._engine is not None:
                await asyncio.to_thread(self._engine.dispose)
                self._engine = None

    def _resolve_url(self) -> str:
        if self._settings.url:
            return self._settings.url
        directory = self._settings.state_dir or DEFAULT_STATE_DIR
        directory.mkdir(parents=True, exist_ok=True)
        path = (directory / "sessions.db").resolve()
        self._reject_inside_workspace(path)
        return f"sqlite:///{path}"

    def _reject_inside_workspace(self, path: Path) -> None:
        """資料庫**不能**放在工作區裡——agent 會把它當普通檔案讀走。

        判斷邏輯在 ``ExecutionWorld.assert_outside``，金鑰保管庫共用同一條。
        """
        self.ctx.world.assert_outside(path, "session 資料庫")

    # ── 寫入 ────────────────────────────────────────────────────────────

    def _on_event(self, session: Any, event: SessionEvent) -> None:
        self.append(session.header, [event])

    async def _on_flush(self, session: Any) -> None:
        await self.flush(session.id)

    def append(self, header: SessionHeader, events: Sequence[SessionEvent]) -> None:
        if not events:
            return
        self._headers[header.id] = header
        self._pending.setdefault(header.id, []).extend(events)

    async def flush(self, session_id: SessionId | None = None) -> None:
        async with self._lock:
            if session_id is None:
                batch = {sid: rows for sid, rows in self._pending.items() if rows}
                self._pending = {}
            else:
                rows = self._pending.pop(session_id, None)
                batch = {session_id: rows} if rows else {}
            if not batch:
                return
            headers = {sid: self._headers[sid] for sid in batch}
            try:
                await asyncio.to_thread(self._write, headers, batch)
            except Exception as error:
                # **把批次放回緩衝的最前面。** 丟掉就等於 log 破洞，而不變式 #1 要求
                # 進了模型請求的東西必須能重建。放回去讓下一次 flush 有機會補寫。
                for sid, rows in batch.items():
                    self._pending[sid] = rows + self._pending.get(sid, [])
                raise PersistenceError(f"寫入 session log 失敗：{error}") from error

    def _write(
        self,
        headers: dict[SessionId, SessionHeader],
        batch: dict[SessionId, list[SessionEvent]],
    ) -> None:
        with self._engine.begin() as conn:
            for sid, rows in batch.items():
                header = headers[sid]
                latest = rows[-1]
                exists = conn.execute(
                    select(_sessions.c.id).where(_sessions.c.id == str(sid))
                ).first()
                values: dict[str, Any] = {
                    "event_count": latest.seq + 1,
                    "updated_at": latest.time,
                }
                # 這一批裡有改名就順手更新快取欄位。只看這一批，不重掃整份 log。
                for one in reversed(rows):
                    if one.type == TITLE and isinstance(one.data, dict):
                        values["title"] = one.data.get("title")
                        break
                if exists is None:
                    conn.execute(
                        insert(_sessions).values(
                            **_header_row(header, self._settings.owner), **values
                        )
                    )
                else:
                    conn.execute(
                        _sessions.update()
                        .where(_sessions.c.id == str(sid))
                        .values(**values)
                    )
                conn.execute(
                    insert(_events),
                    [_event_row(sid, one) for one in rows],
                )

    # ── 讀取 ────────────────────────────────────────────────────────────

    async def list_sessions(self, owner: str | None = None) -> list[SessionSummary]:
        return await asyncio.to_thread(self._list_sessions, owner)

    def _list_sessions(self, owner: str | None) -> list[SessionSummary]:
        query = select(_sessions).order_by(_sessions.c.updated_at.desc())
        if owner is not None:
            query = query.where(_sessions.c.owner == owner)
        with self._engine.connect() as conn:
            return [_summary(row._mapping) for row in conn.execute(query)]

    async def load(
        self, session_id: SessionId
    ) -> tuple[SessionHeader, list[SessionEvent]]:
        return await asyncio.to_thread(self._load, session_id)

    def _load(self, session_id: SessionId) -> tuple[SessionHeader, list[SessionEvent]]:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(_sessions).where(_sessions.c.id == str(session_id))
            ).first()
            if row is None:
                raise PersistenceError(f"持久層沒有 session '{session_id}'")
            events = [
                _decode_event(one._mapping)
                for one in conn.execute(
                    select(_events)
                    .where(_events.c.session_id == str(session_id))
                    .order_by(_events.c.seq)
                )
            ]
        return _header(row._mapping), events

    async def delete(self, session_id: SessionId) -> bool:
        async with self._lock:
            self._pending.pop(session_id, None)
            self._headers.pop(session_id, None)
        return await asyncio.to_thread(self._delete, session_id)

    def _delete(self, session_id: SessionId) -> bool:
        with self._engine.begin() as conn:
            # 事件先刪：反過來的話中途失敗會留下一堆沒有主人的事件。
            conn.execute(sql_delete(_events).where(_events.c.session_id == str(session_id)))
            result = conn.execute(
                sql_delete(_sessions).where(_sessions.c.id == str(session_id))
            )
        return result.rowcount > 0

    # ── 匯出 ────────────────────────────────────────────────────────────

    async def export_jsonl(self, session_id: SessionId) -> list[str]:
        header, events = await self.load(session_id)
        lines = [json.dumps({"kind": "header", **_header_json(header)}, ensure_ascii=False)]
        lines.extend(
            json.dumps({"kind": "event", **_event_json(one)}, ensure_ascii=False)
            for one in events
        )
        return [line + "\n" for line in lines]


# ── 結構與遷移 ──────────────────────────────────────────────────────────


def _prepare_schema(engine: Any) -> None:
    """把資料庫帶到目前的結構。

    分兩種情況，因為它們要做的事**相反**：

    * **全新的資料庫** —— ``create_all`` 直接建出最新結構，然後把版本標成最新。
      不能再跑一次遷移，那些欄位已經在了。
    * **既有的資料庫** —— 表已經存在，``create_all`` 什麼都不做（它只補缺少的**表**），
      所以要靠遷移把缺少的**欄位**補上。

    分辨方法是**先看表在不在**，不能只看 ``user_version``——第一版沒有寫版本號，
    所以既有資料庫跟全新資料庫的 ``user_version`` 都是 0。
    """
    with engine.connect() as conn:
        existed = bool(inspect(engine).has_table("sessions"))
        version = conn.exec_driver_sql("PRAGMA user_version").scalar() or 0

    _metadata.create_all(engine)

    with engine.begin() as conn:
        if not existed:
            conn.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return
        if version >= SCHEMA_VERSION:
            return
        for target in range(version + 1, SCHEMA_VERSION + 1):
            step = _MIGRATIONS.get(target)
            if step is not None:
                step(conn)
        conn.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _add_column(conn: Any, table: str, column: str, ddl: str) -> None:
    """加一個欄位；已經有了就跳過。

    **靠檢查而不是靠吞掉例外**做到冪等——吞例外會連真正的錯誤一起吞掉。需要它是因為
    第一版沒有版本號，有些資料庫可能已經有這個欄位卻仍標記著 0。
    """
    existing = {
        row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")
    }
    if column not in existing:
        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


_MIGRATIONS: dict[int, Any] = {
    2: lambda conn: _add_column(conn, "sessions", "title", "VARCHAR"),
}


# ── 編碼 / 解碼 ─────────────────────────────────────────────────────────


def _header_row(header: SessionHeader, owner: str) -> dict[str, Any]:
    return {
        "id": str(header.id),
        "version": header.version,
        "created_at": header.created_at,
        "cwd": header.cwd,
        "parent_session": (
            str(header.parent_session) if header.parent_session is not None else None
        ),
        "seed_length": header.seed_length,
        "delegation_depth": header.delegation_depth,
        "owner": owner,
    }


def _event_row(session_id: SessionId, one: SessionEvent) -> dict[str, Any]:
    return {
        "session_id": str(session_id),
        "seq": one.seq,
        "type": one.type,
        "time": one.time,
        "data": json.dumps(one.data, ensure_ascii=False),
        "ignorable": 1 if one.ignorable else 0,
        "source_event_seqs": (
            json.dumps(list(one.source_event_seqs))
            if one.source_event_seqs is not None
            else None
        ),
        "surface_op": _encode_surface_op(one.surface_op),
    }


def _encode_surface_op(op: Any) -> str | None:
    if op is None:
        return None
    if op == "append":
        return json.dumps("append")
    return json.dumps({"start": op.start, "end": op.end})


def _decode_surface_op(raw: str | None) -> Any:
    if raw is None:
        return None
    value = json.loads(raw)
    if value == "append":
        return "append"
    return ReplaceOp(start=value["start"], end=value["end"])


def _header(row: Any) -> SessionHeader:
    return SessionHeader(
        id=SessionId(row["id"]),
        version=row["version"],
        created_at=row["created_at"],
        cwd=row["cwd"],
        parent_session=(
            SessionId(row["parent_session"]) if row["parent_session"] else None
        ),
        seed_length=row["seed_length"],
        delegation_depth=row["delegation_depth"],
    )


def _summary(row: Any) -> SessionSummary:
    return SessionSummary(
        header=_header(row),
        event_count=row["event_count"],
        updated_at=row["updated_at"],
        owner=row["owner"],
        title=row["title"],
    )


def _decode_event(row: Any) -> SessionEvent:
    return SessionEvent(
        type=row["type"],
        seq=row["seq"],
        time=row["time"],
        data=json.loads(row["data"]),
        ignorable=bool(row["ignorable"]),
        source_event_seqs=(
            tuple(json.loads(row["source_event_seqs"]))
            if row["source_event_seqs"] is not None
            else None
        ),
        surface_op=_decode_surface_op(row["surface_op"]),
    )


def _header_json(header: SessionHeader) -> dict[str, Any]:
    return {
        "id": str(header.id),
        "version": header.version,
        "created_at": header.created_at,
        "cwd": header.cwd,
        "parent_session": (
            str(header.parent_session) if header.parent_session is not None else None
        ),
        "seed_length": header.seed_length,
        "delegation_depth": header.delegation_depth,
    }


def _event_json(one: SessionEvent) -> dict[str, Any]:
    row: dict[str, Any] = {
        "seq": one.seq,
        "type": one.type,
        "time": one.time,
        "data": one.data,
    }
    if one.ignorable:
        row["ignorable"] = True
    if one.source_event_seqs is not None:
        row["source_event_seqs"] = list(one.source_event_seqs)
    if one.surface_op is not None:
        row["surface_op"] = (
            "append"
            if one.surface_op == "append"
            else {"start": one.surface_op.start, "end": one.surface_op.end}
        )
    return row


def _coerce(config: Any) -> PersistenceConfig:
    if isinstance(config, PersistenceConfig):
        return config
    settings = config or {}
    state_dir = settings.get("state_dir")
    return PersistenceConfig(
        url=settings.get("url"),
        state_dir=Path(state_dir) if state_dir else None,
        owner=settings.get("owner", "guest"),
    )


__all__ = [
    "DEFAULT_STATE_DIR",
    "SCHEMA_VERSION",
    "PersistenceConfig",
    "SESSION_FORMAT_VERSION",
    "SqlitePersistence",
]
