"""[Service Definition] ``ctx.llm``——LLM adapter 註冊表。

**唯一的守門員**：能力檢查寫在這裡，不寫在每個消費端。不然每個消費端都要重寫一次
檢查，遲早有人漏掉。
"""

from __future__ import annotations

from typing import Any, AsyncIterator

from ...core.context import Service
from ...core.conversation import LlmError, LlmRequest, StreamChunk
from ...core.disposable import Disposer, once
from .types import LlmAdapter, LlmCapabilities


class LlmRegistry(Service):
    """按路由名稱註冊的 LLM adapter（``ctx.llm``）。

    這是**註冊表型**接縫：多個 provider 並存，請求帶 ``provider`` 選路由。
    """

    name = "llm"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._adapters: dict[str, LlmAdapter] = {}

    def register(self, route: str, adapter: LlmAdapter) -> Disposer:
        """在一個路由名稱下註冊 adapter。

        :param route: 請求用來選它的名稱，例如 ``'deepseek'`` 或 ``'my-vllm'``。
        :param adapter: 實作。
        :returns: 取消註冊用的冪等 Disposer。
        :raises LlmError: 這個路由已經被佔用。
        """
        if route in self._adapters:
            raise LlmError("PROVIDER_ERROR", f"路由 '{route}' 已經註冊過了")
        self._adapters[route] = adapter
        self.ctx.emit("llm/routes-changed")

        def unregister() -> None:
            if self._adapters.get(route) is adapter:
                del self._adapters[route]
                self.ctx.emit("llm/routes-changed")

        return self.ctx.effect(once(unregister))

    def routes(self) -> list[str]:
        """目前註冊的所有路由名稱。

        :returns: 依註冊順序的名稱。
        """
        return list(self._adapters)

    def capabilities(self, route: str) -> LlmCapabilities:
        """查一個路由支援哪些選項。

        :param route: 路由名稱。
        :returns: 該 adapter 的能力宣告。
        :raises LlmError: 路由未註冊。
        """
        return self._require(route).capabilities

    def stream(self, request: LlmRequest) -> AsyncIterator[StreamChunk]:
        """跑一次模型請求。

        **失敗浮現的時機分兩段**：

        * *呼叫時* —— 註冊表自己的檢查（未知路由、能力不符）。設定錯誤立刻爆，
          不會拖到開始迭代才發現。
        * *首次迭代時* —— adapter 的失敗（缺憑證、傳輸、provider 回錯）。因為
          ``llm/stream`` waterfall 是非同步的，adapter 只能在 async generator
          內部才被呼叫到。

        呼叫端要捕捉 adapter 的失敗，就必須包住 ``async for``，不是只包住這一行。

        :param request: 要送出的請求。
        :returns: 回應碎片的非同步迭代器。
        :raises LlmError: 路由未註冊，或請求需要該 adapter 沒有的能力。
        """
        adapter = self._require(request.provider)
        self._check_capabilities(request, adapter.capabilities)
        return self._stream(request, adapter)

    async def _stream(
        self, request: LlmRequest, adapter: LlmAdapter
    ) -> AsyncIterator[StreamChunk]:
        # 走 waterfall，讓 retry、replay、metrics 這類插件可以包住整條串流。
        source = await self.ctx.waterfall(
            "llm/stream", request, default=lambda: adapter.stream(request)
        )
        async for chunk in source:
            yield chunk

    def _require(self, route: str) -> LlmAdapter:
        adapter = self._adapters.get(route)
        if adapter is None:
            raise LlmError(
                "UNKNOWN_PROVIDER",
                f"沒有註冊路由 '{route}'。已註冊：{sorted(self._adapters)}",
                provider=route,
            )
        return adapter

    @staticmethod
    def _check_capabilities(request: LlmRequest, caps: LlmCapabilities) -> None:
        # 每個檢查對應 LlmRequest 的一個選項，一對一。
        if request.parallel_tool_calls and not caps.parallel_tool_calls:
            raise LlmError(
                "UNSUPPORTED_CAPABILITY",
                f"'{request.provider}' 不支援並行工具呼叫",
                provider=request.provider,
            )
        if request.output_schema is not None and not caps.structured_output:
            raise LlmError(
                "UNSUPPORTED_CAPABILITY",
                f"'{request.provider}' 不支援 structured output",
                provider=request.provider,
            )
        if request.reasoning is not None and not caps.reasoning_effort:
            raise LlmError(
                "UNSUPPORTED_CAPABILITY",
                f"'{request.provider}' 不支援 reasoning effort",
                provider=request.provider,
            )


__all__ = ["LlmRegistry"]
