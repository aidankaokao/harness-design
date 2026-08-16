"""[Service Definition] Skill 接縫（``ctx.skills``）。

**註冊表型**：skill 可以來自內建、使用者安裝、之後的 skill hub 下載，而且要並存——
「用哪一個」是使用者的業務決定。

## 什麼是 skill

一份 `SKILL.md`：YAML frontmatter 宣告 `name` 與 `description`，正文是給模型看的指引。
這是公開的 Agent Skills 慣例（Claude Code 與 dsh 都用它），所以網路上現成的 skill 可以
直接放進來。

```markdown
---
name: pdf-report
description: 產生 PDF 報表時使用——版面、字體、頁碼的既定作法
---

# 產 PDF 報表
...
```

## ⚠️ 漸進揭露：只有 name 與 description 進 system prompt

正文**不會**進 prompt，要模型自己呼叫 `skill` 工具才載入。這不是省磁碟——skill 檔案很小，
討論磁碟沒有意義——是**省模型的 context**：三十個 skill 的正文全塞進去，等於每一次請求
都付一次全部領域知識的錢，而且真正相關的那一份會被淹沒。

所以 provider 一次把正文讀進記憶體是可以的；控制的是**什麼東西進得了請求**。

## ⚠️ 預設全部關閉

新發現的 skill 一律是關的，要使用者明確打開。這**不只是偏好，是一道防線**：skill 的正文
會進 system prompt，等於「誰能寫 SKILL.md，誰就能對模型下指令」。預設關閉的話，就算有人
（或 agent 自己）在被掃描的目錄裡放了一份，也要有人按下去才會生效。
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
"""kebab-case。跟 dsh 與公開慣例一致，這樣現成的 skill 不必改名。"""


class SkillError(RuntimeError):
    """skill 讀不進來，或名稱不合法。"""


def is_skill_name(name: str) -> bool:
    """這個名字合不合法。

    :param name: 候選名稱。
    :returns: 合法為 ``True``。
    """
    return bool(SKILL_NAME.match(name))


@dataclass(frozen=True, slots=True)
class Skill:
    """一份載入好的 skill。"""

    name: str
    description: str
    """一句話說明**什麼時候該用它**。這句話是唯一會進 system prompt 的內容，
    所以它決定模型找不找得到這個 skill——寫成「PDF 工具」沒用，要寫「產 PDF 報表時使用」。"""
    body: str
    """正文（frontmatter 之後的 markdown）。要呼叫 `skill` 工具才會給模型看。"""
    when_to_use: str = ""
    source: str = "builtin"
    """哪裡來的：``builtin``（跟著程式出貨）或 ``user``（使用者安裝）。"""
    directory: Path | None = None
    """skill 所在的目錄。有隨附腳本時，正文會用相對路徑引用它們。"""
    metadata: dict = field(default_factory=dict)
    """frontmatter 裡其餘的欄位，原樣保留。

    現成的 skill 常帶 `allowed-tools`、`license`、`version` 這些——**我們現在不解讀**，
    但也不丟掉：丟掉的話之後要支援就得叫使用者重裝一次。"""


@dataclass(frozen=True, slots=True)
class SkillSummary:
    """給 prompt 目錄與設定頁用的中繼資料，**不含正文**。"""

    name: str
    description: str
    when_to_use: str = ""
    source: str = "builtin"
    enabled: bool = False
    has_resources: bool = False
    """目錄裡除了 SKILL.md 還有別的檔案（腳本、範本）。

    ⚠️ 目前這些檔案**agent 拿不到**——skill 目錄在工作區外面，而 `read`/`bash` 只看得到
    工作區。純指引的 skill 完全可用；帶腳本的還缺一個「資源怎麼給」的決定。"""


@dataclass(frozen=True, slots=True)
class SkillProblem:
    """一份讀不進來的 skill。

    **不讓它變成啟動失敗**：被掃描的目錄裡有第三方檔案，一份壞掉就開不了機是更糟的
    行為。但也**不能靜默跳過**——所以它被收集起來，設定頁看得到。
    """

    path: str
    reason: str


class SkillProvider(ABC):
    """skill 從哪裡來。"""

    @property
    @abstractmethod
    def source(self) -> str:
        """這個來源的標籤，會顯示在設定頁上。"""

    @abstractmethod
    async def discover(self) -> tuple[tuple[Skill, ...], tuple[SkillProblem, ...]]:
        """掃出這個來源目前有哪些 skill。

        **同時回傳讀不進來的那些。** 只回成功的話，使用者放了一份 frontmatter 打錯的
        skill，症狀會是「它就是沒出現」——那是最難查的一種。

        :returns: ``(讀好的, 讀不進來的)``。
        """


__all__ = [
    "SKILL_NAME",
    "Skill",
    "SkillError",
    "SkillProblem",
    "SkillProvider",
    "SkillSummary",
    "is_skill_name",
]
