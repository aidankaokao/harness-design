"""LLM 接縫。

* **Service Definition** — :mod:`.types`（``LlmAdapter`` / ``LlmCapabilities``）
  與 :mod:`.registry`（``ctx.llm``）
* **Service Provider** — :mod:`.openai_compat`（雲端與本機共用）、:mod:`.replay`（測試）
* **Consumer** — agent 迴圈，透過 ``ctx.llm`` 取用

對話詞彙（``LlmRequest`` / ``StreamChunk`` / ``ToolSchema``）在
:mod:`harness_core.core.conversation`——迴圈需要那些型別，而 ``core`` 不能 import
``seams``。
"""

from .registry import LlmRegistry
from .types import LlmAdapter, LlmCapabilities

__all__ = ["LlmAdapter", "LlmCapabilities", "LlmRegistry"]
