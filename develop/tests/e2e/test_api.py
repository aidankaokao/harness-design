"""HTTP + SSE 層。用 replay provider，不打網路。

事件流分兩層測：

* **邏輯** —— 直接驅動 :func:`event_stream`。httpx 的 ``ASGITransport`` 會把 response
  body 緩衝完才回傳，對永不結束的 SSE 就是死鎖，所以繞過 HTTP 測邏輯。
* **線路** —— 起一個真的 uvicorn，證明 SSE 在真實傳輸上確實是逐格送出的。缺了這層，
  上面那些測試可能全過而產品是壞的。
"""

import asyncio
import contextlib
import json
import socket

import httpx
import pytest

from harness_core.app.api import Harness, create_app
from harness_core.app.api import event_stream
from harness_core.seams.settings.types import RouteRecord
from harness_core.app.compose import compose
from harness_core.app.config import AppConfig, RouteSettings
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.seams.llm.replay import ReplayAdapter


def tool_turn(call_id: str, name: str, arguments: str) -> list:
    return [
        ToolCallDelta(
            index=0, call_id=CallId(call_id), name=name, arguments_delta=arguments
        ),
        FinishChunk(reason="tool-calls"),
    ]


def say(text: str) -> list:
    return [TextDelta(text=text), FinishChunk(reason="stop")]


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "config.py").write_text("debug = False\n", encoding="utf-8")
    return tmp_path / "workspace"


def config_for(workspace, **kw) -> AppConfig:
    base = dict(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        approval="web",
        permission_mode="allow",
        # ⚠️ state_dir 一定要給。不給就會寫進使用者的 ~/.harness/state——測試絕不能碰
        # 家目錄。而且**要在 workspace 外面**，provider 會拒絕放在裡面。
        state_dir=workspace.parent / "state",
    )
    base.update(kw)
    return AppConfig(**base)


@pytest.fixture
async def built(workspace, request):
    """組完整的 app + 注入 replay provider。"""
    marker = request.node.get_closest_marker("script")
    script = list(marker.args[0]) if marker else []
    overrides = marker.kwargs if marker else {}
    config = config_for(workspace, **overrides)
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    app = create_app(config, ctx)
    async with app.router.lifespan_context(app):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )
        yield client, ctx, Harness(ctx, config)
        await client.aclose()
    await ctx.dispose()


# ── 事件流的驅動（不經 HTTP）────────────────────────────────────────────


async def drain(harness, agent, *, after: int = -1, limit=None, until=None, deadline=1.5):
    """直接驅動 :func:`event_stream`，收到條件滿足或到期為止。"""
    frames: list = []
    stop = asyncio.Event()

    async def disconnected() -> bool:
        return stop.is_set()

    async def read() -> None:
        async for chunk in event_stream(harness, agent, disconnected, after):
            if not chunk.startswith("data: "):
                continue
            frames.append(json.loads(chunk[len("data: ") :]))
            if until is not None and until(frames[-1]):
                return
            if limit is not None and len(frames) >= limit:
                return

    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(read(), deadline)
    stop.set()
    return frames


def of_type(event_type: str):
    return lambda f: f.get("kind") == "session" and f.get("type") == event_type


async def wait_for_pending(ctx, tries: int = 400):
    for _ in range(tries):
        pending = ctx.approval.pending()
        if pending:
            return pending
        await asyncio.sleep(0.005)
    raise AssertionError("核可詢問一直沒出現")


# ── REST ────────────────────────────────────────────────────────────────


async def test_info(built):
    client, _, _ = built

    body = (await client.get("/api/info")).json()

    assert sorted(body["tools"]) == [
        "bash", "edit", "grep", "list", "read", "skill", "subagent", "todo_write",
        "web_fetch", "write",
    ]


# ── LLM 路由（使用者在介面上註冊）────────────────────────────────────────


def route_body(**kw):
    body = {
        "base_url": "http://127.0.0.1:8000/v1",
        "model": "qwen3",
        "credential": {"kind": "none", "name": ""},
    }
    body.update(kw)
    return body


async def test_一開始沒有任何路由(built):
    """環境變數那條路已經拿掉了——使用者要自己註冊。"""
    client, _, _ = built

    assert (await client.get("/api/llm/routes")).json() == []
    assert (await client.get("/api/info")).json()["routes"] == []


async def test_註冊路由並自動成為使用中(built):
    client, ctx, _ = built

    created = (await client.put("/api/llm/routes/local", json=route_body())).json()

    assert created["name"] == "local"
    assert created["active"] is True  # 第一個自動啟用，不然使用者還是不能用
    assert ctx.settings.active().name == "local"
    # 註冊完 adapter 要立刻可用，不必重啟
    assert "local" in ctx.llm.routes()


