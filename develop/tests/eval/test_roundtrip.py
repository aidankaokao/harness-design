"""匯出 ↔ 匯入必須是同一個格式。

**匯出是傾印，不是翻譯。** 一旦兩邊各自長出自己的解析器，去識別化、重跑、之後的
評測管線就會開始互相對不上，而且那種錯是靜默的——匯入端少讀一個欄位，重跑照跑，
只是跑的東西悄悄不一樣了。

所以這裡不手工造 JSONL，而是**真的存進去、真的匯出來、再讀回來**，比對兩條路徑
（直接讀事件 vs 走一趟檔案）抽出來的東西一不一樣。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId, SessionId
from harness_core.core.message import text_message
from harness_core.eval.transcript import from_events, from_jsonl
from harness_core.seams.llm.replay import ReplayAdapter

REPLAY = AgentOptions(provider="replay", model="m")


@pytest.fixture
def dirs(tmp_path):
    """工作區與狀態目錄**平行，不巢狀**——狀態落進工作區，agent 就能把資料庫讀走。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "config.py").write_text("debug = False\n", encoding="utf-8")
    return workspace, tmp_path / "state"


async def test_匯出再讀回來_跟直接讀事件一樣(dirs):
    workspace, state = dirs
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        state_dir=state,
    )
    ctx = await compose(config)
    ctx.llm.register(
        "replay",
        ReplayAdapter(
            [
                [
                    ToolCallDelta(
                        index=0,
                        call_id=CallId("c1"),
                        name="read",
                        arguments_delta='{"path":"config.py"}',
                    ),
                    FinishChunk(reason="tool-calls"),
                ],
                [TextDelta(text="debug 是關的"), FinishChunk(reason="stop")],
            ]
        ),
    )
    agent = await create_agent(ctx, config, "s1", options=REPLAY)
    agent.followup(text_message("debug 開著嗎", id="m1"))
    await agent.when_idle()

    direct = from_events(agent.session.header, list(agent.session.events))
    await ctx.persistence.flush(SessionId("s1"))
    lines = await ctx.persistence.export_jsonl(SessionId("s1"))
    restored = from_jsonl(lines)

    assert restored.prompts == direct.prompts == ("debug 開著嗎",)
    assert restored.turns == direct.turns
    assert restored.header == direct.header
    assert restored.model == direct.model

    await ctx.dispose()
