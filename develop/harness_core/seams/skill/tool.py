"""[Consumer] skill 目錄（system prompt）與 ``skill`` 載入工具。

**兩個東西一起才叫漸進揭露**：目錄讓模型知道有什麼可用（便宜），工具讓它在需要時才
把正文拉進來（貴）。少了目錄，模型不知道有這些東西；少了工具，正文只能全塞進 prompt。
"""

from __future__ import annotations

from typing import Any

from ...core.context import Context, plugin
from ...core.prompt import section
from ...core.tools import define_tool, text_content
from ...core.tools.schema import object_schema
from .registry import SkillRegistry

CATALOG_ORDER = 400
"""排在人格之後、動態 context 之前。"""

CATALOG_HEADING = (
    "以下技能可用。任務符合某個技能的說明時，**先呼叫 `skill` 工具載入它的完整指引**，"
    "再開始動手；不要憑這裡的一句話就自己發揮。"
)


def catalog_text(skills: SkillRegistry) -> str:
    """把打開的 skill 畫成 prompt 裡的目錄。

    ⚠️ **一個都沒打開就回空字串**，而不是「（沒有可用技能）」。跟模型說一件不存在的事
    只是浪費 token，還可能讓它去想有沒有辦法弄一個出來。
    """
    entries = skills.catalog()
    if not entries:
        return ""
    lines = ["<available_skills>", CATALOG_HEADING, ""]
    for entry in entries:
        when = f"（{entry.when_to_use}）" if entry.when_to_use else ""
        lines.append(f"- {entry.name}：{entry.description}{when}")
    lines.append("</available_skills>")
    return "\n".join(lines)


def _skill_tool(skills: SkillRegistry):
    async def run(args: Any, _ctx: Any) -> Any:
        name = str(args.get("name") or "").strip()
        skill = skills.get(name)
        if skill is None:
            available = [s.name for s in skills.catalog()]
            # 把可用的列出來：模型拼錯名字時，這句話就是它自我修正的全部依據。
            return {
                "name": name,
                "found": False,
                "body": f"沒有可用的技能 '{name}'。目前可用：{available or '（一個都沒有）'}",
            }
        return {
            "name": skill.name,
            "found": True,
            "body": skill.body,
            "directory": str(skill.directory) if skill.directory else "",
        }

    return define_tool(
        name="skill",
        description=(
            "載入一個技能的完整指引。任務點名或明顯符合某個技能時，"
            "用技能清單裡的**確切名稱**呼叫它，然後照著它說的做。"
        ),
        parameters=object_schema(
            {"name": {"type": "string", "description": "技能清單裡的確切名稱"}},
            required=["name"],
        ),
        output_schema=object_schema(
            {
                "name": {"type": "string"},
                "found": {"type": "boolean"},
                "body": {"type": "string"},
                "directory": {"type": "string"},
            },
            required=["name", "found", "body"],
        ),
        execute=run,
        render=lambda _args, value: text_content(value["body"]),
        # 純讀取記憶體裡的目錄，沒有副作用。
        is_concurrency_safe=lambda _args: True,
    )


@plugin("tools", "system_prompt", "skills")
def skill_tool_plugin(ctx: Context, config: Any = None) -> None:
    """註冊 ``skill`` 工具與 system prompt 裡的技能目錄。

    ⚠️ 目錄的文字是**每次組裝才求值**的（`section` 收的是函式），所以使用者在設定頁
    打開一個 skill，下一個 step 就看得到——不必重開 agent。但求值必須是同步的、不能碰
    磁碟，所以它讀的是 `ctx.skills` 的記憶體快照。

    :param ctx: 這個插件的 context。
    :param config: 沒有用到。
    """
    ctx.tools.register(_skill_tool(ctx.skills))
    ctx.system_prompt.section(
        section(
            "skills",
            CATALOG_ORDER,
            lambda _actx: catalog_text(ctx.skills),
        )
    )


__all__ = ["CATALOG_HEADING", "CATALOG_ORDER", "catalog_text", "skill_tool_plugin"]
