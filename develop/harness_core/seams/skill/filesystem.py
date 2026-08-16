"""[Service Provider] 從目錄讀 `SKILL.md`。

掃描的形狀跟公開慣例一致，所以網路上現成的 skill 直接放進去就能用：

```
<root>/
├── pdf-report/
│   ├── SKILL.md          ← frontmatter + 正文
│   └── scripts/…         ← 隨附資源（見下面的 ⚠️）
└── code-review/
    └── SKILL.md
```

目錄名不必等於 `name`——以 frontmatter 裡的 `name` 為準，跟其他實作一致。

⚠️ **不掃工作區。** 工作區是 agent 寫得到的地方，掃它等於「agent 寫一份 SKILL.md 就能
對自己下指令」。預設關閉擋得住自動生效，但少一條路本來就比多一條好。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ...core.context import Context, plugin
from .types import Skill, SkillError, SkillProblem, SkillProvider, is_skill_name

logger = logging.getLogger(__name__)

SKILL_FILE = "SKILL.md"
MAX_DESCRIPTION_CHARS = 1024
"""description 會進 system prompt，所以它有上限。

一份 skill 把整篇說明塞進 description，就把漸進揭露整個抵銷掉了——而且是**安靜地**
抵銷，因為它看起來完全正常。
"""


@dataclass(frozen=True, slots=True)
class FileSkillsConfig:
    """一個 skill 目錄。"""

    root: Path
    source: str = "user"
    rank: int = 500
    """同名時數字小的贏。使用者安裝的應該蓋過內建的。"""


class FileSkillProvider(SkillProvider):
    """掃一個目錄底下的 `SKILL.md`。"""

    def __init__(self, settings: FileSkillsConfig) -> None:
        self._settings = settings

    @property
    def source(self) -> str:
        return self._settings.source

    async def discover(self):
        return await asyncio.to_thread(self._scan)

    def _scan(self) -> tuple[tuple[Skill, ...], tuple[SkillProblem, ...]]:
        root = self._settings.root
        if not root.is_dir():
            # 目錄不存在不是錯誤——使用者還沒裝任何 skill 而已。
            return (), ()

        skills: list[Skill] = []
        problems: list[SkillProblem] = []
        for entry in sorted(root.iterdir()):
            path = entry / SKILL_FILE
            if not path.is_file():
                continue
            try:
                skills.append(self._parse(path, entry))
            except SkillError as exc:
                # 一份壞掉不該讓其他的跟著消失，但也不能靜默——收集起來給設定頁看。
                logger.warning("skill %s 讀不進來：%s", path, exc)
                problems.append(SkillProblem(path=str(path), reason=str(exc)))
        return tuple(skills), tuple(problems)

    def _parse(self, path: Path, directory: Path) -> Skill:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SkillError(f"讀不到檔案：{exc}") from exc

        front, body = split_frontmatter(text)
        if front is None:
            raise SkillError("沒有 YAML frontmatter（檔案開頭要是一行 ---）")
        try:
            data = yaml.safe_load(front) or {}
        except yaml.YAMLError as exc:
            raise SkillError(f"frontmatter 不是合法 YAML：{exc}") from exc
        if not isinstance(data, dict):
            raise SkillError("frontmatter 要是一組 key: value")

        name = str(data.pop("name", "") or "").strip()
        description = str(data.pop("description", "") or "").strip()
        if not name or not description:
            raise SkillError("frontmatter 至少要有 name 與 description")
        if not is_skill_name(name):
            raise SkillError(f"name '{name}' 不是 kebab-case（只能小寫字母、數字、連字號）")
        if len(description) > MAX_DESCRIPTION_CHARS:
            raise SkillError(
                f"description {len(description)} 字，超過 {MAX_DESCRIPTION_CHARS}"
                "（它會進 system prompt，長說明請放正文）"
            )

        when = str(data.pop("when-to-use", "") or data.pop("whenToUse", "") or "").strip()
        return Skill(
            name=name,
            description=description,
            body=body.strip(),
            when_to_use=when,
            source=self._settings.source,
            directory=directory,
            metadata=data,
        )


def split_frontmatter(text: str) -> tuple[str | None, str]:
    """把 `---` 包起來的 frontmatter 跟正文切開。

    :param text: 整個檔案。
    :returns: ``(frontmatter 文字或 None, 正文)``。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return "\n".join(lines[1:index]), "\n".join(lines[index + 1 :])
    # 只有開頭那條線、沒有結尾：這是壞掉的檔案，不是「沒有 frontmatter」。
    return None, text


@plugin("skills")
def file_skills_plugin(ctx: Context, config: Any = None) -> None:
    """把一個 skill 目錄註冊成來源。

    :param ctx: 這個插件的 context。
    :param config: :class:`FileSkillsConfig`。
    """
    settings = config if isinstance(config, FileSkillsConfig) else _coerce(config)
    ctx.skills.register_provider(
        settings.source, FileSkillProvider(settings), rank=settings.rank
    )


def _coerce(config: Any) -> FileSkillsConfig:
    settings = config or {}
    root = settings.get("root")
    if not root:
        raise SkillError("skill 目錄要指定 root")
    return FileSkillsConfig(
        root=Path(root),
        source=settings.get("source", "user"),
        rank=settings.get("rank", 500),
    )


__all__ = [
    "MAX_DESCRIPTION_CHARS",
    "SKILL_FILE",
    "FileSkillProvider",
    "FileSkillsConfig",
    "file_skills_plugin",
    "split_frontmatter",
]
