"""[Service Provider] 重播事先錄好的串流，不打網路。

e2e 測試用這個：不需要 API key、跑得快、結果穩定。真實 provider 的行為由專門的
real-API 測試負責，其他測試不該為了跑一次對話而依賴外部服務。
"""

from __future__ import annotations

from typing import Any, AsyncIterator, Iterable, Sequence

from ...core.conversation import LlmError, LlmRequest, StreamChunk
from ...core.context import Context, plugin
from .types import LlmAdapter, LlmCapabilities

FULL_CAPABILITIES = LlmCapabilities(
    parallel_tool_calls=True,
    structured_output=True,
    reasoning_effort=True,
    vision=True,
    context_window=1_000_000,
)
"""重播不受任何真實限制，所以宣告全支援——測試要驗能力拒絕時自己傳窄的宣告。"""


class ReplayAdapter(LlmAdapter):
    """依序播放事先錄好的回應。

    每次 :meth:`stream` 消費腳本的下一組碎片。腳本用完再呼叫就是錯誤——測試少錄一輪
    應該大聲失敗，而不是靜默重播最後一組讓測試假裝通過。
    """

    def __init__(
        self,
        script: Sequence[Iterable[StreamChunk]],
        *,
        capabilities: LlmCapabilities = FULL_CAPABILITIES,
    ) -> None:
        """
        :param script: 每一輪回應的碎片序列。
        :param capabilities: 這個重播要宣告的能力。
        """
        self._script = [tuple(turn) for turn in script]
        self._index = 0
        self._capabilities = capabilities
        self.requests: list[LlmRequest] = []
        """收到過的請求，供測試斷言用。"""

    @property
    def capabilities(self) -> LlmCapabilities:
        return self._capabilities

    @property
    def remaining(self) -> int:
        """腳本還剩幾輪沒播。"""
        return len(self._script) - self._index

    def stream(self, request: LlmRequest) -> AsyncIterator[StreamChunk]:
        if self._index >= len(self._script):
            raise LlmError(
                "PROVIDER_ERROR",
                f"重播腳本用完了：已播 {self._index} 輪，但又收到一次請求",
                provider=request.provider,
            )
        turn = self._script[self._index]
        self._index += 1
        self.requests.append(request)
        return self._play(turn)

    @staticmethod
    async def _play(turn: tuple[StreamChunk, ...]) -> AsyncIterator[StreamChunk]:
        for chunk in turn:
            yield chunk


@plugin("llm")
def replay_plugin(ctx: Context, config: dict[str, Any] | None = None) -> None:
    """把一個 :class:`ReplayAdapter` 掛到 ``ctx.llm``。

    :param ctx: 這個插件的 context。
    :param config: ``{'route': str, 'adapter': ReplayAdapter}``。
    """
    assert config is not None
    ctx.llm.register(config["route"], config["adapter"])


__all__ = ["FULL_CAPABILITIES", "ReplayAdapter", "replay_plugin"]