async def test_改路由會重掛_adapter(built):
    client, ctx, _ = built
    await client.put("/api/llm/routes/local", json=route_body())

    await client.put(
        "/api/llm/routes/local", json=route_body(base_url="http://other:9000/v1")
    )

    assert ctx.settings.route("local").base_url == "http://other:9000/v1"
    assert "local" in ctx.llm.routes()


async def test_刪路由(built):
    client, ctx, _ = built
    await client.put("/api/llm/routes/local", json=route_body())

    assert (await client.delete("/api/llm/routes/local")).status_code == 204
    assert (await client.get("/api/llm/routes")).json() == []
    assert "local" not in ctx.llm.routes()
    assert (await client.delete("/api/llm/routes/local")).status_code == 404


async def test_切換使用中的路由(built):
    client, ctx, _ = built
    await client.put("/api/llm/routes/a", json=route_body())
    await client.put("/api/llm/routes/b", json=route_body(model="other"))

    assert (await client.post("/api/llm/routes/b/activate")).status_code == 204
    assert ctx.settings.active().name == "b"
    assert (await client.post("/api/llm/routes/nope/activate")).status_code == 404


async def test_壞掉的設定在寫入前就被擋掉(built):
    client, ctx, _ = built

    r = await client.put("/api/llm/routes/bad", json=route_body(base_url="ftp://x"))

    assert r.status_code == 422
    assert ctx.settings.route("bad") is None  # 沒有寫進去


# ── 憑證（唯一往內的方向）──────────────────────────────────────────────


async def test_env_模式不存值只存名字(built, monkeypatch):
    monkeypatch.setenv("MY_KEY", "sk-super-secret-value")
    client, ctx, _ = built

    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "env", "name": "MY_KEY"}),
    )

    raw = (await client.get("/api/llm/routes")).text
    assert "sk-super-secret-value" not in raw
    route = json.loads(raw)[0]
    assert route["credential"] == {"kind": "env", "name": "MY_KEY", "resolved": True}
    # env 模式**保管庫裡什麼都不該有**——值只在環境變數
    assert ctx.secrets.has("route:cloud") is False


async def test_env_沒設時_resolved_是_false(built, monkeypatch):
    monkeypatch.delenv("MISSING_KEY", raising=False)
    client, _, _ = built

    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "env", "name": "MISSING_KEY"}),
    )

    route = (await client.get("/api/llm/routes")).json()[0]
    assert route["credential"]["resolved"] is False


async def test_vault_模式存進保管庫但不吐回來(built):
    client, ctx, _ = built

    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "vault", "value": "sk-secret-in-vault"}),
    )

    raw = (await client.get("/api/llm/routes")).text
    assert "sk-secret-in-vault" not in raw
    assert json.loads(raw)[0]["credential"]["resolved"] is True
    assert ctx.secrets.has("route:cloud") is True
    # 也不能從 /api/info 漏出去
    assert "sk-secret-in-vault" not in (await client.get("/api/info")).text


async def test_vault_模式第一次一定要給值(built):
    client, _, _ = built

    r = await client.put(
        "/api/llm/routes/cloud", json=route_body(credential={"kind": "vault"})
    )

    assert r.status_code == 422


async def test_改路由不填金鑰就沿用舊的(built):
    client, ctx, _ = built
    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "vault", "value": "sk-keep-me"}),
    )

    r = await client.put(
        "/api/llm/routes/cloud",
        json=route_body(model="changed", credential={"kind": "vault"}),
    )

    assert r.status_code == 200
    assert ctx.settings.route("cloud").model == "changed"
    assert ctx.secrets.resolve(ctx.settings.route("cloud").credential) == "sk-keep-me"


async def test_刪路由也刪掉它的金鑰(built):
    client, ctx, _ = built
    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "vault", "value": "sk-goes-away"}),
    )

    await client.delete("/api/llm/routes/cloud")

    assert ctx.secrets.has("route:cloud") is False


async def test_換成_env_模式會清掉保管庫裡那份(built, monkeypatch):
    """不清的話就會有一份沒人用、也沒人記得的金鑰躺在磁碟上。"""
    monkeypatch.setenv("MY_KEY", "x" * 20)
    client, ctx, _ = built
    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "vault", "value": "sk-orphan"}),
    )

    await client.put(
        "/api/llm/routes/cloud",
        json=route_body(credential={"kind": "env", "name": "MY_KEY"}),
    )

    assert ctx.secrets.has("route:cloud") is False


async def test_預設值幫使用者填端點(built):
    client, _, _ = built

    presets = {one["name"]: one for one in (await client.get("/api/llm/presets")).json()}

    assert presets["openai"]["base_url"] == "https://api.openai.com/v1"
    assert presets["openai"]["api_key_env"] == "OPENAI_API_KEY"


async def test_開新的_session(built):
    client, _, _ = built

    r = await client.post("/api/sessions", json={"id": "s1"})

    assert r.status_code == 201
    assert r.json() | {"id": "s1", "status": "idle", "events": 0} == r.json()
    assert [s["id"] for s in (await client.get("/api/sessions")).json()] == ["s1"]


