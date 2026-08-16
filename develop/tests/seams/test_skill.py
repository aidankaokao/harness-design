"""Skill 接縫（`ctx.skills`）：掃描、漸進揭露、預設關閉。

這批測試的兩個重心：

1. **預設關閉是安全屬性**，不是偏好。skill 正文會進 system prompt，等於「誰能寫
   SKILL.md 誰就能對模型下指令」。
2. **只有 name 與 description 進 prompt**。正文洩進 prompt 的話，漸進揭露就整個垮了
   ——而且是安靜地垮，因為功能看起來完全正常。
"""

import pytest

from harness_core.app.compose import compose
from harness_core.app.config import AppConfig
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.seams.llm.replay import ReplayAdapter
from harness_core.seams.skill.filesystem import (
    MAX_DESCRIPTION_CHARS,
    FileSkillProvider,
    FileSkillsConfig,
    split_frontmatter,
)
from harness_core.seams.skill.tool import catalog_text

REPLAY = AgentOptions(provider="replay", model="m")


def write_skill(root, name, *, description="做某件事時使用", body="# 標題\n內容", extra=""):
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}---\n\n{body}\n",
        encoding="utf-8",
    )
    return directory


@pytest.fixture
def dirs(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return workspace, tmp_path / "state"


# ── 掃描與剖析 ──────────────────────────────────────────────────────────


async def test_掃得到並剖析得出來(tmp_path):
    write_skill(tmp_path, "data-analysis", description="分析資料時使用", body="# 分析\n先看結構")

    found, problems = await FileSkillProvider(FileSkillsConfig(root=tmp_path)).discover()

    assert problems == ()
    assert found[0].name == "data-analysis"
    assert found[0].description == "分析資料時使用"
    assert "先看結構" in found[0].body
    assert "---" not in found[0].body  # frontmatter 不能留在正文裡


async def test_目錄名不必等於_name(tmp_path):
    """以 frontmatter 的 name 為準，跟公開慣例一致——現成的 skill 不必改目錄名。"""
    directory = tmp_path / "隨便取的資料夾"
    directory.mkdir()
    (directory / "SKILL.md").write_text(
        "---\nname: real-name\ndescription: x\n---\n本文\n", encoding="utf-8"
    )

    found, _ = await FileSkillProvider(FileSkillsConfig(root=tmp_path)).discover()

    assert found[0].name == "real-name"


async def test_額外的_frontmatter_欄位保留不解讀(tmp_path):
    """現成的 skill 常帶 allowed-tools / license / version。

    現在不解讀，但也不丟掉——丟掉的話之後要支援就得叫使用者重裝一次。
    """
    write_skill(tmp_path, "x", extra="license: MIT\nversion: 2\n")

    found, _ = await FileSkillProvider(FileSkillsConfig(root=tmp_path)).discover()

    assert found[0].metadata == {"license": "MIT", "version": 2}


async def test_沒有目錄不是錯誤(tmp_path):
    """使用者還沒裝任何 skill 而已。"""
    found, problems = await FileSkillProvider(
        FileSkillsConfig(root=tmp_path / "不存在")
    ).discover()

    assert found == () and problems == ()


# ── 壞掉的 skill ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, reason",
    [
        ("沒有 frontmatter 的檔案\n", "frontmatter"),
        ("---\nname: x\n---\n沒有 description\n", "description"),
        ("---\ndescription: 沒有 name\n---\n本文\n", "name"),
        ("---\nname: Bad_Name\ndescription: x\n---\n本文\n", "kebab-case"),
        ("---\nname: x\ndescription: [壞掉\n---\n本文\n", "YAML"),
        ("---\nname: x\ndescription: y\n本文沒有結尾線\n", "frontmatter"),
    ],
)
async def test_壞掉的一份不會拖垮其他的(tmp_path, text, reason):
    """被掃描的目錄裡有第三方檔案，一份壞掉就開不了機是更糟的行為。

    但也不能靜默跳過——收集起來讓設定頁看得到。
    """
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "SKILL.md").write_text(text, encoding="utf-8")
    write_skill(tmp_path, "good")

    found, problems = await FileSkillProvider(FileSkillsConfig(root=tmp_path)).discover()

    assert [s.name for s in found] == ["good"]
    assert len(problems) == 1 and reason in problems[0].reason


async def test_description_太長被擋掉(tmp_path):
    """把整篇說明塞進 description，就把漸進揭露整個抵銷掉了——而且是安靜地抵銷。"""
    write_skill(tmp_path, "x", description="長" * (MAX_DESCRIPTION_CHARS + 1))

    found, problems = await FileSkillProvider(FileSkillsConfig(root=tmp_path)).discover()

    assert found == ()
    assert "system prompt" in problems[0].reason


def test_只有開頭那條線算壞掉不算沒有():
    front, _ = split_frontmatter("---\nname: x\n本文\n")
    assert front is None


