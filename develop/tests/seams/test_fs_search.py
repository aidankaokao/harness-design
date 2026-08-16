"""內容搜尋（`ctx.fs.search` 與 `grep` 工具）。

搜尋工具的價值在**縮小到該讀哪幾行**。所以這批測試的重點不只是「找得到」，更是
「找到的東西不會把 context 吃光」：跳過該跳的目錄、截斷過長的行、講出被截斷這件事。
"""

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
from harness_core.seams.fs.local import MAX_LINE_CHARS, LocalFileSystem
from harness_core.seams.fs.types import FsError
from harness_core.seams.llm.replay import ReplayAdapter
from harness_core.seams.world import ExecutionWorld

REPLAY = AgentOptions(provider="replay", model="m")


@pytest.fixture
def fs(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "cart.py").write_text(
        "def total(items):\n    return sum(i.price for i in items)\n", encoding="utf-8"
    )
    (tmp_path / "src" / "cart.ts").write_text("export function total() {}\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# 專案\ntotal 這個字也出現在這裡\n", encoding="utf-8")
    return LocalFileSystem(ExecutionWorld(workspace_root=tmp_path))


# ── 找得到 ──────────────────────────────────────────────────────────────


async def test_找得到並回行號(fs):
    matches, truncated = await fs.search("def total")

    assert truncated is False
    assert len(matches) == 1
    assert matches[0].path == "src/cart.py"
    assert matches[0].line == 1
    assert "def total" in matches[0].text


async def test_用_glob_限定檔名(fs):
    matches, _ = await fs.search("total", glob="*.py")

    assert {m.path for m in matches} == {"src/cart.py"}


async def test_用_path_限定目錄(fs):
    matches, _ = await fs.search("total", path="src")

    assert all(m.path.startswith("src/") for m in matches)


async def test_忽略大小寫(fs):
    assert await fs.search("TOTAL") == ([], False)

    matches, _ = await fs.search("TOTAL", case_insensitive=True)
    assert matches


async def test_壞掉的正規表達式說得清楚(fs):
    with pytest.raises(FsError, match="正規表達式"):
        await fs.search("([壞掉")


async def test_逃出工作區的路徑被擋下(fs):
    with pytest.raises(FsError, match="工作區"):
        await fs.search("x", path="../../etc")


# ── 不要把 context 吃光 ────────────────────────────────────────────────


async def test_跳過_node_modules_那類目錄(tmp_path):
    """這些目錄裡的東西不是使用者寫的，搜到了只會把真正的命中淹掉。"""
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("needle\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "COMMIT_EDITMSG").write_text("needle\n", encoding="utf-8")
    (tmp_path / "mine.py").write_text("needle\n", encoding="utf-8")
    fs = LocalFileSystem(ExecutionWorld(workspace_root=tmp_path))

    matches, _ = await fs.search("needle")

    assert [m.path for m in matches] == ["mine.py"]


async def test_過長的行會被截短(tmp_path):
    """壓縮過的 JS 是一行三百萬字元。不截的話，一筆命中就能把 context 吃光。"""
    (tmp_path / "min.js").write_text("x" * 5000 + "needle\n", encoding="utf-8")
    fs = LocalFileSystem(ExecutionWorld(workspace_root=tmp_path))

    matches, _ = await fs.search("needle")

    assert len(matches[0].text) == MAX_LINE_CHARS


async def test_二進位檔直接跳過(tmp_path):
    """搜到一堆亂碼比搜不到還糟。"""
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01needle\xff\xfe")
    (tmp_path / "ok.txt").write_text("needle\n", encoding="utf-8")
    fs = LocalFileSystem(ExecutionWorld(workspace_root=tmp_path))

    matches, _ = await fs.search("needle")

    assert [m.path for m in matches] == ["ok.txt"]


async def test_到上限就停而且說出來(tmp_path):
    """被截斷的結果被當成全部，模型會以為「只有這三筆」然後據此下結論。"""
    for index in range(10):
        (tmp_path / f"f{index}.txt").write_text("needle\n", encoding="utf-8")
    fs = LocalFileSystem(ExecutionWorld(workspace_root=tmp_path))

    matches, truncated = await fs.search("needle", limit=3)

    assert len(matches) == 3
    assert truncated is True


# ── grep 工具 ───────────────────────────────────────────────────────────


async def test_agent_搜得到(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "cart.py").write_text("def total():\n    pass\n", encoding="utf-8")
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        persistence=False,
        outbox=False,
        state_dir=tmp_path / "state",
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
                        name="grep",
                        arguments_delta='{"pattern":"def total"}',
                    ),
                    FinishChunk(reason="tool-calls"),
                ],
                [TextDelta(text="在 cart.py"), FinishChunk(reason="stop")],
            ]
        ),
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("total 定義在哪", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert result.data["is_error"] is False
    # 回的是「檔案:行號: 該行」，不是整個檔案——搜尋要縮小範圍，不是搬運內容
    assert "cart.py:1:" in result.data["content"][0]["text"]
    assert result.data["meta"]["total"] == 1


@pytest.mark.parametrize("glob", ["*.py", "**/*.py", "src/*.py", "cart.py"])
async def test_模型猜得出來的_glob_寫法都要吃(fs, glob):
    """**這是真實跑出來的 bug。**

    模型很自然會傳 `**/*.py`（那是別家搜尋工具的慣例），只拿檔名比對的話永遠不中，
    而它的反應是再試一次——實跑時連續三次空結果。工具的參數格式是模型猜的，
    猜得合理的寫法就該接受。
    """
    matches, _ = await fs.search("total", glob=glob)

    assert any(m.path == "src/cart.py" for m in matches), glob


async def test_glob_也能只比對檔名(fs):
    matches, _ = await fs.search("total", glob="cart.py")

    assert {m.path for m in matches} == {"src/cart.py"}