async def test_重複的_session_id_被拒(built):
    client, _, _ = built
    await client.post("/api/sessions", json={"id": "s1"})

    assert (await client.post("/api/sessions", json={"id": "s1"})).status_code == 409


async def test_對不存在的_session_送訊息回_404(built):
    client, _, _ = built

    r = await client.post("/api/sessions/nope/messages", json={"text": "嗨"})

    assert r.status_code == 404


async def test_空訊息被拒(built):
    client, _, _ = built
    await client.post("/api/sessions", json={"id": "s1"})

    r = await client.post("/api/sessions/s1/messages", json={"text": ""})

    assert r.status_code == 422


@pytest.mark.script([say("你好")])
async def test_送訊息立刻回應_不等_turn_跑完(built):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})

    r = await client.post("/api/sessions/s1/messages", json={"text": "嗨"})

    assert r.status_code == 202
    await ctx.agents.get("s1").when_idle()


# ── 事件流 ──────────────────────────────────────────────────────────────


@pytest.mark.script([say("你好")])
async def test_補送歷史(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "嗨"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()

    frames = await drain(harness, agent, until=of_type("turn/end"))

    assert frames[0]["type"] == "turn/start"
    assert frames[-1]["type"] == "turn/end"


@pytest.mark.script([say("你好")])
async def test_after_只補送更新的(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "嗨"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()
    total = len(agent.session.events)

    frames = await drain(harness, agent, after=total - 3, limit=2)

    assert [f["seq"] for f in frames] == [total - 2, total - 1]


@pytest.mark.script([say("你好")])
async def test_補送完接即時事件(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    agent = ctx.agents.get("s1")

    async def send_later():
        await asyncio.sleep(0.05)
        await client.post("/api/sessions/s1/messages", json={"text": "嗨"})

    task = asyncio.create_task(send_later())
    frames = await drain(harness, agent, until=of_type("turn/end"))
    await task

    # 沒有歷史 → 第一格是狀態快照，之後全是即時推來的
    assert frames[0] == {"kind": "status", "status": "idle"}
    assert any(f["kind"] == "session" and f["type"] == "turn/start" for f in frames)


@pytest.mark.script([say("你好")])
async def test_補送階段送過的不會再送一次(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "嗨"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()

    frames = await drain(harness, agent, until=of_type("turn/end"))

    seqs = [f["seq"] for f in frames if f["kind"] == "session"]
    assert seqs == sorted(set(seqs))


# ── 呈現意圖在伺服器端算好 ──────────────────────────────────────────────


@pytest.mark.script([tool_turn("c1", "read", '{"path":"config.py"}'), say("讀完了")])
async def test_tool_result_帶算好的卡片(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "讀 config"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()

    frames = await drain(harness, agent, until=of_type("turn/end"))
    result = next(f for f in frames if f.get("type") == "tool/result")

    # UI 不用認識工具，只認識六種卡片
    assert result["view"]["card"] == "read"
    assert result["view"]["path"] == "config.py"
    assert result["view"]["lang"] == "python"


@pytest.mark.script([tool_turn("c1", "bash", '{"command":"ls"}'), say("好")])
async def test_tool_call_帶進行中的卡片(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "列檔案"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()

    frames = await drain(harness, agent, until=of_type("turn/end"))
    call = next(f for f in frames if f.get("type") == "tool/call")

    assert call["view"] == {
        "card": "terminal",
        "title": "ls",
        "description": None,
        "cwd": None,
    }


@pytest.mark.script([say("你好")])
async def test_非工具事件沒有_view(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "嗨"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()

    frames = await drain(harness, agent, until=of_type("turn/end"))

    assert all(f["view"] is None for f in frames if f["kind"] == "session")


# ── 核可（接縫的兌現）──────────────────────────────────────────────────


@pytest.mark.script(
    [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("寫好了")],
    permission_mode="ask",
)
async def test_網頁核可_放行(built, workspace):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫個檔"})
    pending = await wait_for_pending(ctx)

    r = await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "once"})
    await ctx.agents.get("s1").when_idle()

    assert r.status_code == 204
    assert (workspace / "x.txt").read_text(encoding="utf-8") == "y"


@pytest.mark.script(
    [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("好我不寫")],
    permission_mode="ask",
)
async def test_網頁核可_拒絕(built, workspace):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫個檔"})
    pending = await wait_for_pending(ctx)

    await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "deny"})
    await ctx.agents.get("s1").when_idle()

    assert not (workspace / "x.txt").exists()


async def test_回答不存在的詢問回_404(built):
    client, _, _ = built

    r = await client.post("/api/approvals/ap-999", json={"decision": "once"})

    assert r.status_code == 404


async def test_不認得的答案被協定擋掉(built):
    """三值欄位讓「永遠拒絕」這種沒實作的組合根本無法被表達。"""
    client, _, _ = built

    r = await client.post("/api/approvals/ap-999", json={"decision": "always-deny"})

    assert r.status_code == 422


@pytest.mark.script(
    [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("好")],
    permission_mode="ask",
)
async def test_重連時補送等待中的詢問(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫個檔"})
    pending = await wait_for_pending(ctx)
    agent = ctx.agents.get("s1")

    # 新連上的分頁必須看得到進行中的問題，不然使用者只會看到 agent 卡住
    frames = await drain(harness, agent, until=lambda f: f["kind"] == "approval")

    approval = next(f for f in frames if f["kind"] == "approval")
    assert approval["tool"] == "write"
    await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "deny"})
    await agent.when_idle()


# ── 一律放行 ────────────────────────────────────────────────────────────


@pytest.mark.script(
    [
        tool_turn("c1", "write", '{"path":"a.txt","content":"1"}'),
        tool_turn("c2", "write", '{"path":"b.txt","content":"2"}'),
        say("兩個都寫好了"),
    ],
    permission_mode="ask",
)
async def test_always_之後不再問(built, workspace):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫兩個檔"})
    pending = await wait_for_pending(ctx)

    await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "always"})
    await ctx.agents.get("s1").when_idle()

    # 第二次 write 沒有再問——只有一個問題出現過，而且兩個檔都寫了
    assert ctx.approval.pending() == []
    assert (workspace / "a.txt").exists()
    assert (workspace / "b.txt").exists()


