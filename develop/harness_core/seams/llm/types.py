"""[Service Definition] LLM 接縫的介面與能力宣告。

**註冊表型接縫**：多個 provider 並存，用路由名稱選。因為「用哪個模型」是**使用者
的業務決定**（雲端 API ↔ 本機 vLLM），不是部署時就固定的。

對話詞彙（``LlmRequest`` / ``StreamChunk`` / ``ToolSchema``）住在
:mod:`harness_core.core.conversation`，因為 agent 迴圈需要那些型別。這裡只有**接縫**。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator

from ...core.conversation import LlmRequest, StreamChunk


@dataclass(frozen=True, slots=True)
class LlmCapabilities:
    """一個 adapter 支援哪些**選項**。

    每個欄位跟 :class:`~harness_core.core.conversation.LlmRequest` 的一個選項
    **一對一**——有一個選項就有一個對應旗標，檢查邏輯才是機械式的、不會漏。

    宣告存在的意義是**大聲拒絕**：請求需要一個 provider 沒有的能力時，立刻丟出明確
    錯誤，而不是「接受了然後默默忽略」。默默降級最糟——你會花三天以為是模型太慢，
    其實是並行工具呼叫被悄悄關掉了。
    """

    parallel_tool_calls: bool = False
    """←→ ``LlmRequest.parallel_tool_calls``"""
    structured_output: bool = False
    """←→ ``LlmRequest.output_schema``"""
    reasoning_effort: bool = False
    """←→ ``LlmRequest.reasoning``"""
    vision: bool = False
    """←→ 請求裡的影像區塊"""
    context_window: int | None = None
    """請求加回應的 token 上限。數值型能力用數值宣告，不用 boolean。"""


class LlmAdapter(ABC):
    """一個 provider 的實作。

    子類把中性格式翻譯成自家 wire 格式，再把回應翻譯回中性的
    :class:`~harness_core.core.conversation.StreamChunk`。**差異全部關在這裡**——
    洩漏到消費端，接縫就白做了。
    """

    @property
    @abstractmethod
    def capabilities(self) -> LlmCapabilities:
        """這個 adapter 支援哪些選項。註冊表在派送前會檢查。"""

    @abstractmethod
    def stream(self, request: LlmRequest) -> AsyncIterator[StreamChunk]:
        """跑一次模型請求，逐一產出回應碎片。

        取消透過 asyncio 的 task cancellation 傳遞（``CancelledError`` 會穿過
        ``async for``）；實作必須在收到取消時關掉底層連線。

        :param request: 已通過能力檢查的請求。
        :returns: 回應碎片的非同步迭代器。
        :raises LlmError: 請求失敗。
        """


__all__ = ["LlmAdapter", "LlmCapabilities"]
