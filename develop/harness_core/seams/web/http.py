"""[Service Provider] 用 httpx 抓網頁。

三個上限，每一個都是為了**不讓一次呼叫毀掉整場對話**：

* **位元組上限**——先看 ``Content-Length``，但那個標頭可以說謊，所以邊串流邊數，
  超過就切斷連線。沒有這一層，一個 200 MB 的檔案會在記憶體裡展開。
* **字元上限**——抽成文字之後再切一次，並且**講出來**。截斷不講，模型會拿半份文件
  當全部來回答。
* **逾時**——網頁不回應時，整個 turn 就卡在那裡。

轉址**自己跟**（``follow_redirects=False``）：httpx 幫你跟的話，中間那幾跳沒有經過
:func:`check_url`——而「先給一個公開網址，再 302 到 169.254.169.254」正是繞過 SSRF
檢查的標準手法。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from ...core.context import Context, plugin
from .extract import html_to_text
from .guard import check_url
from .types import WebError, WebFetcher, WebPage

MAX_BYTES = 5_000_000
MAX_CHARS = 40_000
"""抽成文字後的上限。

一次抓回來的東西**會留在 session log 裡，之後每一次請求都重送**。40k 字大約是一份長
文件；再多就該用搜尋縮小範圍，不是整份塞進來。
"""
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 20.0

TEXTUAL = ("text/", "application/json", "application/xml", "application/xhtml", "+json", "+xml")
"""會抓的內容型別。

PDF 與圖片**明確拒絕**而不是硬轉成文字：亂碼進 context 比抓不到糟得多——它看起來像
有資料，模型會試著讀它。附件是另一個接縫（`dsh-gap.md` §3 的 attachment）。
"""

USER_AGENT = "harness-core/0.1 (+https://github.com/; agent web_fetch)"


@dataclass(frozen=True, slots=True)
class HttpFetchConfig:
    """抓取的部署設定。"""

    max_bytes: int = MAX_BYTES
    max_chars: int = MAX_CHARS
    timeout_seconds: float = TIMEOUT_SECONDS
    max_redirects: int = MAX_REDIRECTS
    user_agent: str = USER_AGENT
    transport: Any = None
    """注入 httpx transport；測試用，正式部署留 ``None``。"""


class HttpFetcher(WebFetcher):
    """直連的抓取器。"""

    def __init__(self, settings: HttpFetchConfig | None = None) -> None:
        self._settings = settings or HttpFetchConfig()

    async def fetch(self, url: str, *, max_chars: int | None = None) -> WebPage:
        settings = self._settings
        limit = min(max_chars or settings.max_chars, settings.max_chars)
        current, _, _ = check_url(url)

        async with httpx.AsyncClient(
            timeout=settings.timeout_seconds,
            follow_redirects=False,
            transport=settings.transport,
            headers={"user-agent": settings.user_agent, "accept": "text/html,text/*;q=0.9,*/*;q=0.5"},
        ) as client:
            for _ in range(settings.max_redirects + 1):
                response = await self._get(client, current)
                if response.is_redirect:
                    location = response.headers.get("location", "")
                    await response.aclose()
                    if not location:
                        raise WebError(f"{current} 回了轉址但沒給位址")
                    # ⚠️ 每一跳都要重驗——這正是 SSRF 最常見的入口。
                    current, _, _ = check_url(str(httpx.URL(current).join(location)))
                    continue
                return await self._read(response, current, limit)

        raise WebError(f"轉址超過 {settings.max_redirects} 次：{url}")

    async def _get(self, client: httpx.AsyncClient, url: str) -> httpx.Response:
        try:
            request = client.build_request("GET", url)
            return await client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise WebError(f"抓不到 {url}：{exc}") from None

    async def _read(self, response: httpx.Response, url: str, limit: int) -> WebPage:
        try:
            if response.status_code >= 400:
                # 內容不重要，狀態碼才是模型要的——它據此決定改網址還是放棄。
                raise WebError(f"{url} 回了 HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "").lower()
            if content_type and not any(mark in content_type for mark in TEXTUAL):
                raise WebError(
                    f"{url} 的內容是 {content_type.split(';')[0]}，不是文字，讀不了"
                )

            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) >= self._settings.max_bytes:
                    # 不是讀完再檢查——那樣上限就白設了。**而且要真的切掉**：
                    # 一個 chunk 就可能是整份 10 MB 的回應，只 break 等於沒有上限。
                    del body[self._settings.max_bytes :]
                    break
        finally:
            await response.aclose()

        raw = bytes(body).decode(response.encoding or "utf-8", errors="replace")
        if "html" in content_type or (not content_type and "<html" in raw[:1000].lower()):
            title, text = html_to_text(raw)
        else:
            title, text = "", raw.strip()

        truncated = len(text) > limit
        return WebPage(
            url=url,
            title=title,
            text=text[:limit],
            truncated=truncated,
            content_type=content_type.split(";")[0],
        )


@plugin()
def http_fetch_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`HttpFetcher` 發布到 ``ctx.web``。

    :param ctx: 這個插件的 context。
    :param config: :class:`HttpFetchConfig`。
    """
    settings = config if isinstance(config, HttpFetchConfig) else _coerce(config)
    ctx.provide("web", HttpFetcher(settings))


def _coerce(config: Any) -> HttpFetchConfig:
    settings = config or {}
    return HttpFetchConfig(
        max_bytes=int(settings.get("max_bytes", MAX_BYTES)),
        max_chars=int(settings.get("max_chars", MAX_CHARS)),
        timeout_seconds=float(settings.get("timeout_seconds", TIMEOUT_SECONDS)),
        max_redirects=int(settings.get("max_redirects", MAX_REDIRECTS)),
        user_agent=str(settings.get("user_agent", USER_AGENT)),
        transport=settings.get("transport"),
    )


__all__ = [
    "MAX_BYTES",
    "MAX_CHARS",
    "MAX_REDIRECTS",
    "TIMEOUT_SECONDS",
    "HttpFetchConfig",
    "HttpFetcher",
    "http_fetch_plugin",
]
