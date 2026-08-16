"""第一輪對話結束後，自動給這個 session 取個名字。

`web-1` 這種名字對機器有意義，對人沒有——側邊欄放五個就分不出哪個是哪個了。

**它不走 agent 迴圈。** 直接呼叫 ``ctx.llm``，不開 turn、不開 step、不給工具。命名是
「關於這個對話」的事，不是「這個對話裡發生的事」——讓它變成一個 step 會污染
turn/step 的帳，而那份帳是 fork 與壓縮的邊界依據。

失敗一律吞掉：**沒有名字只是不方便，讓對話爆掉才是問題。**
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

from ..core.context import Context, Service
from ..core.conversation import LlmRequest, TextDelta
from ..core.message import UserMessage, text_message
from ..core.session.types import TITLE

logger = logging.getLogger(__name__)

MAX_TITLE_CHARS = 24
"""再長側邊欄也顯示不完，只會被截斷。"""

PROMPT = (
    "用一個簡短的標題描述這段對話的主題。"
    f"限制：不超過 {MAX_TITLE_CHARS} 個字、不要引號、不要標點結尾、不要解釋，"
    "只輸出標題本身。用使用者的語言。"
)


@dataclass(frozen=True, slots=True)
class AutoTitleConfig:
    enabled: bool = True
    max_chars: int = MAX_TITLE_CHARS


class AutoTitle(Service):
    """第一輪結束就命名。"""

    name = "auto_title"
    inject = ("llm", "sessions")

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._settings = _coerce(config)
        # 兩個 turn 很快連續結束時，別送兩次請求。
        self._working: set[str] = set()

    async def start(self) -> None:
        if self._settings.enabled:
            self.ctx.on("session/event", self._on_event)

    def _on_event(self, session: Any, event: Any) -> None:
        if event.type != "turn/end":
            return
        if isinstance(event.data, dict) and event.data.get("reason") != "completed":
            # 被取消或出錯的 turn 不值得命名——內容多半殘缺。
            return
        if session.title is not None or str(session.id) in self._working:
            return
        agent = self.ctx.agents.get(session.id) if self.ctx.has("agents") else None
        if agent is None:
            return
        self._working.add(str(session.id))
        # 不要 await：這是 emit 的同步 listener，卡住它就卡住整個事件派發。
        task = asyncio.create_task(self._name(session, agent))
        task.add_done_callback(lambda _t: self._working.discard(str(session.id)))

    async def _name(self, session: Any, agent: Any) -> None:
        try:
            title = await self._ask(session, agent)
        except Exception:  # noqa: BLE001 —— 命名失敗不該影響對話
            logger.debug("自動命名失敗", exc_info=True)
            return
        if not title or session.title is not None:
            return
        session.append(TITLE, {"title": title, "source": "auto"})
        if self.ctx.has("persistence"):
            # 立刻落盤：使用者看到名字之後隨時可能關掉視窗。
            await self.ctx.persistence.flush(session.id)

    async def _ask(self, session: Any, agent: Any) -> str:
        messages = _material(session)
        if not messages:
            return ""
        options = agent.options
        request = LlmRequest(
            provider=options.provider,
            model=options.model,
            messages=(*messages, text_message(PROMPT, id=f"title-{session.id}")),
            # 沒有 system、沒有工具——命名不需要人格，也不該有能力。
            max_tokens=64,
        )
        text = ""
        async for chunk in self.ctx.llm.stream(request):
            if isinstance(chunk, TextDelta):
                text += chunk.text
        return _clean(text, self._settings.max_chars)


def _material(session: Any) -> tuple[UserMessage, ...]:
    """拿來命名的素材：**只有第一則使用者訊息**。

    多給幾則不會更準，但會讓一段長對話的第一次命名變得很貴——而那正好是使用者最想
    立刻看到名字的時候。
    """
    for message in session.derive_messages():
        if getattr(message, "role", None) == "user":
            return (message,)
    return ()


QUOTES = "\"'「」『』《》 "


def _clean(raw: str, limit: int) -> str:
    """模型很愛加引號、句號、還有「標題：」這種前綴。

    **順序有關係**：引號在最外層，所以要先剝掉它，前綴才比對得到。剝完前綴又可能露出
    新的引號（``「標題：「x」」``），所以最後再剝一次。
    """
    text = raw.strip().splitlines()[0] if raw.strip() else ""
    text = text.strip(QUOTES)
    text = re.sub(r"^(標題|title)\s*[:：]\s*", "", text, flags=re.IGNORECASE)
    text = text.strip().rstrip("。.!！?？、,，").strip(QUOTES)
    return text[:limit].strip()


def _coerce(config: Any) -> AutoTitleConfig:
    if isinstance(config, AutoTitleConfig):
        return config
    settings = config or {}
    return AutoTitleConfig(
        enabled=settings.get("enabled", True),
        max_chars=settings.get("max_chars", MAX_TITLE_CHARS),
    )


__all__ = ["MAX_TITLE_CHARS", "AutoTitle", "AutoTitleConfig"]
