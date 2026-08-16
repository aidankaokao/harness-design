"""[Service Provider] OpenAI 相容協定。

雲端 API（DeepSeek、OpenAI）與本機服務（vLLM、Ollama、SGLang）共用同一套 wire 格式，
所以一個 adapter 就夠——**換成本機模型是設定，不是寫程式**。

這個檔案是接縫的價值所在：所有 provider 差異（system 放哪、工具結果怎麼表達、串流
碎片長什麼樣）**全部關在這裡**，消費端看到的永遠是中性格式。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from ...core.context import Context, plugin
from ...core.conversation import (
    FinishChunk,
    FinishReason,
    LlmError,
    LlmRequest,
    StreamChunk,
    TextDelta,
    ThinkingDelta,
    ToolCallDelta,
    UsageChunk,
)
from ...core.ids import CallId
from ...core.message import (
    AssistantMessage,
    Message,
    TextBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from ..secrets.types import CredentialRef, SecretError, SecretVault
from .types import LlmAdapter, LlmCapabilities

_FINISH_REASONS: dict[str, FinishReason] = {
    "stop": "stop",
    "tool_calls": "tool-calls",
    "length": "max-tokens",
    "content_filter": "content-filter",
}


@dataclass(frozen=True, slots=True)
class RouteConfig:
    """一個 OpenAI 相容路由的部署設定。

    沒有寫死的可調參數——每個隨部署變動的選擇都是這裡的欄位。
    """

    base_url: str
    """例如 ``https://api.deepseek.com/v1`` 或 ``http://192.168.1.50:8000/v1``。"""
    credential: CredentialRef = field(default_factory=CredentialRef)
    """憑證的**參照**，不是值。每次請求才向 ``ctx.secrets`` 解析，所以換掉的 key
    下一次請求就生效，也不會有一份明文長期躺在設定物件裡。"""
    capabilities: LlmCapabilities = field(default_factory=LlmCapabilities)
    """這個路由實際支援什麼。**實測不穩就明確關掉**——寧可大聲拒絕，也不要默默降級。"""
    timeout_seconds: float = 300.0
    extra_headers: dict[str, str] = field(default_factory=dict)