@pytest.mark.script(
    [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("好")],
    permission_mode="ask",
)
async def test_always_進了_session_log(built):
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫個檔"})
    pending = await wait_for_pending(ctx)

    await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "always"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()

    granted = [e for e in agent.session.events if e.type == "approval/always"]
    assert [e.data["tool"] for e in granted] == ["write"]
    assert granted[0].data["call_id"] == "c1"

    # 在 log 裡代表它會補送給重新連上的分頁——授權的痕跡不是一個會被重整洗掉的
    # toast，而是重播時還在原位的一筆事件。
    frames = await drain(harness, agent, until=of_type("turn/end"))
    assert any(f.get("type") == "approval/always" for f in frames)


@pytest.mark.script(
    [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("好")],
    permission_mode="ask",
)
async def test_詢問只送給該看到它的_session(built):
    """A 對話的分頁不該跳出 B 對話的 dialog——使用者會在看不到相關上下文的情況下
    決定要不要放行。一個 ``WebApproval`` 服務所有 session，所以這要靠明確過濾。"""
    client, ctx, harness = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions", json={"id": "s2"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫個檔"})
    pending = await wait_for_pending(ctx)

    frames = await drain(harness, ctx.agents.get("s2"), deadline=0.3)

    assert not any(f["kind"] == "approval" for f in frames)
    await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "deny"})
    await ctx.agents.get("s1").when_idle()


# ── 持久化：跨「行程」重啟 ──────────────────────────────────────────────


async def restart(config):
    """丟掉整個 context 再組一個新的——模擬重啟後端。"""
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter([]))
    app = create_app(config, ctx)
    return ctx, app, Harness(ctx, config)


@pytest.mark.script([say("記住我")])
async def test_重啟後對話還在(built, workspace):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "你好"})
    await ctx.agents.get("s1").when_idle()
    await ctx.dispose()

    ctx2, app2, h2 = await restart(config_for(workspace))
    async with app2.router.lifespan_context(app2):
        client2 = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        )
        listed = (await client2.get("/api/sessions")).json()
        # 還沒 hydrate：列得出來，但不在記憶體裡
        assert [one["id"] for one in listed] == ["s1"]
        assert listed[0]["active"] is False
        assert ctx2.agents.get("s1") is None

        # 打開它才 hydrate；SSE 補送的歷史要跟重啟前一樣
        agent = await h2.require_agent("s1")
        frames = await drain(h2, agent, until=of_type("assistant/message"))
        await client2.aclose()

    said = [
        block["text"]
        for one in frames
        if one.get("type") == "assistant/message"
        for block in one["data"]["message"]["content"]
        if block["type"] == "text"
    ]
    assert "記住我" in said
    await ctx2.dispose()


@pytest.mark.script([say("好")])
async def test_重啟兩次也還在(built, workspace):
    """**這是最重要的一個。** 陷阱一的 bug 要到第二次重啟才會爆。"""
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "第一輪"})
    await ctx.agents.get("s1").when_idle()
    await ctx.dispose()

    config = config_for(workspace)
    for round_number in (1, 2):
        ctx2, app2, h2 = await restart(config)
        async with app2.router.lifespan_context(app2):
            agent = await h2.require_agent("s1")
            assert agent is not None, f"第 {round_number} 次復原就掛了"
            # log 必須連號——缺一號下一次 restore 會拒絕整個 session
            assert [e.seq for e in agent.session.events] == list(
                range(len(agent.session.events))
            )
        await ctx2.dispose()


