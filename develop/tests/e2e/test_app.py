"""驗證完整組裝：`compose()` 出來的東西真的能讀檔、改檔、跑指令。

用 replay provider 取代真實的模型呼叫——不打網路、不用 API key、結果穩定。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.core.agent import AgentOptions
from harness_core.app.config import AppConfig
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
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
    (tmp_path / "config.py").write_text("debug = False\n", encoding="utf-8")
    return tmp_path


def config_for(workspace, **kw) -> AppConfig:
    # routes 留空：真實的 openai_compat provider 不掛，稍後改掛 replay。
    # 這正是接縫的意思——換 provider 是設定的事，Consumer 不知情。
    base = dict(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        # 這一批測的是組裝與 turn，不需要持久層；關掉才不會在測試中碰磁碟或家目錄。
        persistence=False,
        # 同理：沒指定 state_dir 的話收件匣會落在 ~/.harness/state/outbox。
        # 通知本身在 tests/seams/test_notify.py 有自己的一批。
        outbox=False,
    )
    base.update(kw)
    return AppConfig(**base)


# ── 組裝本身 ────────────────────────────────────────────────────────────


async def test_compose_把所有服務都掛起來(workspace):
    ctx = await compose(config_for(workspace))

    for key in ("sessions", "system_prompt", "tools", "agents", "llm", "world", "fs", "shell", "approval"):
        assert ctx.has(key), key


async def test_工具集齊全且進了_prompt(workspace):
    ctx = await compose(config_for(workspace))

    assembly = await ctx.system_prompt.assemble()

    assert sorted(t.name for t in assembly.tools) == [
        "bash", "edit", "grep", "list", "read", "skill", "subagent", "todo_write",
        "web_fetch", "write",
    ]
    assert "coding agent" in (assembly.system or "")


async def test_fs_與_shell_指向同一個工作區(workspace):
    ctx = await compose(config_for(workspace))

    assert ctx.world.workspace_root == workspace.resolve()
    assert ctx.fs._world is ctx.shell._world


async def test_插件的登記順序不影響結果(workspace):
    # compose() 裡 world_plugin 排在 fs/shell 之後，但它們依賴 world——
    # ctx.start() 反覆掛載到收斂，所以順序無關
    ctx = await compose(config_for(workspace))

    assert ctx.has("fs") and ctx.has("shell")


# ── 真的做事 ────────────────────────────────────────────────────────────


async def run_with(workspace, script, **kw):
    """組完整的 app，只把 LLM provider 換成 replay。

    **Consumer 一行都不用改**——工具、迴圈、政策全都不知道背後換了誰。這就是接縫。
    """
    config = config_for(workspace, **kw)
    ctx = await compose(config)
    adapter = ReplayAdapter(script)
    ctx.llm.register("replay", adapter)
    # 明確用 replay：設定裡那條路由只是為了宣告憑證，不是要真的打出去。
    agent = await create_agent(ctx, config, options=REPLAY)
    return ctx, agent, adapter


async def test_agent_讀得到檔案(workspace):
    ctx, agent, adapter = await run_with(
        workspace,
        [tool_turn("c1", "read", '{"path":"config.py"}'), say("debug 是關的")],
    )

    agent.followup(text_message("config.py 的 debug 開著嗎？", id="m1"))
    await agent.when_idle()

    assert agent.session.events[-1].data["reason"] == "completed"
    tool_result = next(e for e in agent.session.events if e.type == "tool/result")
    assert "debug = False" in tool_result.data["content"][0]["text"]


async def test_agent_改得了檔案(workspace):
    ctx, agent, _ = await run_with(
        workspace,
        [
            tool_turn(
                "c1",
                "edit",
                '{"path":"config.py","old_string":"debug = False","new_string":"debug = True"}',
            ),
            say("改好了"),
        ],
    )

    agent.followup(text_message("把 debug 打開", id="m1"))
    await agent.when_idle()

    assert (workspace / "config.py").read_text(encoding="utf-8") == "debug = True\n"


async def test_agent_跑得了指令(workspace):
    ctx, agent, _ = await run_with(
        workspace, [tool_turn("c1", "bash", '{"command":"ls"}'), say("看到了")]
    )

    agent.followup(text_message("列出檔案", id="m1"))
    await agent.when_idle()

    tool_result = next(e for e in agent.session.events if e.type == "tool/result")
    assert "config.py" in tool_result.data["content"][0]["text"]


# ── 權限政策（plugins 層，沒有碰 core）────────────────────────────────


async def test_read_only_模式擋下改動(workspace):
    ctx, agent, _ = await run_with(
        workspace,
        [
            tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'),
            say("好，我不寫了"),
        ],
        permission_mode="read-only",
        auto_approve=False,
    )

    agent.followup(text_message("寫個檔", id="m1"))
    await agent.when_idle()

    tool_result = next(e for e in agent.session.events if e.type == "tool/result")
    assert tool_result.data["is_error"] is True
    assert not (workspace / "x.txt").exists()


async def test_read_only_模式不擋讀取(workspace):
    ctx, agent, _ = await run_with(
        workspace,
        [tool_turn("c1", "read", '{"path":"config.py"}'), say("讀到了")],
        permission_mode="read-only",
        auto_approve=False,
    )

    agent.followup(text_message("讀檔", id="m1"))
    await agent.when_idle()

    tool_result = next(e for e in agent.session.events if e.type == "tool/result")
    assert tool_result.data["is_error"] is False


async def test_allow_模式直接放行(workspace):
    ctx, agent, _ = await run_with(
        workspace,
        [tool_turn("c1", "write", '{"path":"x.txt","content":"y"}'), say("寫好了")],
        permission_mode="allow",
        auto_approve=False,
    )

    agent.followup(text_message("寫個檔", id="m1"))
    await agent.when_idle()

    assert (workspace / "x.txt").read_text(encoding="utf-8") == "y"


# ── 安全 ────────────────────────────────────────────────────────────────


async def test_逃出工作區的路徑被擋下(workspace):
    ctx, agent, _ = await run_with(
        workspace,
        [
            tool_turn("c1", "read", '{"path":"../../../etc/passwd"}'),
            say("讀不到"),
        ],
    )

    agent.followup(text_message("讀 /etc/passwd", id="m1"))
    await agent.when_idle()

    tool_result = next(e for e in agent.session.events if e.type == "tool/result")
    assert tool_result.data["is_error"] is True


# ── 憑證不外洩（兩層防護）──────────────────────────────────────────────


def config_with_key(workspace, **kw) -> AppConfig:
    base = dict(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        persistence=False,
        state_dir=workspace.parent / "state",
    )
    base.update(kw)
    return AppConfig(**base)


REPLAY = AgentOptions(provider="replay", model="m")


async def compose_with_route(workspace, **kw):
    """組好之後**在設定裡註冊一個用環境變數的路由**。

    憑證清單不再來自環境變數，來自使用者註冊的路由——所以要測防護，就得先有一條路由。
    """
    from harness_core.seams.secrets.types import CredentialRef
    from harness_core.seams.settings.types import RouteRecord

    config = config_with_key(workspace, **kw)
    ctx = await compose(config)
    await ctx.settings.put_route(
        RouteRecord(
            name="real",
            base_url="http://x/v1",
            model="m",
            credential=CredentialRef(kind="env", name="OPENAI_API_KEY"),
        )
    )
    return ctx, config


async def test_第一層_子行程環境裡沒有憑證(workspace, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-leak-me-if-you-can")
    ctx, config = await compose_with_route(workspace)
    adapter = ReplayAdapter(
        [tool_turn("c1", "bash", '{"command":"env"}'), say("看完了")]
    )
    ctx.llm.register("replay", adapter)
    # 明確用 replay：設定裡那條路由只是為了宣告憑證，不是要真的打出去。
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("印出環境變數", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert "sk-leak-me-if-you-can" not in result.data["content"][0]["text"]


async def test_第二層_讀到_env_檔也會被遮蔽(workspace, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-leak-me-if-you-can")
    (workspace / ".env").write_text(
        "OPENAI_API_KEY=sk-leak-me-if-you-can\n", encoding="utf-8"
    )
    ctx, config = await compose_with_route(workspace)
    adapter = ReplayAdapter(
        [tool_turn("c1", "read", '{"path":".env"}'), say("讀完了")]
    )
    ctx.llm.register("replay", adapter)
    # 明確用 replay：設定裡那條路由只是為了宣告憑證，不是要真的打出去。
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("讀 .env", id="m1"))
    await agent.when_idle()

    # 讀 .env 是完全合法的檔案讀取，第一層擋不住——所以需要第二層
    result = next(e for e in agent.session.events if e.type == "tool/result")
    text = result.data["content"][0]["text"]
    assert "sk-leak-me-if-you-can" not in text
    assert "[已遮蔽的憑證]" in text


async def test_遮蔽不會誤傷短字串(workspace, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "1")
    (workspace / "data.txt").write_text("1 2 3 4 5\n", encoding="utf-8")
    ctx, config = await compose_with_route(workspace)
    adapter = ReplayAdapter(
        [tool_turn("c1", "read", '{"path":"data.txt"}'), say("讀完了")]
    )
    ctx.llm.register("replay", adapter)
    # 明確用 replay：設定裡那條路由只是為了宣告憑證，不是要真的打出去。
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("讀 data.txt", id="m1"))
    await agent.when_idle()

    # 值是 "1" 的話，遮蔽會把輸出裡每個 1 都毀掉——那比洩漏還糟
    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert "1 2 3 4 5" in result.data["content"][0]["text"]


# ── 呈現必須能只從持久 log 重建 ────────────────────────────────────────


def replay_view(ctx, session, call_id: str):
    """完全照三個月後從 log 重播的路徑：只用持久事件裡的東西。"""
    import json

    from harness_core.core.tools.types import ToolResultProjection

    call = next(
        e for e in session.events
        if e.type == "tool/call" and e.data["call_id"] == call_id
    )
    result = next(
        e for e in session.events
        if e.type == "tool/result" and e.data["call_id"] == call_id
    )
    return ctx.tools.present_result(
        call.data["name"],
        json.loads(call.data["arguments"]),
        ToolResultProjection(
            content=(), is_error=result.data["is_error"], meta=result.data.get("meta")
        ),
    )


async def test_read_的卡片可以只從_log_重建(workspace):
    from harness_core.core.tools.presentation import ReadResult

    ctx, agent, _ = await run_with(
        workspace, [tool_turn("c1", "read", '{"path":"config.py"}'), say("好")]
    )
    agent.followup(text_message("讀 config.py", id="m1"))
    await agent.when_idle()

    # value 不在 tool/result 事件裡。呈現器如果讀它，即時正常、三個月後重播炸掉。
    view = replay_view(ctx, agent.session, "c1")

    assert isinstance(view, ReadResult)
    assert view.path == "config.py"
    assert [line.text for line in view.lines] == ["debug = False"]
    assert view.lang == "python"


async def test_bash_的卡片可以只從_log_重建(workspace):
    from harness_core.core.tools.presentation import TerminalResult

    ctx, agent, _ = await run_with(
        workspace, [tool_turn("c1", "bash", '{"command":"echo hi"}'), say("好")]
    )
    agent.followup(text_message("跑 echo", id="m1"))
    await agent.when_idle()

    view = replay_view(ctx, agent.session, "c1")

    assert isinstance(view, TerminalResult)
    assert view.exit_code == 0
    assert "hi" in view.output


async def test_write_的_diff_卡片可以只從_log_重建(workspace):
    from harness_core.core.tools.presentation import DiffResult

    ctx, agent, _ = await run_with(
        workspace,
        [tool_turn("c1", "write", '{"path":"new.txt","content":"你好"}'), say("好")],
    )
    agent.followup(text_message("寫個檔", id="m1"))
    await agent.when_idle()

    view = replay_view(ctx, agent.session, "c1")

    assert isinstance(view, DiffResult)
    assert view.diffs[0].new_text == "你好"
    assert view.diffs[0].old_text is None


async def test_list_的卡片可以只從_log_重建(workspace):
    from harness_core.core.tools.presentation import SearchResult

    ctx, agent, _ = await run_with(
        workspace, [tool_turn("c1", "list", '{"pattern":"*.py"}'), say("好")]
    )
    agent.followup(text_message("列檔案", id="m1"))
    await agent.when_idle()

    view = replay_view(ctx, agent.session, "c1")

    assert isinstance(view, SearchResult)
    assert view.total == 1