class OpenAiCompatAdapter(LlmAdapter):
    """把中性格式翻譯成 OpenAI 相容的 wire 格式，再翻譯回來。"""

    def __init__(
        self,
        route: str,
        config: RouteConfig,
        client: httpx.AsyncClient,
        vault: SecretVault | None = None,
    ) -> None:
        """
        :param route: 這個 adapter 註冊的路由名稱。
        :param config: 部署設定。
        :param client: 共用的 HTTP client，由插件擁有生命週期。
        :param vault: 解析憑證參照用；``None`` 表示只支援 ``env`` 模式。
        """
        self._route = route
        self._config = config
        self._client = client
        self._vault = vault

    @property
    def capabilities(self) -> LlmCapabilities:
        return self._config.capabilities

    def stream(self, request: LlmRequest) -> AsyncIterator[StreamChunk]:
        return self._stream(request)

    def _credential(self) -> str | None:
        """每次請求才解析憑證。

        **落空的參照必須失敗**，不能改用環境裡剛好存在的其他 key——那會讓「我明明設錯了
        為什麼還通」變成一個查不出來的問題。
        """
        ref = self._config.credential
        if ref.kind == "none":
            return None
        if self._vault is None:
            raise LlmError(
                "MISSING_CREDENTIAL",
                f"路由 '{self._route}' 需要憑證，但這個部署沒有 ctx.secrets",
                provider=self._route,
            )
        try:
            return self._vault.resolve(ref)
        except SecretError as error:
            raise LlmError(
                "MISSING_CREDENTIAL", str(error), provider=self._route
            ) from error

    async def _stream(self, request: LlmRequest) -> AsyncIterator[StreamChunk]:
        headers = {"Content-Type": "application/json", **self._config.extra_headers}
        key = self._credential()
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"

        payload = self._build_payload(request)
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"

        try:
            async with self._client.stream(
                "POST",
                url,
                json=payload,
                headers=headers,
                timeout=self._config.timeout_seconds,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")
                    raise self._http_error(response.status_code, body)
                async for line in response.aiter_lines():
                    for chunk in self._parse_line(line):
                        yield chunk
        except httpx.HTTPError as exc:
            raise LlmError(
                "TRANSPORT", f"{type(exc).__name__}: {exc}", provider=self._route, retryable=True
            ) from exc

    # ── 中性格式 → wire ────────────────────────────────────────────────

    def _build_payload(self, request: LlmRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        if request.system is not None:
            messages.append({"role": "system", "content": request.system})
        for message in request.messages:
            messages.extend(self._encode_message(message))

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in request.tools
            ]
            payload["parallel_tool_calls"] = request.parallel_tool_calls
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.reasoning is not None:
            payload["reasoning_effort"] = request.reasoning
        if request.output_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "output", "schema": request.output_schema},
            }
        return payload

    @staticmethod
    def _encode_message(message: Message) -> list[dict[str, Any]]:
        if isinstance(message, AssistantMessage):
            text = "".join(b.text for b in message.content if isinstance(b, TextBlock))
            calls = [
                {
                    "id": str(b.call_id),
                    "type": "function",
                    "function": {"name": b.name, "arguments": b.arguments},
                }
                for b in message.content
                if isinstance(b, ToolUseBlock)
            ]
            out: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                out["tool_calls"] = calls
            return [out]

        assert isinstance(message, UserMessage)
        # OpenAI 把工具結果表達成獨立的 role:"tool" 訊息，不是 user 訊息的子區塊。
        # 這正是「差異關在 provider 裡」的例子。
        results = [b for b in message.content if isinstance(b, ToolResultBlock)]
        if results:
            return [
                {
                    "role": "tool",
                    "tool_call_id": str(b.call_id),
                    "content": "".join(
                        inner.text for inner in b.content if isinstance(inner, TextBlock)
                    ),
                }
                for b in results
            ]
        text = "".join(b.text for b in message.content if isinstance(b, TextBlock))
        return [{"role": "user", "content": text}]

    # ── wire → 中性格式 ────────────────────────────────────────────────

    def _parse_line(self, line: str) -> list[StreamChunk]:
        line = line.strip()
        if not line or not line.startswith("data:"):
            return []
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            return []
        try:
            event = json.loads(data)
        except json.JSONDecodeError as exc:
            raise LlmError(
                "PROVIDER_ERROR", f"串流回傳了無法解析的 JSON：{data[:200]}", provider=self._route
            ) from exc
        return self._decode_event(event)

    def _decode_event(self, event: dict[str, Any]) -> list[StreamChunk]:
        chunks: list[StreamChunk] = []

        for choice in event.get("choices") or ():
            delta = choice.get("delta") or {}

            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if reasoning:
                chunks.append(ThinkingDelta(text=reasoning))

            content = delta.get("content")
            if content:
                chunks.append(TextDelta(text=content))

            for call in delta.get("tool_calls") or ():
                function = call.get("function") or {}
                raw_id = call.get("id")
                chunks.append(
                    ToolCallDelta(
                        index=call.get("index", 0),
                        arguments_delta=function.get("arguments") or "",
                        call_id=CallId(raw_id) if raw_id else None,
                        name=function.get("name"),
                    )
                )

            raw_finish = choice.get("finish_reason")
            if raw_finish:
                chunks.append(
                    FinishChunk(reason=_FINISH_REASONS.get(raw_finish, "stop"))
                )

        usage = event.get("usage")
        if usage:
            details = usage.get("prompt_tokens_details") or {}
            chunks.append(
                UsageChunk(
                    usage=TokenUsage(
                        input=usage.get("prompt_tokens", 0),
                        output=usage.get("completion_tokens", 0),
                        cached_input=details.get("cached_tokens", 0),
                    )
                )
            )
        return chunks

    def _http_error(self, status: int, body: str) -> LlmError:
        snippet = body[:500]
        if status == 429:
            return LlmError("RATE_LIMIT", snippet, provider=self._route, retryable=True)
        if status >= 500:
            return LlmError("TRANSPORT", snippet, provider=self._route, retryable=True)
        if "context" in snippet.lower() and "length" in snippet.lower():
            return LlmError("CONTEXT_OVERFLOW", snippet, provider=self._route)
        return LlmError("PROVIDER_ERROR", f"HTTP {status}: {snippet}", provider=self._route)


@plugin("llm")
def openai_compat_plugin(ctx: Context, config: dict[str, RouteConfig] | None = None):
    """把一組 OpenAI 相容路由掛到 ``ctx.llm``。

    :param ctx: 這個插件的 context。
    :param config: ``{路由名稱: RouteConfig}``。
    :returns: 關閉共用 HTTP client 的拆除動作。
    """
    routes = config or {}
    client = httpx.AsyncClient()
    for route, route_config in routes.items():
        ctx.llm.register(route, OpenAiCompatAdapter(route, route_config, client))

    async def close() -> None:
        await client.aclose()

    return close


__all__ = ["OpenAiCompatAdapter", "RouteConfig", "openai_compat_plugin"]
