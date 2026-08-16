"""FastAPI + SSE：把事件流推給瀏覽器。

**它跟 CLI 是同一個位置的另一個訂閱者**——後端只吐 ``session/event`` 與 ``agent/*``，
誰要用自己訂閱。這就是「一個 core 餵多套 UI」。

重連不會掉東西：``?after=<seq>`` 先補送歷史再轉即時，而且**先訂閱再補送**，中間新
產生的事件靠 seq 去重。順序反過來就會漏掉那個空隙裡的事件。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse

from ..core.agent import CancelCause
from ..core.context import Context
from ..core.ids import SessionId
from ..core.message import text_message
from ..core.tools.types import ToolResultProjection
from ..seams.approval.web import PendingApproval, WebApproval
from ..seams.llm.probe import probe
from ..plugins.assistant import AssistantError, facts_of, help_text
from ..seams.datasource.influx import (
    InfluxSource,
    InfluxSourceConfig,
    check_url as influx_url,
)
from ..seams.datasource.mongo import (
    MongoSource,
    MongoSourceConfig,
    check_dsn as mongo_dsn,
)
from ..seams.datasource.mssql import (
    MssqlSource,
    MssqlSourceConfig,
    check_dsn as mssql_dsn,
)
from ..seams.datasource.mysql import (
    MysqlSource,
    MysqlSourceConfig,
    check_dsn as mysql_dsn,
)
from ..seams.datasource.postgres import (
    PostgresSource,
    PostgresSourceConfig,
    check_dsn as postgres_dsn,
)
from ..seams.datasource.sqlite import SqliteSource, SqliteSourceConfig
from ..seams.datasource.types import DataSourceError
from ..seams.secrets.types import CredentialRef, SecretError
from ..seams.settings.types import DataSourceRecord, SettingsError
from ..seams.world import WorldError
from ..seams.settings.types import RouteRecord, SettingsError
from ..seams.persistence.types import PersistenceError
from .compose import compose, create_agent, resume_agent
from .config import DEFAULT_BASE_URLS, DEFAULT_KEY_ENVS, AppConfig
from .wire import (
    AssistantAsk,
    AssistantReply,
    DataSourceInfo,
    DataSourceInput,
    DataSourceProbe,
    SkillInfo,
    SkillProblemInfo,
    SkillToggle,
    AnswerApprovalRequest,
    AppInfo,
    ApprovalFrame,
    ApprovalResolvedFrame,
    CreateSessionRequest,
    CredentialIn,
    CredentialOut,
    ProbeRequest,
    ProbeResponse,
    RouteInfo,
    RouteInput,
    RoutePreset,
    SendMessageRequest,
    SessionEventFrame,
    SessionSummary,
    StatusFrame,
    view_to_json,
)

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 20.0
"""沒有事件時多久送一次 SSE 註解，避免中間的 proxy 把連線收掉。"""


class Harness:
    """組好的 harness，加上 HTTP 層需要的一點狀態。"""

    def __init__(self, ctx: Context, config: AppConfig) -> None:
        self.ctx = ctx
        self.config = config

    async def next_session_id(self) -> SessionId:
        """挑一個還沒被用過的 id。

        ⚠️ **不能用行程內的計數器。** 原本是 `self._counter += 1`，於是每次後端重啟就
        從 `web-1` 開始數——而 `web-1`、`web-2` 還躺在資料庫裡。症狀很奇怪：按「新對話」
        第一次說「web-1 已經存在」、第二次說「web-2 已經存在」，按到第三次才成功。

        對話是**存下來的東西**，命名它的依據就必須是**存下來的清單**，不是「這個行程
        開機以來按了幾次」。這跟不變式 #7（共享的 provider 不准持有 per-session 狀態）
        是同一件事：可以推導出來的東西就不要另外記一份。
        """
        taken = {str(agent.id) for agent in self.ctx.agents.list()}
        store = self.persistence
        if store is not None:
            taken |= {str(one.header.id) for one in await store.list_sessions()}
        # 從 1 往上找第一個空的。**不是 max+1**——刪掉 web-3 之後再開一個，
        # 補回 web-3 比跳到 web-4 更符合直覺，而且不會讓編號越長越大。
        number = 1
        while f"web-{number}" in taken:
            number += 1
        return SessionId(f"web-{number}")

    async def require_agent(self, session_id: str):
        """拿到活著的 agent；只存在持久層的話**先叫回來**。

        懶載入：開機不把每個對話的事件都灌進記憶體，第一次打開才 hydrate。
        """
        agent = self.ctx.agents.get(SessionId(session_id))
        if agent is not None:
            return agent
        agent = await resume_agent(self.ctx, self.config, session_id)
        if agent is None:
            raise HTTPException(status_code=404, detail=f"沒有 session '{session_id}'")
        return agent

    @property
    def approval(self) -> WebApproval | None:
        provider = self.ctx.approval if self.ctx.has("approval") else None
        return provider if isinstance(provider, WebApproval) else None

    @property
    def persistence(self):
        return self.ctx.persistence if self.ctx.has("persistence") else None


def built_ui() -> Path:
    """前端 build 出來的靜態檔在哪。

    **桌面版沒有 vite dev server**，所以那個視窗指過來的時候 `/` 必須有東西。開發時走
    vite（:5173）、桌面版與正式部署走這裡——同一個後端，差別只在有沒有 build 過。

    ⚠️ 打包之後路徑不一樣（PyInstaller 把資料檔解到別的地方），所以外面可以用
    ``HARNESS_UI_DIR`` 指定。**打包的細節不該滲進這個模組**——它只認一個環境變數。

    :returns: 靜態檔目錄。
    """
    override = os.environ.get("HARNESS_UI_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


def create_app(
    config: AppConfig, ctx: Context | None = None, ui_dir: Path | None = None
) -> FastAPI:
    """建立 ASGI 應用。

    :param config: 部署設定。
    :param ctx: 已組好的 context；省略則在 startup 時 ``compose()``。測試會注入一個
        掛了 replay provider 的 context。
    :param ui_dir: 靜態前端的目錄；省略用 :func:`built_ui`（沒 build 過就不掛）。
    :returns: FastAPI 應用。
    """
    state: dict[str, Harness] = {}

    async def lifespan(_app: FastAPI):
        root = ctx if ctx is not None else await compose(config)
        state["harness"] = Harness(root, config)
        try:
            yield
        finally:
            if ctx is None:
                await root.dispose()

    app = FastAPI(title="harness-core", lifespan=lifespan)

    def harness() -> Harness:
        return state["harness"]

    # ── 基本資訊 ────────────────────────────────────────────────────────

    @app.get("/api/info")
    async def info() -> AppInfo:
        h = harness()
        return AppInfo(
            workspace=str(h.config.workspace),
            provider=h.config.provider,
            model=h.config.model,
            permission_mode=h.config.permission_mode,
            tools=[schema.name for schema in h.ctx.tools.schemas()],
            routes=_routes_of(h),
            sandbox=h.ctx.sandbox.description if h.ctx.has("sandbox") else "",
        )

    # ── LLM 路由 ────────────────────────────────────────────────────────
    #
    # ⚠️ 這一整段只有一個方向會出現金鑰的值：**進來**。任何回應都只帶 CredentialOut，
    # 而那個型別裝不下一個金鑰。

    @app.get("/api/llm/presets")
    async def presets() -> list[RoutePreset]:
        return [
            RoutePreset(name=name, base_url=url, api_key_env=DEFAULT_KEY_ENVS.get(name))
            for name, url in sorted(DEFAULT_BASE_URLS.items())
        ]

    @app.get("/api/llm/routes")
    async def list_routes() -> list[RouteInfo]:
        return _routes_of(harness())

    @app.put("/api/llm/routes/{name}")
    async def put_route(name: str, body: RouteInput) -> RouteInfo:
        h = harness()
        store, vault = _require_settings(h)
        credential = await _store_credential(vault, _vault_id(name), body.credential)
        record = RouteRecord(
            name=name,
            base_url=body.base_url,
            model=body.model,
            credential=credential,
            parallel_tool_calls=body.parallel_tool_calls,
            structured_output=body.structured_output,
            reasoning_effort=body.reasoning_effort,
            vision=body.vision,
            context_window=body.context_window,
        )
        try:
            saved = await store.put_route(record)
        except SettingsError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return _route_info(saved, store, vault)

    @app.delete("/api/llm/routes/{name}", status_code=204)
    async def delete_route(name: str) -> None:
        h = harness()
        store, vault = _require_settings(h)
        if not await store.delete_route(name):
            raise HTTPException(status_code=404, detail=f"沒有路由 '{name}'")
        # 路由沒了，它的金鑰也不該留著。
        await vault.delete(_vault_id(name))

    @app.post("/api/llm/routes/{name}/activate", status_code=204)
    async def activate_route(name: str) -> None:
        store, _ = _require_settings(harness())
        try:
            await store.set_active(name)
        except SettingsError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    # ── Skill ───────────────────────────────────────────────────────────

    # ── 助手 ────────────────────────────────────────────────────────────

    @app.post("/api/assistant/ask")
    async def assistant_ask(body: AssistantAsk) -> AssistantReply:
        """回答一個關於這個應用的問題。

        ⚠️ **這不是對話。** 沒有 session、沒有工具、不進 log——它答的是「這個應用怎麼
        用」，不是「幫我做事」。確定性的部分（沒設定 LLM、現在在做什麼）前端自己就處理
        掉了，這裡只補那份說明答不了的。
        """
        h = harness()
        if not h.ctx.has("assistant"):
            raise HTTPException(status_code=503, detail="沒有助手服務")
        try:
            answer = await h.ctx.assistant.ask(
                body.question,
                facts=facts_of(h.ctx),
                help_text=help_text(body.help),
            )
        except AssistantError as exc:
            # 400 而不是 500：多半是「還沒設定路由」或「問題是空的」，那是可以修的。
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return AssistantReply(text=answer.text, model=answer.model)

    # ── 資料來源 ────────────────────────────────────────────────────────
    #
    # ⚠️ 跟 LLM 路由同一個形狀，但**沒有憑證那一段**：SQLite 檔案的存取權就是檔案系統
    # 的權限。之後接需要帳密的資料庫時，密碼要走 ``ctx.secrets``，不能存在設定裡。

    @app.get("/api/datasources")
    async def list_datasources() -> list[DataSourceInfo]:
        h = harness()
        if not h.ctx.has("settings"):
            return []
        mounted = set(h.ctx.datasource.names()) if h.ctx.has("datasource") else set()
        return [
            DataSourceInfo(
                name=record.name,
                kind=record.kind,
                path=record.path,
                dsn=record.dsn,
                options=dict(record.options),
                credential=_credential_out(h, record.credential),
                description=record.description,
                mounted=record.name in mounted,
                problem="" if record.name in mounted else _why_not(record),
            )
            for record in h.ctx.settings.datasources()
        ]

    @app.put("/api/datasources/{name}")
    async def put_datasource(name: str, body: DataSourceInput) -> DataSourceInfo:
        h = harness()
        if not h.ctx.has("settings"):
            raise HTTPException(status_code=503, detail="沒有設定服務")
        try:
            # ⚠️ 密碼先進保管庫，設定裡只留參照——跟 LLM 路由完全一樣的流程。
            credential = await _store_credential_for(h, f"datasource:{name}", body.credential)
            await h.ctx.settings.put_datasource(
                DataSourceRecord(
                    name=name,
                    kind=body.kind,
                    path=body.path,
                    dsn=body.dsn,
                    options=dict(body.options),
                    credential=credential,
                    description=body.description,
                )
            )
        except (SettingsError, WorldError, SecretError, DataSourceError) as exc:
            # 400 而不是 500：這是使用者填錯，不是伺服器壞掉。訊息會原樣顯示在設定頁。
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return next(d for d in await list_datasources() if d.name == name)

    @app.delete("/api/datasources/{name}", status_code=204)
    async def delete_datasource(name: str) -> None:
        h = harness()
        if not h.ctx.has("settings"):
            raise HTTPException(status_code=503, detail="沒有設定服務")
        if not await h.ctx.settings.delete_datasource(name):
            raise HTTPException(status_code=404, detail=f"沒有資料來源 '{name}'")
        # 順手把它的密碼也清掉。留著的話保管庫會慢慢累積一堆「已經沒有主人的祕密」，
        # 而那些東西只會在出事時才被想起來。
        if h.ctx.has("secrets"):
            await h.ctx.secrets.delete(f"datasource:{name}")

    @app.post("/api/datasources/probe")
    async def probe_datasource(body: DataSourceInput) -> DataSourceProbe:
        """試著開這個檔案，列出裡面有哪些表。

        **加之前就要能驗**。不然使用者填完路徑按儲存，要等到 agent 第一次查詢才知道
        路徑打錯了——而那時的錯誤訊息是模型轉述的。
        """
        h = harness()
        try:
            source = await _probe_source(h, body)
            tables = await source.describe()
        except (WorldError, DataSourceError, SecretError, SettingsError) as exc:
            return DataSourceProbe(ok=False, detail=str(exc))
        return DataSourceProbe(
            ok=True,
            detail=f"連得上，{len(tables)} 張表",
            tables=[table.name for table in tables],
        )

    @app.get("/api/skills")
    async def list_skills() -> list[SkillInfo]:
        h = harness()
        if not h.ctx.has("skills"):
            return []
        return [
            SkillInfo(
                name=s.name,
                description=s.description,
                when_to_use=s.when_to_use,
                source=s.source,
                enabled=s.enabled,
                has_resources=s.has_resources,
            )
            for s in h.ctx.skills.summaries()
        ]

    @app.get("/api/skills/problems")
    async def skill_problems() -> list[SkillProblemInfo]:
        """讀不進來的那些。**要看得到**——不然使用者放了一份格式錯的 skill，
        症狀會是「它就是沒出現」，那是最難查的一種。"""
        h = harness()
        if not h.ctx.has("skills"):
            return []
        return [SkillProblemInfo(path=p.path, reason=p.reason) for p in h.ctx.skills.problems()]

    @app.post("/api/skills/refresh")
    async def refresh_skills() -> list[SkillInfo]:
        """重掃目錄。使用者剛把一份 skill 丟進 state/skills/，不必重啟。"""
        h = harness()
        if not h.ctx.has("skills"):
            return []
        await h.ctx.skills.refresh()
        return await list_skills()

    @app.post("/api/skills/{name}", status_code=204)
    async def toggle_skill(name: str, body: SkillToggle) -> None:
        h = harness()
        if not h.ctx.has("skills") or not h.ctx.has("settings"):
            raise HTTPException(status_code=503, detail="沒有 skill 或設定服務")
        if all(s.name != name for s in h.ctx.skills.summaries()):
            raise HTTPException(status_code=404, detail=f"沒有 skill '{name}'")
        await h.ctx.settings.set_skill_enabled(name, body.enabled)

    @app.post("/api/llm/probe")
    async def probe_route(body: ProbeRequest) -> ProbeResponse:
        """試連，**不儲存任何東西**。註冊之前先知道會不會通。"""
        h = harness()
        _, vault = _require_settings(h)
        try:
            key = _probe_credential(vault, body.credential)
        except SecretError as error:
            return ProbeResponse(ok=False, detail=str(error))
        result = await probe(body.base_url, api_key=key, model=body.model)
        return ProbeResponse(
            ok=result.ok,
            detail=result.detail,
            models=result.models,
            warning=result.warning,
        )

    # ── session ────────────────────────────────────────────────────────

    @app.get("/api/sessions")
    async def list_sessions() -> list[SessionSummary]:
        """活著的 + 存過的。

        活著的優先——它的事件數與狀態是當下的真相，持久層的那份只更新到上次 flush。
        """
        h = harness()
        live = {
            str(agent.id): SessionSummary(
                id=str(agent.id),
                status=agent.status,
                events=len(agent.session.events),
                title=agent.session.title,
                active=True,
                updated_at=(
                    agent.session.events[-1].time if agent.session.events else 0
                ),
            )
            for agent in h.ctx.agents.list()
        }
        store = h.persistence
        stored = await store.list_sessions() if store is not None else []
        merged = list(live.values())
        merged.extend(
            SessionSummary(
                id=str(one.header.id),
                status="idle",
                events=one.event_count,
                title=one.title,
                active=False,
                updated_at=one.updated_at,
            )
            for one in stored
            if str(one.header.id) not in live
        )
        merged.sort(key=lambda one: one.updated_at, reverse=True)
        return merged

    @app.get("/api/sessions/{session_id}/export")
    async def export_session(session_id: str) -> StreamingResponse:
        """匯出成 JSONL。刪除前的封存走這條路——所以我們不做軟刪。"""
        h = harness()
        store = h.persistence
        if store is None:
            raise HTTPException(status_code=409, detail="這個部署沒有持久層")
        # 記憶體裡的可能比持久層新，先刷再匯出。
        await store.flush(SessionId(session_id))
        try:
            lines = await store.export_jsonl(SessionId(session_id))
        except PersistenceError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return StreamingResponse(
            iter(lines),
            media_type="application/x-ndjson",
            headers={
                "Content-Disposition": f'attachment; filename="{session_id}.jsonl"'
            },
        )

    @app.post("/api/sessions", status_code=201)
    async def new_session(body: CreateSessionRequest | None = None) -> SessionSummary:
        h = harness()
        session_id = (body.id if body else None) or str(await h.next_session_id())
        if h.ctx.agents.get(SessionId(session_id)) is not None:
            raise HTTPException(status_code=409, detail=f"'{session_id}' 已經存在")
        # 持久層裡也不能撞——撞了會在 restore 時才發現，而那時已經來不及說清楚。
        store = h.persistence
        if store is not None and any(
            str(one.header.id) == session_id for one in await store.list_sessions()
        ):
            raise HTTPException(status_code=409, detail=f"'{session_id}' 已經存在")
        agent = await create_agent(h.ctx, h.config, session_id)
        return SessionSummary(id=str(agent.id), status=agent.status, events=0)

    @app.post("/api/sessions/{session_id}/messages", status_code=202)
    async def send_message(session_id: str, body: SendMessageRequest) -> dict[str, str]:
        h = harness()
        agent = await h.require_agent(session_id)
        message_id = f"web-{len(agent.session.events)}-{id(body)}"
        # followup 不等 turn 跑完——HTTP 立刻回，進度走 SSE。
        agent.followup(text_message(body.text, id=message_id))
        return {"message_id": message_id}

    @app.post("/api/sessions/{session_id}/cancel", status_code=204)
    async def cancel(session_id: str) -> None:
        agent = await harness().require_agent(session_id)
        agent.cancel(CancelCause(kind="user"))

    @app.delete("/api/sessions/{session_id}", status_code=204)
    async def delete_session(session_id: str) -> None:
        h = harness()
        store = h.persistence
        live = h.ctx.agents.get(SessionId(session_id)) is not None
        stored = store is not None and any(
            str(one.header.id) == session_id for one in await store.list_sessions()
        )
        if not live and not stored:
            raise HTTPException(status_code=404, detail=f"沒有 session '{session_id}'")
        if live:
            # 進行中的 turn 會先被取消並等它收尾——見 AgentLoop.dispose。
            await h.ctx.agents.dispose(SessionId(session_id))
        if store is not None:
            # 硬刪。封存走匯出那條路——資料庫裡養一堆「其實已經刪了」的資料，之後每個
            # 查詢都要記得排除它們，漏一次就是資料外洩。
            await store.delete(SessionId(session_id))

    # ── 核可 ────────────────────────────────────────────────────────────

    @app.post("/api/approvals/{approval_id}", status_code=204)
    async def answer_approval(approval_id: str, body: AnswerApprovalRequest) -> None:
        provider = harness().approval
        if provider is None:
            raise HTTPException(status_code=409, detail="這個部署沒有網頁核可")
        try:
            answered = provider.answer(approval_id, body.decision)
        except ValueError as error:
            # 記不下授權就不要放行——默默降級成「只放行這次」會讓使用者以為
            # 自己已經授權了，然後對下一個 dialog 感到困惑。
            raise HTTPException(status_code=409, detail=str(error)) from error
        if not answered:
            # 可能是別的分頁先回答了，或 turn 已經被取消。
            raise HTTPException(status_code=404, detail=f"'{approval_id}' 已經不在等待")

    # ── 事件流 ──────────────────────────────────────────────────────────

    @app.get("/api/sessions/{session_id}/events")
    async def events(session_id: str, request: Request, after: int = -1):
        h = harness()
        # 打開一個舊對話時，就是這一行把它從持久層叫回記憶體的。
        agent = await h.require_agent(session_id)
        stream = event_stream(h, agent, request.is_disconnected, after)
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ⚠️ **一定要最後掛。** 掛在 `/` 的靜態檔會吃掉所有沒被前面路由接走的請求；
    # 先掛的話 `/api/...` 全部會變成「找不到這個檔案」。
    _mount_ui(app, ui_dir if ui_dir is not None else built_ui())
    return app


def _mount_ui(app: FastAPI, directory: Path) -> None:
    """把 build 好的前端掛在 ``/``。

    沒 build 過就**不掛**，而且不報錯：開發時前端由 vite 提供，後端只出 `/api`——
    那時候 `/` 回 404 是正確的，不是壞掉。

    ``html=True`` 讓目錄請求回 `index.html`。前端目前沒有前端路由，所以這樣就夠；
    之後真的有路由了，這裡要補一個「所有未知路徑都回 index.html」的 fallback。
    """
    if not (directory / "index.html").exists():
        return
    app.mount("/", StaticFiles(directory=str(directory), html=True), name="ui")


async def event_stream(
    harness: Harness,
    agent: Any,
    is_disconnected: Any,
    after: int,
) -> AsyncIterator[str]:
    """SSE 的內容。

    收 ``is_disconnected`` 這個 callable 而不是整個 ``Request``，是為了讓這段邏輯
    **不需要跑 HTTP 就能測**——httpx 的 ASGITransport 會把 response body 緩衝完才
    回傳，對永不結束的串流就是死鎖。

    :param harness: 組好的 harness。
    :param agent: 要跟的 agent。
    :param is_disconnected: 回傳 awaitable 的 callable；``True`` 表示客戶端走了。
    :param after: 只補送 seq 大於這個值的事件。
    :returns: SSE 的一格一格文字。
    """
    queue: asyncio.Queue[Any] = asyncio.Queue()
    disposers = _subscribe(harness, agent, queue)

    try:
        # **先訂閱再補送。** 反過來的話，補送與轉即時之間新產生的事件會掉。
        last = after
        for event in agent.session.events:
            if event.seq > after:
                yield _sse(_session_frame(harness, agent, event))
                last = event.seq

        yield _sse(StatusFrame(status=agent.status))
        provider = harness.approval
        if provider is not None:
            for question in provider.pending(str(agent.id)):
                yield _sse(_approval_frame(question))

        while True:
            if await is_disconnected():
                return
            try:
                item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue

            if isinstance(item, tuple) and item[0] == "session":
                event = item[1]
                if event.seq <= last:
                    continue  # 補送階段已經送過了
                last = event.seq
                yield _sse(_session_frame(harness, agent, event))
            else:
                yield _sse(item)
    finally:
        for dispose in disposers:
            dispose()


def _subscribe(harness: Harness, agent: Any, queue: asyncio.Queue) -> list[Any]:
    ctx = harness.ctx

    def on_event(session: Any, event: Any) -> None:
        if session.id == agent.id:
            queue.put_nowait(("session", event))

    def on_status(target: Any, status: str) -> None:
        if target is agent:
            queue.put_nowait(StatusFrame(status=status))

    def on_approval(question: PendingApproval) -> None:
        # 一個 WebApproval 服務所有 session，所以每個訂閱者都收得到每一個問題。
        # 不過濾的話，A 對話的分頁會跳出 B 對話的 dialog——使用者會在看不到相關
        # 上下文的情況下決定要不要放行。
        if question.session_id == str(agent.id):
            queue.put_nowait(_approval_frame(question))

    def on_resolved(approval_id: str) -> None:
        queue.put_nowait(ApprovalResolvedFrame(id=approval_id))

    return [
        ctx.on("session/event", on_event),
        ctx.on("agent/status", on_status),
        ctx.on("approval/request", on_approval),
        ctx.on("approval/resolved", on_resolved),
    ]


def _vault_id(route_name: str) -> str:
    """保管庫裡的項目 id 由路由名稱決定，使用者不用自己管。"""
    return f"route:{route_name}"


def _require_settings(h: Harness) -> tuple[Any, Any]:
    if not (h.ctx.has("settings") and h.ctx.has("secrets")):
        raise HTTPException(status_code=409, detail="這個部署沒有設定儲存")
    return h.ctx.settings, h.ctx.secrets


async def _store_credential(vault: Any, entry: str, given: CredentialIn):
    """把使用者填的憑證變成一個**參照**，值（如果有）進保管庫。

    ⚠️ 這是整個系統裡唯一把金鑰值寫下來的地方。回傳的東西裝不下值。

    :param entry: 保管庫裡的**完整**項目 id（`route:openai`、`datasource:mes`）。
        由呼叫端決定命名空間——包在這裡的話，資料來源的憑證會叫
        `route:datasource:mes`，那是把一個內部細節洩漏成使用者看得到的名字。
    """
    if given.kind == "none":
        await vault.delete(entry)
        return CredentialRef()
    if given.kind == "env":
        # env 模式**什麼都不存**——值永遠只在環境變數裡，這是最安全的一條路。
        await vault.delete(entry)
        return CredentialRef(kind="env", name=given.name.strip())
    if given.value:
        await vault.put(entry, given.value)
    elif not vault.has(entry):
        raise HTTPException(status_code=422, detail="第一次用保管庫模式要填入金鑰")
    return CredentialRef(kind="vault", name=entry)


def _probe_credential(vault: Any, given: CredentialIn) -> str | None:
    """試連要用的憑證。**inline 的值優先**——使用者正在填的那個還沒存起來。"""
    if given.value:
        return given.value
    if given.kind == "none":
        return None
    if given.kind == "env":
        return vault.resolve(CredentialRef(kind="env", name=given.name.strip()))
    return vault.resolve(CredentialRef(kind="vault", name=given.name.strip()))


async def _store_credential_for(h: Harness, entry: str, given: Any):
    """資料來源版的憑證寫入：沒填就是「不需要」。

    包一層而不是改 `_store_credential`：那一支是路由用的，**它的預設語意是「必填」**
    （LLM 幾乎都要金鑰），而資料來源常常不需要（SQLite、信任網段的 Postgres）。
    """
    if not h.ctx.has("secrets"):
        return CredentialRef()
    return await _store_credential(h.ctx.secrets, entry, given or CredentialIn())


def _credential_out(h: Harness, ref: CredentialRef) -> CredentialOut:
    """對外的憑證樣貌。**只說解析得出來嗎，不說值。**"""
    vault = h.ctx.secrets if h.ctx.has("secrets") else None
    return CredentialOut(
        kind=ref.kind,
        name=ref.name,
        resolved=_resolvable(vault, ref) if vault is not None else False,
    )


async def _probe_credential_for(h: Harness, given: Any) -> CredentialRef:
    """試連用的憑證參照。

    使用者正在填的密碼**還沒存進保管庫**，所以先塞進一個暫時的項目再參照它——
    provider 只認參照（它不該有「直接吃一個明文密碼」的入口）。
    """
    given = given or CredentialIn()
    if given.kind == "none" and not given.value:
        return CredentialRef()
    if given.kind == "env":
        return CredentialRef(kind="env", name=given.name.strip())
    if given.value and h.ctx.has("secrets"):
        entry = "datasource:__probe__"
        await h.ctx.secrets.put(entry, given.value)
        return CredentialRef(kind="vault", name=entry)
    return CredentialRef(kind="vault", name=given.name.strip()) if given.name else CredentialRef()


async def _probe_source(h: Harness, body: Any) -> Any:
    """組一個**暫時的** provider 來試連。

    測試連線時用的是**使用者剛填的那把密碼**（可能還沒存進保管庫），所以這裡不經過設定，
    也不留下任何東西——除了保管庫裡那個暫時的項目（見 `_probe_credential_for`）。

    :raises DataSourceError: 設定不完整或不合法。
    """
    secrets = h.ctx.secrets if h.ctx.has("secrets") else None
    credential = await _probe_credential_for(h, body.credential)

    if body.kind == "postgres":
        return PostgresSource(
            PostgresSourceConfig(name="probe", dsn=postgres_dsn(body.dsn), credential=credential),
            secrets,
        )
    if body.kind == "mysql":
        return MysqlSource(
            MysqlSourceConfig(name="probe", dsn=mysql_dsn(body.dsn), credential=credential),
            secrets,
        )
    if body.kind == "mssql":
        return MssqlSource(
            MssqlSourceConfig(name="probe", dsn=mssql_dsn(body.dsn), credential=credential),
            secrets,
        )
    if body.kind == "mongo":
        return MongoSource(
            MongoSourceConfig(name="probe", dsn=mongo_dsn(body.dsn), credential=credential),
            secrets,
        )
    if body.kind == "influx":
        options = dict(body.options or {})
        missing = [k for k in ("url", "org", "bucket") if not options.get(k)]
        if missing:
            raise DataSourceError(f"InfluxDB 還缺這些設定：{', '.join(missing)}")
        return InfluxSource(
            InfluxSourceConfig(
                name="probe",
                url=influx_url(options["url"]),
                org=options["org"],
                bucket=options["bucket"],
                credential=credential,
            ),
            secrets,
        )

    path = Path(body.path)
    h.ctx.world.assert_outside(path, "資料來源")
    return SqliteSource(SqliteSourceConfig(name="probe", path=path))


def _why_not(record: Any) -> str:
    """設定裡有、卻沒掛上去的原因。**講出來**比只顯示一個紅點有用得多。"""
    if record.kind == "sqlite":
        return "檔案不存在" if not Path(record.path).exists() else "掛不上去（看後端日誌）"
    return "連不上或憑證拿不到（按「測試連線」看細節）"


def _route_info(record: Any, store: Any, vault: Any) -> RouteInfo:
    """把一個路由設定攤成對外樣貌。

    ⚠️ **只回報「解析得出來嗎」，絕不回報值。** 憑證一旦進了 HTTP 回應，就會躺在
    瀏覽器的網路面板、擴充套件與快取裡。
    """
    active = store.active()
    return RouteInfo(
        name=record.name,
        base_url=record.base_url,
        model=record.model,
        credential=CredentialOut(
            kind=record.credential.kind,
            name=record.credential.name,
            resolved=_resolvable(vault, record.credential),
        ),
        active=active is not None and active.name == record.name,
        parallel_tool_calls=record.parallel_tool_calls,
        structured_output=record.structured_output,
        reasoning_effort=record.reasoning_effort,
        vision=record.vision,
        context_window=record.context_window,
    )


def _resolvable(vault: Any, ref: CredentialRef) -> bool:
    if ref.kind == "none":
        return True
    try:
        return bool(vault.resolve(ref))
    except SecretError:
        return False


def _routes_of(h: Harness) -> list[RouteInfo]:
    if not (h.ctx.has("settings") and h.ctx.has("secrets")):
        return []
    store, vault = h.ctx.settings, h.ctx.secrets
    return [_route_info(record, store, vault) for record in store.routes()]


def _approval_frame(question: PendingApproval) -> ApprovalFrame:
    return ApprovalFrame(
        id=question.id,
        tool=question.tool,
        arguments=question.arguments,
        reason=question.reason,
    )


def _session_frame(harness: Harness, agent: Any, event: Any) -> SessionEventFrame:
    return SessionEventFrame(
        seq=event.seq,
        type=event.type,
        time=event.time,
        data=event.data,
        view=_view_for(harness, agent, event),
    )


def _view_for(harness: Harness, agent: Any, event: Any) -> Any:
    """在**伺服器端**算好呈現意圖。

    工具定義在後端，所以 UI 不用認識工具——只認識六種卡片。加一個用既有卡片的新工具，
    前端一行都不用改。
    """
    tools = harness.ctx.tools
    if event.type == "tool/call":
        args = _parse(event.data.get("arguments"))
        return view_to_json(tools.present_call(event.data["name"], args, agent))
    if event.type == "tool/result":
        call = _find_call(agent.session, event.data["call_id"])
        if call is None:
            return None
        return view_to_json(
            tools.present_result(
                call["name"],
                call["args"],
                # 只給持久的部分——跟三個月後從 log 重播走完全相同的路徑。
                ToolResultProjection(
                    content=(),
                    is_error=event.data["is_error"],
                    meta=event.data.get("meta"),
                ),
                agent,
            )
        )
    return None


def _find_call(session: Any, call_id: str) -> dict[str, Any] | None:
    for event in reversed(session.events):
        if event.type == "tool/call" and event.data["call_id"] == call_id:
            return {"name": event.data["name"], "args": _parse(event.data["arguments"])}
    return None


def _parse(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw or {}
    with contextlib.suppress(json.JSONDecodeError):
        return json.loads(raw or "{}")
    return {}


def _sse(frame: Any) -> str:
    payload = frame.model_dump() if hasattr(frame, "model_dump") else frame
    return f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


__all__ = ["Harness", "built_ui", "create_app", "event_stream"]