# ── 註冊表 ──────────────────────────────────────────────────────────────


async def build(dirs, script=(), **kw):
    workspace, state = dirs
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
        state_dir=state,
        **kw,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(list(script)))
    return ctx, config


async def test_內建的_skill_掃得到(dirs):
    ctx, _ = await build(dirs)

    names = [s.name for s in ctx.skills.summaries()]

    assert "data-analysis" in names and "report-writing" in names


async def test_預設全部關閉(dirs):
    """**這不只是偏好，是一道防線。**"""
    ctx, _ = await build(dirs)

    assert all(not s.enabled for s in ctx.skills.summaries())
    assert ctx.skills.catalog() == []


async def test_關著的_skill_連拿都拿不到(dirs):
    """不然「關掉」就只是不列出來，模型照樣叫得動。"""
    ctx, _ = await build(dirs)

    assert ctx.skills.get("data-analysis") is None


async def test_打開之後拿得到(dirs):
    ctx, _ = await build(dirs)

    await ctx.settings.set_skill_enabled("data-analysis", True)

    skill = ctx.skills.get("data-analysis")
    assert skill is not None and skill.body


async def test_使用者安裝的蓋過內建的(dirs):
    """同名時使用者的優先——不然裝了自己的版本卻沒生效，而且沒有任何提示。"""
    workspace, state = dirs
    write_skill(state / "skills", "data-analysis", description="我自己的版本")
    ctx, _ = await build(dirs)

    entry = next(s for s in ctx.skills.summaries() if s.name == "data-analysis")

    assert entry.source == "user"
    assert entry.description == "我自己的版本"


async def test_丟進去之後_refresh_就看得到(dirs):
    workspace, state = dirs
    ctx, _ = await build(dirs)
    before = len(ctx.skills.summaries())

    write_skill(state / "skills", "新裝的")
    write_skill(state / "skills", "brand-new")
    await ctx.skills.refresh()

    assert len(ctx.skills.summaries()) == before + 1  # 「新裝的」不是 kebab-case


# ── 漸進揭露 ────────────────────────────────────────────────────────────


async def test_只有_description_進_system_prompt(dirs):
    """**正文洩進 prompt，漸進揭露就整個垮了**——而且是安靜地垮。"""
    ctx, _ = await build(dirs)
    await ctx.settings.set_skill_enabled("data-analysis", True)

    assembly = await ctx.system_prompt.assemble()
    system = assembly.system or ""
    body = ctx.skills.get("data-analysis").body

    assert "data-analysis" in system
    # 只在正文出現、不在 description 出現的句子——它進了 prompt 就代表正文洩漏了
    assert "順序不能顛倒" in body
    assert "順序不能顛倒" not in system


async def test_一個都沒開就完全不提_skill(dirs):
    """跟模型說一件不存在的事只是浪費 token，還可能讓它去想有沒有辦法弄一個出來。"""
    ctx, _ = await build(dirs)

    assert catalog_text(ctx.skills) == ""
    assert "available_skills" not in (await ctx.system_prompt.assemble()).system


async def test_打開之後下一個_step_就看得到不必重開_agent(dirs):
    ctx, _ = await build(dirs)
    assert "available_skills" not in (await ctx.system_prompt.assemble()).system

    await ctx.settings.set_skill_enabled("report-writing", True)

    assert "available_skills" in (await ctx.system_prompt.assemble()).system


# ── 工具 ────────────────────────────────────────────────────────────────


def call(name: str, arguments: str) -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId("c1"), name=name, arguments_delta=arguments),
        FinishChunk(reason="tool-calls"),
    ]


async def test_agent_載得到正文(dirs):
    from harness_core.app.compose import create_agent
    from harness_core.core.message import text_message

    ctx, config = await build(
        dirs,
        [
            call("skill", '{"name":"report-writing"}'),
            [TextDelta(text="我照著寫"), FinishChunk(reason="stop")],
        ],
    )
    await ctx.settings.set_skill_enabled("report-writing", True)
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("幫我寫份報告", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert result.data["is_error"] is False
    assert "結論先行" in result.data["content"][0]["text"] or "結論" in result.data["content"][0]["text"]


async def test_叫一個沒開的_skill_會拿到可用清單(dirs):
    """模型拼錯名字時，這句話就是它自我修正的全部依據。"""
    from harness_core.app.compose import create_agent
    from harness_core.core.message import text_message

    ctx, config = await build(
        dirs,
        [
            call("skill", '{"name":"data-analysis"}'),
            [TextDelta(text="那我自己來"), FinishChunk(reason="stop")],
        ],
    )
    await ctx.settings.set_skill_enabled("report-writing", True)
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("分析一下", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    text = result.data["content"][0]["text"]
    assert "沒有可用的技能" in text and "report-writing" in text
