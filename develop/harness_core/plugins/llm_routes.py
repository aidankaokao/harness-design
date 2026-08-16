"""把 ``ctx.settings`` 裡的 LLM 路由掛到 ``ctx.llm``，並在設定改變時重掛。

**這是「設定」與「能力」之間的那條線。** 註冊表只知道「有哪些 adapter 可用」，設定
只知道「使用者填了什麼」——這個服務負責把後者變成前者，而且是**可以重跑的**：使用者
在介面上改完路由，下一次請求就生效，不必重啟。

它不是接縫（沒有第二種實作），是把兩個接縫接起來的政策，所以住在 ``plugins/``。
"""

from __future__ import annotations

from typing import Any

import httpx

from ..core.context import Context, Service
from ..core.disposable import Disposer
from ..seams.llm.openai_compat import OpenAiCompatAdapter, RouteConfig
from ..seams.llm.types import LlmCapabilities
from ..seams.settings.types import RouteRecord


class LlmRoutes(Service):
    """把設定裡的路由同步到 ``ctx.llm``。"""

    name = "llm_routes"
    inject = ("llm", "settings", "secrets")

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._client: httpx.AsyncClient | None = None
        # 記著「註冊了什麼」而不只是「註冊過」——改了設定要能比對出差異。
        self._live: dict[str, tuple[Disposer, RouteRecord]] = {}

    async def start(self) -> None:
        self._client = httpx.AsyncClient()
        self.reload()
        self.ctx.on("settings/changed", self.reload)

    async def stop(self) -> None:
        for disposer, _ in self._live.values():
            disposer()
        self._live.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def reload(self) -> None:
        """讓註冊表跟設定一致。

        **只動有差異的那些。** 全部拆掉重註冊也會對，但那會讓一個沒被改到的路由在
        重載的瞬間短暫消失——正在跑的 turn 就會撞上「未知路由」。
        """
        wanted = {record.name: record for record in self.ctx.settings.routes()}

        for name, (disposer, record) in list(self._live.items()):
            if wanted.get(name) != record:
                disposer()
                del self._live[name]

        for name, record in wanted.items():
            if name in self._live:
                continue
            adapter = OpenAiCompatAdapter(
                name, _to_route_config(record), self._client, self.ctx.secrets
            )
            self._live[name] = (self.ctx.llm.register(name, adapter), record)


def _to_route_config(record: RouteRecord) -> RouteConfig:
    """使用者填的東西 → adapter 的部署設定。"""
    return RouteConfig(
        base_url=record.base_url,
        credential=record.credential,
        capabilities=LlmCapabilities(
            parallel_tool_calls=record.parallel_tool_calls,
            structured_output=record.structured_output,
            reasoning_effort=record.reasoning_effort,
            vision=record.vision,
            context_window=record.context_window,
        ),
    )


__all__ = ["LlmRoutes"]