@pytest.mark.script([say("好")])
async def test_刪除會把持久層一起清掉(built, workspace):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "你好"})
    await ctx.agents.get("s1").when_idle()

    assert (await client.delete("/api/sessions/s1")).status_code == 204
    assert await ctx.persistence.list_sessions() == []
    # 重啟之後也不該復活
    await ctx.dispose()
    ctx2, app2, h2 = await restart(config_for(workspace))
    async with app2.router.lifespan_context(app2):
        client2 = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        )
        assert (await client2.get("/api/sessions")).json() == []
        await client2.aclose()
    await ctx2.dispose()


@pytest.mark.script([say("好")])
async def test_匯出拿得到完整的_jsonl(built):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "你好"})
    await ctx.agents.get("s1").when_idle()

    r = await client.get("/api/sessions/s1/export")

    assert r.status_code == 200
    assert "s1.jsonl" in r.headers["content-disposition"]
    rows = [json.loads(line) for line in r.text.splitlines() if line]
    assert rows[0]["kind"] == "header"
    assert rows[0]["id"] == "s1"
    # 匯出前會先 flush，所以記憶體裡最新的那些也在
    assert any(one.get("type") == "user/message" for one in rows[1:])


@pytest.mark.script(
    [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("好")],
    permission_mode="ask",
)
async def test_本對話都放行_重啟後還在(built, workspace):
    """授權存在 log 而不是 provider 上的回報——不用另外做持久化。"""
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "寫個檔"})
    pending = await wait_for_pending(ctx)
    await client.post(f"/api/approvals/{pending[0].id}", json={"decision": "always"})
    await ctx.agents.get("s1").when_idle()
    await ctx.dispose()

    ctx2, app2, h2 = await restart(config_for(workspace, permission_mode="ask"))
    async with app2.router.lifespan_context(app2):
        agent = await h2.require_agent("s1")
        from harness_core.seams.approval.types import always_allowed

        assert always_allowed(agent, "write") is True
    await ctx2.dispose()


# ── 真的走一次線路 ──────────────────────────────────────────────────────


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.script([say("你好")])
async def test_sse_在真實傳輸上是逐格送的(built):
    """起一個真的 uvicorn。

    上面那些測試都繞過了 HTTP，所以**一定要有這一條**——否則它們可能全過而產品是壞的
    （例如 response 被整包緩衝，串流變成等 turn 結束才一次吐出來）。
    """
    import uvicorn

    _, ctx, harness = built
    app = create_app(harness.config, ctx)
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started

        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base) as client:
            await client.post("/api/sessions", json={"id": "s1"})

            frames: list = []

            async def read() -> None:
                async with client.stream("GET", "/api/sessions/s1/events") as response:
                    assert response.headers["content-type"].startswith(
                        "text/event-stream"
                    )
                    async for line in response.aiter_lines():
                        if line.startswith("data: "):
                            frames.append(json.loads(line[len("data: ") :]))
                            if any(f.get("type") == "turn/end" for f in frames):
                                return

            reader = asyncio.create_task(read())
            await asyncio.sleep(0.1)
            # 連線已經開著，事件必須**在 turn 進行中就到**，不是等結束才一次送
            await client.post("/api/sessions/s1/messages", json={"text": "嗨"})
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(reader, 3.0)

        assert frames[0] == {"kind": "status", "status": "idle"}
        assert any(f.get("type") == "assistant/chunk" for f in frames)
        assert any(f.get("type") == "turn/end" for f in frames)
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(task, 3.0)


# ── 自動命名 ────────────────────────────────────────────────────────────


@pytest.mark.script(
    [say("好的"), say("修 pytest 失敗")],
    permission_mode="allow",
)
async def test_第一輪結束後自動命名(built):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "幫我修測試"})
    agent = ctx.agents.get("s1")
    await agent.when_idle()
    await _settle(ctx)

    assert agent.session.title == "修 pytest 失敗"
    listed = (await client.get("/api/sessions")).json()
    assert listed[0]["title"] == "修 pytest 失敗"


@pytest.mark.script([say("好"), say("「標題：清掉這些贅字。」")])
async def test_命名會清掉模型愛加的贅字(built):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "隨便"})
    await ctx.agents.get("s1").when_idle()
    await _settle(ctx)

    assert ctx.agents.get("s1").session.title == "清掉這些贅字"


@pytest.mark.script([say("好"), say("第一個名字"), say("第二個名字")])
async def test_只命名一次(built):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "第一輪"})
    await ctx.agents.get("s1").when_idle()
    await _settle(ctx)
    await client.post("/api/sessions/s1/messages", json={"text": "第二輪"})
    await ctx.agents.get("s1").when_idle()
    await _settle(ctx, expect=False)

    titles = [
        e for e in ctx.agents.get("s1").session.events if e.type == "session/title"
    ]
    assert len(titles) == 1


