"""[Service Definition] 核可接縫（``ctx.approval``）。

它會被換掉的原因**不是技術，是介面不同**——網頁跳 dialog、CLI 問 y/n、自動化模式
直接放行。同一個決定，三種問法。「同一件事、不同 UI 有不同做法」的東西全都是接縫候選。

⚠️ **沒有 provider 時工具管線一律拒絕**（fail closed），不是放行。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from ...core.session.types import register_event_type

Decision = Literal["once", "always", "deny"]
"""人可以給的三種答案。

用一個三值欄位而不是 ``granted: bool`` + ``always: bool``，是為了**讓非法狀態無法
被表達**——後者可以拼出「永遠拒絕」這個我們沒有實作也沒打算實作的組合。
"""

ALWAYS_EVENT = "approval/always"
"""「本 session 內都放行這個工具」這個授權的事件型別。"""

register_event_type(ALWAYS_EVENT, ignorable=True)
# 標成 ignorable 是因為它**不影響訊息投影**——不認識它的讀者（例如一個只畫對話的
# 純檢視器）跳過它之後重建出來的對話完全正確。它影響的是「之後為什麼沒再問人」，
# 那是稽核問題，而想稽核的讀者一定認識這個型別。


class ApprovalProvider(ABC):
    """回答一次性的權限詢問。"""

    @abstractmethod
    async def request(self, execution: Any, reason: str | None) -> bool:
        """問人要不要放行這次工具呼叫。

        :param execution: 待處理的呼叫（名稱、參數、代表的 agent）。
        :param reason: 政策說明為什麼要問。
        :returns: 放行為 ``True``。
        """


# ── 「一律放行」的授權 ──────────────────────────────────────────────────
#
# **授權存在 session log 裡，不存在 provider 身上。** 三個理由：
#
# 1. **範圍正確。** 網頁部署是一個 ``WebApproval`` 服務所有 session；provider 上的
#    一個 ``set[str]`` 會讓「在這個對話裡放行」偷偷變成「在每個對話裡放行」。
# 2. **可稽核。** 一次點擊改變了後面每一次呼叫的處理方式。沒有記錄的話，重播 log
#    只會看到八次 edit，看不出使用者其實只同意過一次。
# 3. **不用另外做持久化。** 它跟 ``derive_messages()`` 一樣是**推導出來的**，不是
#    另外存的狀態——session 存得起來，授權就跟著存得起來，fork 也自動帶著走。


def always_allowed(agent: Any, tool: str) -> bool:
    """這個 agent 的 session 有沒有給過這個工具「一律放行」。

    :param agent: 代表執行的 agent；``None`` 一律視為沒授權過。
    :param tool: 工具名稱。
    :returns: 已授權為 ``True``。
    """
    session = getattr(agent, "session", None)
    if session is None:
        return False
    return any(
        event.type == ALWAYS_EVENT and event.data.get("tool") == tool
        for event in session.events
    )


def grant_always(agent: Any, tool: str, call_id: str | None = None) -> None:
    """把「本 session 都放行這個工具」記進 log。

    :param agent: 代表執行的 agent。
    :param tool: 工具名稱。
    :param call_id: 觸發這次授權的呼叫，方便稽核時回溯。
    :raises ValueError: 這次執行沒有所屬 session——授權無處可記，**不能默默放行**。
    """
    session = getattr(agent, "session", None)
    if session is None:
        raise ValueError(f"這次 {tool} 呼叫沒有所屬 session，無法記住授權")
    if always_allowed(agent, tool):
        return  # 重複授權不再記一筆，log 才不會被連點灌爆。
    session.append(ALWAYS_EVENT, {"tool": tool, "call_id": call_id})


__all__ = [
    "ALWAYS_EVENT",
    "ApprovalProvider",
    "Decision",
    "always_allowed",
    "grant_always",
]
