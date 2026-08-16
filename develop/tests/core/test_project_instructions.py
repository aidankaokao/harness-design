"""AGENTS.md：專案自己的規則跟著工作區走。

重心在**它不能把 agent 弄壞**——這份檔案的內容是使用者寫的，harness 只是把它貼進
system prompt，所以「內容裡剛好有 harness 的語法」是一定會發生的事。
"""

import pytest

from harness_core.app.compose import compose
from harness_core.app.config import AppConfig
from harness_core.core.prompt import PromptError
from harness_core.plugins.project_instructions import (
    PROJECT_ORDER,
    ProjectInstructionsConfig,
    _Instructions,
    render_instructions,
)


async def build(tmp_path, **kw):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return await compose(
        AppConfig(
            workspace=workspace,
            provider="replay",
            model="m",
            routes={},
            persistence=False,
            outbox=False,
            compaction=False,
            state_dir=tmp_path / "state",
            **kw,
        )
    )


async def system_of(ctx) -> str:
    return (await ctx.system_prompt.assemble()).system or ""


# ── 載入 ────────────────────────────────────────────────────────────────


async def test_內容進得了_system_prompt(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "AGENTS.md").write_text("報告一律寫繁體中文。", encoding="utf-8")

    ctx = await build(tmp_path)
    try:
        system = await system_of(ctx)
        assert "報告一律寫繁體中文" in system
        assert "AGENTS.md" in system  # 要講來源，模型才知道去哪讀完整的
    finally:
        await ctx.dispose()


async def test_沒有檔案就沒有這一段(tmp_path):
    ctx = await build(tmp_path)
    try:
        assert "專案說明" not in await system_of(ctx)
    finally:
        await ctx.dispose()


async def test_可以關掉(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "AGENTS.md").write_text("不要載入我", encoding="utf-8")

    ctx = await build(tmp_path, project_instructions=False)
    try:
        assert "不要載入我" not in await system_of(ctx)
    finally:
        await ctx.dispose()


async def test_只載第一個找到的(tmp_path):
    """兩個都載的話同一套規則會進去兩次，而重複會讓模型以為那件事特別重要。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("這一份", encoding="utf-8")
    (workspace / "CLAUDE.md").write_text("那一份", encoding="utf-8")

    ctx = await build(tmp_path)
    try:
        system = await system_of(ctx)
        assert "這一份" in system and "那一份" not in system
    finally:
        await ctx.dispose()


async def test_找不到_AGENTS_就用_CLAUDE(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "CLAUDE.md").write_text("那一份", encoding="utf-8")

    ctx = await build(tmp_path)
    try:
        assert "那一份" in await system_of(ctx)
    finally:
        await ctx.dispose()


# ── ⚠️ 它是內容，不是模板 ───────────────────────────────────────────────


async def test_內容裡的變數樣式不會讓_assemble_爆掉(tmp_path):
    """**沒有這一步 agent 直接跑不動。**

    ``{{name}}`` 是 system prompt 的變數語法，而沒註冊的變數會讓 assemble 大聲失敗
    ——那是對 harness 自己的段落才正確的行為。使用者的 markdown 只是剛好長那樣。
    """
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "AGENTS.md").write_text(
        "範本裡用 {{user_name}} 代表使用者。", encoding="utf-8"
    )

    ctx = await build(tmp_path)
    try:
        system = await system_of(ctx)
        assert "user_name" in system  # 看得出原本寫了什麼
        assert "{{user_name}}" not in system  # 但不再是變數
    finally:
        await ctx.dispose()


async def test_harness_自己的段落照樣會大聲失敗(tmp_path):
    """對照組：中和只發生在專案說明上，不是把變數機制關掉。"""
    from harness_core.core.prompt import section

    ctx = await build(tmp_path)
    try:
        ctx.system_prompt.section(section("壞的", 300, "引用了 {{nope}}"))
        with pytest.raises(PromptError, match="nope"):
            await ctx.system_prompt.assemble()
    finally:
        await ctx.dispose()


# ── 上限與更新 ──────────────────────────────────────────────────────────


def test_太長就截斷而且說出來(tmp_path):
    """這一段**每一次請求都會重送**，截了不講就會變成看不見的固定成本。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("甲" * 5000, encoding="utf-8")

    state = _Instructions(workspace, ProjectInstructionsConfig(max_bytes=300))
    state.reload()

    assert "⚠️" in state.text and "read AGENTS.md" in state.text
    assert len(state.text) < 1000


def test_檔案變了才重讀(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    path = workspace / "AGENTS.md"
    path.write_text("第一版", encoding="utf-8")

    state = _Instructions(workspace, ProjectInstructionsConfig())
    state.reload()
    first = state.text
    state.reload()
    assert state.text is first  # 沒變就連字串都不重建

    path.write_text("第二版的規則", encoding="utf-8")
    state.reload()
    assert "第二版" in state.text


def test_檔案被刪掉就整段消失(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    path = workspace / "AGENTS.md"
    path.write_text("暫時的規則", encoding="utf-8")

    state = _Instructions(workspace, ProjectInstructionsConfig())
    state.reload()
    assert state.text

    path.unlink()
    state.reload()
    assert state.text == ""


def test_目錄同名不算(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "AGENTS.md").mkdir(parents=True)

    state = _Instructions(workspace, ProjectInstructionsConfig())
    state.reload()

    assert state.text == ""


# ── 框架 ────────────────────────────────────────────────────────────────


def test_空檔案不產生段落():
    assert render_instructions("AGENTS.md", "   \n") == ""


def test_講明它不是系統指示():
    """工作區是 agent 自己寫得到的地方，clone 來的專案更是陌生人寫的。"""
    text = render_instructions("AGENTS.md", "規則")

    assert "不是系統指示" in text
    assert "衝突" in text


def test_排在所有內建段落之後():
    """它是最不穩定的一段，放最後才不會弄髒前面的 prompt cache。"""
    from harness_core.core.prompt import TOOL_GUIDANCE_ORDER

    assert TOOL_GUIDANCE_ORDER < PROJECT_ORDER
