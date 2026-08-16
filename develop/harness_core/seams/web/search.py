"""[Service Provider] Brave Search API。

**為什麼是 API 不是爬搜尋引擎的網頁**：爬回來的 HTML 隨時會改版，而它壞掉的樣子是
「搜尋突然都沒有結果」——看起來像網路問題，不像剖析器壞了。API 壞掉會回錯誤碼。

換成別家（Tavily、Google CSE、公司內部的搜尋）只要再寫一個 :class:`WebSearcher`，
消費端那個工具一行都不用改——這就是接縫的用途。

⚠️ **沒有 key 就不要掛。** 掛一個註定失敗的 provider，模型會看到 `web_search` 這個
工具、用它、失敗、換個查詢再試一次。它不會推論出「這台機器沒有搜尋能力」。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx

from ...core.context import Context, plugin
from .types import SearchHit, WebError, WebSearcher

BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
DEFAULT_COUNT = 5
MAX_COUNT = 10
"""搜尋結果不是用來讀的，是用來**挑一個去抓**的。回二十筆只是把 context 填滿摘要。"""

MAX_SNIPPET_CHARS = 300
TIMEOUT_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class SearchConfig:
    """搜尋的部署設定。"""

    api_key_env: str = "BRAVE_API_KEY"
    """憑證的**參照**，不是值——跟 LLM 路由同一個規矩（`docs/llm-routes-design.md`）。"""
    endpoint: str = BRAVE_ENDPOINT
    count: int = DEFAULT_COUNT
    timeout_seconds: float = TIMEOUT_SECONDS
    transport: Any = None
    """注入 httpx transport；測試用。"""


class BraveSearcher(WebSearcher):
    """打 Brave 的搜尋 API。"""

    def __init__(self, settings: SearchConfig | None = None) -> None:
        self._settings = settings or SearchConfig()

    @property
    def description(self) -> str:
        return "Brave 網頁搜尋"

    async def search(self, query: str, *, count: int = DEFAULT_COUNT) -> tuple[SearchHit, ...]:
        query = query.strip()
        if not query:
            raise WebError("搜尋字串是空的")
        key = os.environ.get(self._settings.api_key_env, "")
        if not key:
            # 掛載時就檢查過了；跑到這裡表示 key 是**執行中被拿掉的**。
            raise WebError(f"環境變數 {self._settings.api_key_env} 沒有值，無法搜尋")

        async with httpx.AsyncClient(
            timeout=self._settings.timeout_seconds, transport=self._settings.transport
        ) as client:
            try:
                response = await client.get(
                    self._settings.endpoint,
                    params={"q": query, "count": max(1, min(count, MAX_COUNT))},
                    headers={"accept": "application/json", "x-subscription-token": key},
                )
            except httpx.HTTPError as exc:
                raise WebError(f"搜尋失敗：{exc}") from None
            if response.status_code >= 400:
                # ⚠️ **不要把回應內容原樣丟出去**——4xx 的 body 有機會回顯送出去的
                # 標頭，那裡面就是 key。
                raise WebError(f"搜尋服務回了 HTTP {response.status_code}")
            try:
                payload = response.json()
            except ValueError:
                raise WebError("搜尋服務回的不是 JSON") from None

        return _hits(payload)


def _hits(payload: Any) -> tuple[SearchHit, ...]:
    results = ((payload or {}).get("web") or {}).get("results") or []
    out = []
    for item in results:
        url = str(item.get("url") or "")
        if not url:
            continue
        out.append(
            SearchHit(
                title=str(item.get("title") or url),
                url=url,
                snippet=str(item.get("description") or "")[:MAX_SNIPPET_CHARS],
            )
        )
    return tuple(out)


@plugin()
def brave_search_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`BraveSearcher` 發布到 ``ctx.websearch``。

    :param ctx: 這個插件的 context。
    :param config: :class:`SearchConfig`。
    :raises WebError: 設定的環境變數沒有值——**大聲失敗**（不變式 #5）。要「沒 key
        就沒搜尋」的話，判斷寫在組合期（`app/compose.py`），不是這裡默默跳過。
    """
    settings = config if isinstance(config, SearchConfig) else _coerce(config)
    if not os.environ.get(settings.api_key_env):
        raise WebError(f"要用搜尋就要設 {settings.api_key_env}")
    ctx.provide("websearch", BraveSearcher(settings))


def _coerce(config: Any) -> SearchConfig:
    settings = config or {}
    return SearchConfig(
        api_key_env=str(settings.get("api_key_env", "BRAVE_API_KEY")),
        endpoint=str(settings.get("endpoint", BRAVE_ENDPOINT)),
        count=int(settings.get("count", DEFAULT_COUNT)),
        timeout_seconds=float(settings.get("timeout_seconds", TIMEOUT_SECONDS)),
        transport=settings.get("transport"),
    )


__all__ = [
    "BRAVE_ENDPOINT",
    "DEFAULT_COUNT",
    "MAX_COUNT",
    "BraveSearcher",
    "SearchConfig",
    "brave_search_plugin",
]