@pytest.mark.script([say("好")], auto_title=False)
async def test_可以關掉(built):
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "隨便"})
    await ctx.agents.get("s1").when_idle()
    await _settle(ctx, expect=False)

    assert ctx.agents.get("s1").session.title is None


@pytest.mark.script([say("好"), say("記得住的名字")])
async def test_名字重啟後還在(built, workspace):
    """標題存在 log 裡，所以持久化是免費附帶的。"""
    client, ctx, _ = built
    await client.post("/api/sessions", json={"id": "s1"})
    await client.post("/api/sessions/s1/messages", json={"text": "隨便"})
    await ctx.agents.get("s1").when_idle()
    await _settle(ctx)
    await ctx.dispose()

    ctx2, app2, h2 = await restart(config_for(workspace))
    async with app2.router.lifespan_context(app2):
        client2 = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        )
        # 沒 hydrate 就看得到——那是去正規化欄位的用途
        assert (await client2.get("/api/sessions")).json()[0]["title"] == "記得住的名字"
        agent = await h2.require_agent("s1")
        assert agent.session.title == "記得住的名字"
        await client2.aclose()
    await ctx2.dispose()


async def _settle(ctx=None, session_id="s1", *, expect=True) -> None:
    """命名是背景 task，agent 閒下來時它才剛開始跑。

    輪詢到出現為止，不要睡固定時間——那會讓每個測試都慢一秒，而且在慢機器上還是會 flaky。
    """
    for _ in range(400):
        await asyncio.sleep(0)
        if ctx is not None and expect:
            agent = ctx.agents.get(session_id)
            if agent is not None and agent.session.title is not None:
                return
        await asyncio.sleep(0.002)


# ── 技能（預設全關）────────────────────────────────────────────────────


async def test_列得出內建技能而且預設全關(built):
    client, _, _ = built

    body = (await client.get("/api/skills")).json()

    assert {s["name"] for s in body} >= {"data-analysis", "report-writing"}
    assert all(s["enabled"] is False for s in body)
    assert all(s["source"] == "builtin" for s in body)


async def test_打開之後才進_system_prompt(built):
    """**預設關閉是安全屬性**：誰能寫 SKILL.md 誰就能對模型下指令。"""
    client, ctx, _ = built
    assert "available_skills" not in ((await ctx.system_prompt.assemble()).system or "")

    r = await client.post("/api/skills/report-writing", json={"enabled": True})

    assert r.status_code == 204
    assert "report-writing" in ((await ctx.system_prompt.assemble()).system or "")
    assert ctx.settings.enabled_skills() == frozenset({"report-writing"})


async def test_關掉就收回去(built):
    client, ctx, _ = built
    await client.post("/api/skills/report-writing", json={"enabled": True})

    await client.post("/api/skills/report-writing", json={"enabled": False})

    assert "available_skills" not in ((await ctx.system_prompt.assemble()).system or "")


async def test_開一個不存在的技能是_404(built):
    client, _, _ = built

    r = await client.post("/api/skills/沒這個", json={"enabled": True})

    assert r.status_code == 404


async def test_技能清單不含正文(built):
    """正文是給模型的指引，可能很長；設定頁只需要「這是什麼、開了沒」。"""
    client, _, _ = built

    raw = (await client.get("/api/skills")).text

    assert "順序不能顛倒" not in raw  # data-analysis 正文裡的句子


async def test_丟一份進去_refresh_就看得到(built, workspace):
    client, _, _ = built
    root = workspace.parent / "state" / "skills" / "my-skill"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: 我的\n---\n本文\n", encoding="utf-8"
    )

    body = (await client.post("/api/skills/refresh")).json()

    mine = next(s for s in body if s["name"] == "my-skill")
    assert mine["source"] == "user" and mine["enabled"] is False


async def test_讀不進來的那些看得到(built, workspace):
    """不然症狀是「我放進去了但它沒出現」，那是最難查的一種。"""
    client, _, _ = built
    root = workspace.parent / "state" / "skills" / "broken"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("沒有 frontmatter\n", encoding="utf-8")

    await client.post("/api/skills/refresh")
    problems = (await client.get("/api/skills/problems")).json()

    assert len(problems) == 1 and "frontmatter" in problems[0]["reason"]


# ── 桌面版要的：後端自己出前端 ──────────────────────────────────────────


async def test_有_build_過就從根路徑出前端(tmp_path, monkeypatch):
    """**桌面版沒有 vite dev server**，視窗指過來的時候 `/` 必須有東西。"""
    from fastapi.testclient import TestClient

    from harness_core.app.api import create_app
    from harness_core.app.config import AppConfig

    ui = tmp_path / "dist"
    ui.mkdir()
    (ui / "index.html").write_text("<h1>harness</h1>", encoding="utf-8")

    app = create_app(
        AppConfig(workspace=tmp_path / "ws", state_dir=tmp_path / "state", persistence=False),
        ctx=None,
        ui_dir=ui,
    )
    routes = [getattr(r, "path", "") for r in app.routes]

    assert "/api/info" in routes  # ⚠️ 靜態檔掛在 / 但**不能吃掉 /api**
    assert any(getattr(r, "name", "") == "ui" for r in app.routes)


