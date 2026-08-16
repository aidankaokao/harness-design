"""工作區位置：模型不知道根在哪，就會照字面把 `workspace/x.py` 讀成兩層。

這是**實跑抓到的**：使用者說「檢查 workspace/cart.py」，而 workspace/ 本身就是根，
模型連續猜錯四次，中間還發了兩封通知說檔案遺失。
"""

from pathlib import Path

from harness_core.app.compose import compose
from harness_core.app.config import AppConfig
from harness_core.plugins.workspace_context import workspace_text


def test_講出絕對路徑與相對規則():
    text = workspace_text("/tmp/ws")

    assert "/tmp/ws" in text
    assert "相對" in text


async def test_進得了_system_prompt(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = await compose(
        AppConfig(
            workspace=workspace,
            provider="replay",
            model="m",
            routes={},
            persistence=False,
            outbox=False,
            compaction=False,
            state_dir=tmp_path / "state",
        )
    )

    system = (await ctx.system_prompt.assemble()).system or ""

    assert str(workspace.resolve()) in system
    await ctx.dispose()


async def test_排在身分之後人格之前(tmp_path):
    """位置資訊是讀所有後續指示的前提，要早講。"""
    from harness_core.core.prompt import HARNESS_IDENTITY_ORDER, PERSONA_ORDER
    from harness_core.plugins.workspace_context import WORKSPACE_ORDER

    assert HARNESS_IDENTITY_ORDER < WORKSPACE_ORDER < PERSONA_ORDER
