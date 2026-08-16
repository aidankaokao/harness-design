"""[Service Definition] ``ctx.skills``——skill 註冊表。

合併各 provider 掃到的東西、處理同名、記住哪些被打開了。
"""

from __future__ import annotations

import logging
from typing import Any

from ...core.context import Service
from ...core.disposable import Disposer, once
from .types import Skill, SkillError, SkillProblem, SkillProvider, SkillSummary

logger = logging.getLogger(__name__)


class SkillRegistry(Service):
    """按名稱合併的 skill 目錄（``ctx.skills``）。

    ⚠️ **掃描結果是快取的。** prompt section 不能做 IO（它在組裝時同步求值），所以
    目錄必須是記憶體裡的快照——`refresh()` 是唯一會碰磁碟的地方。
    """

    name = "skills"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._providers: dict[str, tuple[SkillProvider, int]] = {}
        self._skills: dict[str, Skill] = {}
        self._problems: list[SkillProblem] = []

    # ⚠️ **這裡沒有 start()。** provider 是插件註冊的，而它們宣告 inject 了 "skills"，
    # 所以一定在這個 Service 掛好**之後**才掛上——在 start() 裡掃只會掃到空的。
    # 掃描由組裝端在 ctx.start() 之後呼叫一次（見 app/compose.py）。

    # ── provider ────────────────────────────────────────────────────────

    def register_provider(
        self, name: str, provider: SkillProvider, *, rank: int = 500
    ) -> Disposer:
        """註冊一個來源。

        :param name: 來源的識別名。
        :param provider: 實作。
        :param rank: 同名 skill 時**數字小的贏**。使用者安裝的要蓋過內建的，
            所以使用者用比較小的 rank。
        :returns: 取消註冊用的冪等 Disposer。
        :raises SkillError: 這個名稱已經被佔用。
        """
        if name in self._providers:
            raise SkillError(f"skill 來源 '{name}' 已經註冊過了")
        self._providers[name] = (provider, rank)

        def unregister() -> None:
            if self._providers.get(name, (None, 0))[0] is provider:
                del self._providers[name]

        return self.ctx.effect(once(unregister))

    async def refresh(self) -> None:
        """重掃所有來源。

        同名時 rank 小的贏；rank 一樣就先註冊的贏。**衝突會記一筆 log**——兩份同名
        skill 靜默地只生效一份，是那種「我明明裝了」的客訴來源。
        """
        merged: dict[str, tuple[Skill, int]] = {}
        problems: list[SkillProblem] = []
        for name, (provider, rank) in self._providers.items():
            try:
                found, bad = await provider.discover()
            except Exception as exc:  # provider 壞掉不該讓整個 harness 起不來
                logger.exception("skill 來源 '%s' 掃描失敗", name)
                problems.append(SkillProblem(path=name, reason=str(exc)))
                continue
            problems.extend(bad)
            for skill in found:
                existing = merged.get(skill.name)
                if existing is None or rank < existing[1]:
                    if existing is not None:
                        logger.warning(
                            "skill '%s' 有兩份，用 %s 的那份", skill.name, skill.source
                        )
                    merged[skill.name] = (skill, rank)
                else:
                    logger.warning(
                        "skill '%s' 有兩份，忽略 %s 的那份", skill.name, skill.source
                    )
        self._skills = {name: skill for name, (skill, _) in sorted(merged.items())}
        self._problems = problems
        self.ctx.emit("skills/changed")

    # ── 讀 ──────────────────────────────────────────────────────────────

    def summaries(self) -> list[SkillSummary]:
        """全部掃到的 skill（含關掉的），給設定頁用。"""
        enabled = self._enabled_names()
        return [
            SkillSummary(
                name=skill.name,
                description=skill.description,
                when_to_use=skill.when_to_use,
                source=skill.source,
                enabled=skill.name in enabled,
                has_resources=_has_resources(skill),
            )
            for skill in self._skills.values()
        ]

    def catalog(self) -> list[SkillSummary]:
        """**打開的那些**，給 system prompt 的目錄用。

        同步而且不做 IO——prompt section 在組裝時求值，那裡不能碰磁碟。
        """
        return [s for s in self.summaries() if s.enabled]

    def get(self, name: str) -> Skill | None:
        """拿一份完整的 skill（含正文）。

        :param name: skill 名稱。
        :returns: skill；不存在**或沒被打開**時為 ``None``。

        沒打開的一律當作不存在——不然「關掉」就只是不列出來，模型照樣叫得動。
        """
        if name not in self._enabled_names():
            return None
        return self._skills.get(name)

    def problems(self) -> list[SkillProblem]:
        """讀不進來的那些。"""
        return list(self._problems)

    def _enabled_names(self) -> frozenset[str]:
        if not self.ctx.has("settings"):
            # 沒有設定層就一個都不開。**預設關閉是安全屬性**，不是可以退讓的預設值。
            return frozenset()
        return frozenset(self.ctx.settings.enabled_skills())


NOT_RESOURCES = frozenset(
    {"SKILL.md", "LICENSE", "LICENSE.txt", "NOTICE", "NOTICE.md", "README.md"}
)
"""這些不算「agent 用得到的資源」。

授權與出處檔是**給人看的**。把它們算進去的話，每一份好好標了授權的技能都會被標成
「有隨附檔案」——那個警告是給「帶了腳本但 agent 拿不到」用的，濫用就沒人會理它了。
"""


def _has_resources(skill: Skill) -> bool:
    if skill.directory is None:
        return False
    try:
        return any(p.name not in NOT_RESOURCES for p in skill.directory.iterdir())
    except OSError:
        return False


__all__ = ["SkillRegistry"]