async def test_沒_build_過就不掛而且不報錯(tmp_path):
    """開發時前端由 vite 提供，那時 `/` 回 404 是正確的，不是壞掉。"""
    from harness_core.app.api import create_app
    from harness_core.app.config import AppConfig

    app = create_app(
        AppConfig(workspace=tmp_path / "ws", state_dir=tmp_path / "state", persistence=False),
        ctx=None,
        ui_dir=tmp_path / "沒有這個目錄",
    )

    assert not any(getattr(r, "name", "") == "ui" for r in app.routes)


# ── 資料來源：使用者在設定頁自己加 ──────────────────────────────────────


def _db(tmp_path, name="demo.db"):
    import sqlite3

    path = tmp_path / "outside" / name
    path.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE 生產紀錄 (日期 TEXT, 產量 INTEGER);")
    conn.commit()
    conn.close()
    return path


async def test_加了資料來源之後工具才出現(built, tmp_path):
    """⚠️ **這是這個功能的重點**：工具的 `source` 是一個 enum，執行期加的來源如果沒有
    重掛工具，模型看到的清單還是舊的——它會說「沒有這個來源」，而使用者看到的是自己
    剛剛才加的名字。"""
    client, _, harness = built
    before = (await client.get("/api/info")).json()["tools"]
    assert "data_query" not in before

    put = await client.put(
        "/api/datasources/production",
        json={"path": str(_db(tmp_path)), "description": "生產資料"},
    )

    assert put.status_code == 200 and put.json()["mounted"] is True
    after = (await client.get("/api/info")).json()["tools"]
    assert "data_query" in after and "data_describe" in after


async def test_刪掉最後一個來源工具就整組消失(built, tmp_path):
    """沒有來源的查詢工具是一個註定失敗的工具，那比沒有工具糟。"""
    client, _, _ = built
    await client.put("/api/datasources/production", json={"path": str(_db(tmp_path))})

    await client.delete("/api/datasources/production")

    tools = (await client.get("/api/info")).json()["tools"]
    assert "data_query" not in tools


async def test_資料庫不能放在工作區裡(built, workspace):
    """放進去 agent 用 `read` 就整個讀走了，受控查詢那一層就白做。"""
    client, _, _ = built
    inside = workspace / "leak.db"
    inside.write_bytes(b"")

    response = await client.put("/api/datasources/漏的", json={"path": str(inside)})

    assert response.status_code == 400 and "工作區" in response.json()["detail"]


async def test_相對路徑要擋掉(built):
    """相對路徑會相對於「後端當時的工作目錄」——桌面版與 CLI 不一樣，那種設定會在
    換一種啟動方式時安靜地指到別的地方。"""
    client, _, _ = built

    response = await client.put("/api/datasources/x", json={"path": "data/a.db"})

    assert response.status_code == 400 and "絕對路徑" in response.json()["detail"]


async def test_加之前先測連線(built, tmp_path):
    """填完路徑要能當場知道對不對，而不是等 agent 第一次查詢才由模型轉述錯誤。"""
    client, _, _ = built

    ok = await client.post("/api/datasources/probe", json={"path": str(_db(tmp_path))})
    bad = await client.post("/api/datasources/probe", json={"path": "/沒有這個檔.db"})

    assert ok.json()["ok"] is True and ok.json()["tables"] == ["生產紀錄"]
    assert bad.json()["ok"] is False and "不存在" in bad.json()["detail"]


async def test_新對話不會撞到存過的_id(built):
    """⚠️ **實測踩到的**：原本用行程內的計數器命名，後端一重啟就從 web-1 開始數，
    而 web-1 還在資料庫裡——症狀是「按新對話第一次說已存在、第二次還說已存在、
    第三次才成功」。

    對話是存下來的東西，命名它的依據就必須是存下來的清單。
    """
    client, _, _ = built

    made = [(await client.post("/api/sessions", json={})).json()["id"] for _ in range(3)]

    assert len(set(made)) == 3, f"撞名了：{made}"
    # 再開一次都不該失敗（每一次都要回 201）
    again = await client.post("/api/sessions", json={})
    assert again.status_code == 201 and again.json()["id"] not in made


async def test_刪掉中間那個之後編號會補回來(built):
    """刪掉 web-2 再開一個，補回 web-2 比跳到 web-4 更符合直覺。"""
    client, _, _ = built
    ids = [(await client.post("/api/sessions", json={})).json()["id"] for _ in range(3)]

    await client.delete(f"/api/sessions/{ids[1]}")
    fresh = (await client.post("/api/sessions", json={})).json()["id"]

    assert fresh == ids[1]


