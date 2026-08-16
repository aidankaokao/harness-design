"""[Service Definition] ``ctx.subagents``——子 agent 種類的註冊表。

註冊表裝的是**種類**（spec），不是 provider——「派哪一種」是模型每次呼叫的決定。
真正怎麼跑由 :meth:`set_runner` 注入，跟 ``ctx.scheduler`` 同一個手法：換執行方式
（行程內 / 外部 agent / 遠端）不該連帶重寫種類的定義。
"""

from __future__ import annotations

from typing import Any

from ...core.context import Service
from ...core.disposable import Disposer, once
from .types import SubagentError, SubagentResult, SubagentRunner, SubagentSpec


class SubagentRegistry(Service):
    """按名稱註冊的子 agent 種類（``ctx.subagents``）。"""

    name = "subagents"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._specs: dict[str, SubagentSpec] = {}
        self._runner: SubagentRunner | None = None

    def register(self, spec: SubagentSpec) -> Disposer:
        """註冊一種子 agent。

        :param spec: 種類定義。
        :returns: 取消註冊用的冪等 Disposer。
        :raises SubagentError: 名稱重複或沒有描述。
        """
        if not spec.name:
            raise SubagentError("子 agent 種類要有名稱")
        if not spec.description.strip():
            # 沒有描述的話，模型只看得到一個名字——它會亂派或乾脆不派。
            raise SubagentError(f"子 agent '{spec.name}' 要有 description（模型靠它決定派不派）")
        if spec.name in self._specs:
            raise SubagentError(f"子 agent 種類 '{spec.name}' 已經註冊過了")
        self._specs[spec.name] = spec
        self.ctx.emit("subagents/changed")

        def unregister() -> None:
            if self._specs.get(spec.name) is spec:
                del self._specs[spec.name]
                self.ctx.emit("subagents/changed")

        return self.ctx.effect(once(unregister))

    def set_runner(self, runner: SubagentRunner) -> Disposer:
        """註冊真正的執行者。

        :param runner: 實作。
        :returns: 清空用的冪等 Disposer。
        :raises SubagentError: 已經註冊過。
        """
        if self._runner is not None:
            raise SubagentError("已經註冊過子 agent 執行者了")
        self._runner = runner

        def clear() -> None:
            if self._runner is runner:
                self._runner = None

        return self.ctx.effect(once(clear))

    def names(self) -> list[str]:
        """目前註冊的種類名稱。"""
        return list(self._specs)

    def describe(self) -> dict[str, str]:
        """每一種是做什麼的。工具描述直接用這份。"""
        return {name: spec.description for name, spec in self._specs.items()}

    def get(self, name: str) -> SubagentSpec | None:
        """查一種子 agent。"""
        return self._specs.get(name)

    async def run(self, name: str, task: str, *, parent: Any) -> SubagentResult:
        """派一個子 agent 去做事。

        :param name: 種類名稱。
        :param task: 任務描述。
        :param parent: 委派的 agent。
        :returns: 結論。
        :raises SubagentError: 沒有這種，或沒有註冊執行者。
        """
        spec = self._specs.get(name)
        if spec is None:
            raise SubagentError(
                f"沒有子 agent 種類 '{name}'。可用的：{sorted(self._specs) or '（一種都沒有）'}"
            )
        if self._runner is None:
            raise SubagentError("沒有註冊子 agent 執行者")
        return await self._runner.run(spec, task, parent=parent)


__all__ = ["SubagentRegistry"]
