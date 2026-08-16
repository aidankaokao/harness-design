"""System prompt 組裝（``ctx.system_prompt``）。

**每個 step 重跑一次**，不是 session 開始時跑一次存起來。所以熱裝工具、restrict
生效、進出 plan mode，下一個 step 自動反映——不需要寫任何「通知 prompt 更新」的
程式碼，註冊 / dispose 就是全部。

代價是 :meth:`SystemPrompt.assemble` **不能做 IO**。需要外部資料就在別處讀好快取，
這裡只讀記憶體。

Section 與 Context 的分工由**「兩次請求之間會不會不一樣」**決定，不是由「重不重要」
決定：

* **section** → 進 system prompt。靜態的（人格、工具指引、輸出格式）
* **context** → 進對話 log。動態的（時間、git branch、檔案變更通知）

放錯邊的代價是錢：system prompt 是 prompt cache 的前綴，裡面塞一個每秒都變的時間戳，
**它後面所有 token 的快取全部作廢**。時間戳本身 20 token 可忽略，被它害到的 5000
token 才是帳單。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence, Union

from .context import Service
from .conversation import ToolSchema
from .disposable import Disposer
from .scope import ScopeKey, ScopedList, ScopedRegistry

_VARIABLE_PATTERN = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")
_VALID_VARIABLE = re.compile(r"^[a-z][a-z0-9_]*$")

HARNESS_IDENTITY_ORDER = -100
"""慣例：harness 身分排最前面。"""
PERSONA_ORDER = 0
"""慣例：部署的人格。"""
TOOL_GUIDANCE_ORDER = 100
"""慣例：工具使用指引。**越穩定的越前面**，因為前綴才吃得到 prompt cache。"""


class PromptError(ValueError):
    """組裝失敗，或註冊無效。"""


@dataclass(frozen=True, slots=True)
class AssembleContext:
    """一次組裝的脈絡。"""

    scope: ScopeKey | None = None
    """哪個 scope 的貢獻參與。``None`` 表示只有 global。"""
    agent: Any = None
    """發起這次組裝的 agent，供 provider 取用。"""


TextProvider = Union[str, Callable[[AssembleContext], str]]
"""靜態文字，或每次組裝時求值的函式。**不可以做 IO**。"""


@dataclass(frozen=True, slots=True)
class PromptSection:
    """system prompt 的一段。"""

    name: str
    order: int
    """升冪串接。"""
    text: TextProvider
    complete: bool = False
    """「我就是完整的 system prompt，其他 section 都別出現。」

    用在完整複製既有產品的 prompt。組裝**照跑**（工具、context、變數仍要解析），只是
    最後把 system 換成這一段。兩個 complete 就報錯。
    """


@dataclass(frozen=True, slots=True)
class PromptContext:
    """動態 context。物化成對話 log 裡的一則訊息，**不進 system prompt**。"""

    name: str
    order: int
    text: TextProvider


ToolProvider = Callable[[AssembleContext], Sequence[ToolSchema]]
"""貢獻本次組裝可見的工具 schema。"""

VariableProvider = Callable[[AssembleContext], str | None]
"""提供一個 ``{{變數}}`` 的值。"""


@dataclass(frozen=True, slots=True)
class PromptAssembly:
    """一次組裝的結果。"""

    system: str | None
    """渲染後的 system prompt；沒有任何 section 時為 ``None``。"""
    tools: tuple[ToolSchema, ...] = ()
    contexts: tuple[str, ...] = field(default=())
    """動態 context 的文字，依 order。由迴圈物化成 log 事件。"""


class SystemPrompt(Service):
    """prompt 輸入的註冊表（``ctx.system_prompt``）。

    四種註冊都適用 shadowing——所以「換 agent 人格」就是在該 scope 註冊一個同名的
    ``persona`` section。
    """

    name = "system_prompt"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._sections: ScopedRegistry[PromptSection] = ScopedRegistry()
        self._contexts: ScopedRegistry[PromptContext] = ScopedRegistry()
        self._variables: ScopedRegistry[VariableProvider] = ScopedRegistry()
        self._tools: ScopedList[ToolProvider] = ScopedList()

    # ── 註冊 ────────────────────────────────────────────────────────────

    def section(self, section: PromptSection, scope: ScopeKey | None = None) -> Disposer:
        """註冊一段 system prompt。

        :param section: 要註冊的段落。
        :param scope: 註冊到哪個 scope；``None`` 表示 global。
        :returns: 取消註冊用的冪等 Disposer。
        :raises PromptError: 同一層已有同名段落，或 ``order`` 不是有限數。
        """
        if not isinstance(section.order, (int, float)) or section.order != section.order:
            raise PromptError(f"section '{section.name}' 的 order 必須是有限數")
        return self._register(self._sections, section.name, section, scope)

    def context(self, context: PromptContext, scope: ScopeKey | None = None) -> Disposer:
        """註冊一段動態 context。

        :param context: 要註冊的 context。
        :param scope: 註冊到哪個 scope。
        :returns: 取消註冊用的冪等 Disposer。
        :raises PromptError: 同一層已有同名 context。
        """
        return self._register(self._contexts, context.name, context, scope)

    def variable(
        self, name: str, provider: VariableProvider, scope: ScopeKey | None = None
    ) -> Disposer:
        """註冊一個 ``{{變數}}``。

        讓「註冊 section 的插件」與「提供變數值的插件」不用互相認識。

        :param name: 引用名稱，必須符合 ``[a-z][a-z0-9_]*``。
        :param provider: 每次組裝時求值。
        :param scope: 註冊到哪個 scope。
        :returns: 取消註冊用的冪等 Disposer。
        :raises PromptError: 名稱格式錯誤，或同一層已註冊。
        """
        if not _VALID_VARIABLE.match(name):
            raise PromptError(f"變數名稱 '{name}' 不符合 [a-z][a-z0-9_]*")
        return self._register(self._variables, name, provider, scope)

    def tools(self, provider: ToolProvider, scope: ScopeKey | None = None) -> Disposer:
        """註冊一個工具 schema 的提供者。

        :param provider: 每次組裝時求值。
        :param scope: 註冊到哪個 scope。
        :returns: 移除用的冪等 Disposer。
        """
        disposer = self._tools.add(provider, scope)
        self.ctx.emit("system-prompt/change")
        return self.ctx.effect(disposer)

    def _register(self, registry, name, value, scope):
        try:
            disposer = registry.register(name, value, scope)
        except ValueError as exc:
            raise PromptError(str(exc)) from None
        self.ctx.emit("system-prompt/change")
        return self.ctx.effect(disposer)

    # ── 組裝 ────────────────────────────────────────────────────────────

    async def assemble(self, context: AssembleContext | None = None) -> PromptAssembly:
        """組出這一個 step 的 prompt 輸入。

        :param context: 這次組裝的脈絡；省略表示 global 視角。
        :returns: 經過 ``system-prompt/assemble`` waterfall 之後的結果。
        :raises PromptError: 有多於一個 ``complete`` 段落，或 section 引用了取不到值
            的變數（**大聲失敗**，不靜默塞空字串）。
        """
        actx = context or AssembleContext()
        scope = actx.scope

        sections = sorted(
            (s for _, s in self._sections.entries(scope)), key=lambda s: s.order
        )
        complete = [s for s in sections if s.complete]
        if len(complete) > 1:
            names = ", ".join(s.name for s in complete)
            raise PromptError(f"只能有一個 complete section，收到：{names}")

        variables = dict(self._variables.entries(scope))
        rendered = [
            (s.name, self._render(_text_of(s.text, actx), variables, actx, s.name))
            for s in (complete or sections)
        ]
        body = "\n\n".join(text for _, text in rendered if text)

        contexts = sorted(
            (c for _, c in self._contexts.entries(scope)), key=lambda c: c.order
        )
        context_texts = tuple(
            text for c in contexts if (text := _text_of(c.text, actx))
        )

        schemas: list[ToolSchema] = []
        for provider in self._tools.all(scope):
            schemas.extend(provider(actx))

        assembly = PromptAssembly(
            system=body or None, tools=tuple(schemas), contexts=context_texts
        )
        return await self.ctx.waterfall(
            "system-prompt/assemble", assembly, actx, default=lambda: assembly
        )

    @staticmethod
    def _render(
        text: str,
        variables: dict[str, VariableProvider],
        actx: AssembleContext,
        owner: str,
    ) -> str:
        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            provider = variables.get(name)
            if provider is None:
                raise PromptError(f"section '{owner}' 引用了未註冊的變數 '{name}'")
            value = provider(actx)
            if value is None:
                raise PromptError(f"section '{owner}' 引用的變數 '{name}' 取不到值")
            return value

        return _VARIABLE_PATTERN.sub(substitute, text)


def _text_of(provider: TextProvider, actx: AssembleContext) -> str:
    return provider(actx) if callable(provider) else provider


def section(
    name: str, order: int, text: TextProvider, *, complete: bool = False
) -> PromptSection:
    """建一個 :class:`PromptSection`。

    :param name: 段落名稱；scope 層同名者蓋掉 global。
    :param order: 升冪串接的位置。
    :param text: 靜態文字或求值函式。
    :param complete: 這一段就是完整的 system prompt。
    :returns: 建好的段落。
    """
    return PromptSection(name=name, order=order, text=text, complete=complete)


def dynamic_context(name: str, order: int, text: TextProvider) -> PromptContext:
    """建一個 :class:`PromptContext`。

    :param name: context 名稱。
    :param order: 升冪串接的位置。
    :param text: 靜態文字或求值函式。
    :returns: 建好的 context。
    """
    return PromptContext(name=name, order=order, text=text)


__all__ = [
    "HARNESS_IDENTITY_ORDER",
    "PERSONA_ORDER",
    "TOOL_GUIDANCE_ORDER",
    "AssembleContext",
    "PromptAssembly",
    "PromptContext",
    "PromptError",
    "PromptSection",
    "SystemPrompt",
    "ToolProvider",
    "VariableProvider",
    "dynamic_context",
    "section",
]