async def test_加得了_postgres_而且密碼不進設定檔(built, tmp_path):
    """⚠️ **設定檔不加密**，所以密碼要進保管庫、設定裡只留參照——跟 LLM 路由同一條規矩。"""
    client, _, harness = built

    put = await client.put(
        "/api/datasources/mes",
        json={
            "kind": "postgres",
            "dsn": "postgresql://ray@10.0.0.5:5432/mes",
            "credential": {"kind": "vault", "name": "", "value": "hunter2"},
            "description": "MES 正式庫",
        },
    )

    assert put.status_code == 200
    body = put.json()
    assert body["kind"] == "postgres" and body["dsn"].endswith("/mes")
    # 回應裡**裝不下**密碼
    assert "hunter2" not in put.text
    # 設定裡只有參照
    record = next(d for d in harness.ctx.settings.datasources() if d.name == "mes")
    assert record.credential.kind == "vault" and "hunter2" not in record.to_json().__str__()


async def test_密碼寫進連線字串會被擋(built):
    client, _, _ = built

    response = await client.put(
        "/api/datasources/mes",
        json={"kind": "postgres", "dsn": "postgresql://ray:hunter2@10.0.0.5:5432/mes"},
    )

    assert response.status_code == 400 and "不要放密碼" in response.json()["detail"]


async def test_舊設定檔沒有_kind_也讀得進來(tmp_path):
    """舊版只有 SQLite，所以 `kind` 的預設值就是正確的遷移——不必寫遷移程式。"""
    from harness_core.seams.settings.types import DataSourceRecord

    record = DataSourceRecord.from_json({"name": "old", "path": "/tmp/a.db"})

    assert record.kind == "sqlite" and record.path == "/tmp/a.db"


async def test_資料來源的憑證_id_不帶路由的前綴(built):
    """`route:datasource:mes` 是把一個內部細節洩漏成使用者看得到的名字。"""
    client, _, harness = built
    await client.put(
        "/api/datasources/mes",
        json={
            "kind": "postgres",
            "dsn": "postgresql://ray@10.0.0.5:5432/mes",
            "credential": {"kind": "vault", "name": "", "value": "x"},
        },
    )

    record = next(d for d in harness.ctx.settings.datasources() if d.name == "mes")

    assert record.credential.name == "datasource:mes"


async def test_刪掉資料來源會一併清掉密碼(built):
    """留著的話保管庫會累積一堆「已經沒有主人的祕密」。"""
    client, _, harness = built
    await client.put(
        "/api/datasources/mes",
        json={
            "kind": "postgres",
            "dsn": "postgresql://ray@10.0.0.5:5432/mes",
            "credential": {"kind": "vault", "name": "", "value": "x"},
        },
    )
    assert harness.ctx.secrets.has("datasource:mes")

    await client.delete("/api/datasources/mes")

    assert not harness.ctx.secrets.has("datasource:mes")


# ── 助手的自由問答 ──────────────────────────────────────────────────────


@pytest.mark.script([say("點左邊那條對話右邊的垃圾桶圖示。")])
async def test_助手答得出來而且不進_session_log(built):
    """⚠️ **助手不是 agent**：沒有工具、沒有 session、不進 log。

    它答的是「這個應用怎麼用」，不是「幫我做事」。混進 session log 的話，重跑（`eval/`）
    會拿到一堆不是使用者輸入的東西。
    """
    client, _, harness = built
    # 助手用的是**使用者已經配好的那條路由**——沒有路由時前端根本不會走到這裡。
    await harness.ctx.settings.put_route(
        RouteRecord(name="replay", base_url="http://replay", model="m")
    )
    before = len(await harness.persistence.list_sessions()) if harness.persistence else 0

    response = await client.post(
        "/api/assistant/ask",
        json={"question": "怎麼刪除對話？", "help": [{"question": "怎麼刪除對話？", "answer": "點垃圾桶"}]},
    )

    assert response.status_code == 200 and response.json()["text"]
    after = len(await harness.persistence.list_sessions()) if harness.persistence else 0
    assert after == before  # 沒有多出任何一場對話


async def test_問題是空的就明確拒絕(built):
    client, _, _ = built

    response = await client.post("/api/assistant/ask", json={"question": "   "})

    assert response.status_code == 400 and "空" in response.json()["detail"]


def test_現況只放狀態不放內容(tmp_path):
    """助手看得到「有沒有接資料庫」，但看不到對話內容——那是使用者的資料，
    而一個「介面說明」的請求不該悄悄變成一次資料外送。"""
    from harness_core.plugins.assistant import facts_of

    class Ctx:
        def has(self, key):
            return key == "world"

        class world:  # noqa: N801
            workspace_root = "/ws"

    text = facts_of(Ctx())

    assert "/ws" in text and "沙箱" in text
