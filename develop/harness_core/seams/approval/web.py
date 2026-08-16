"""[Service Provider] 透過網頁詢問核可。

**接縫的兌現**：跟 :mod:`.cli` 是同一個 ``ApprovalProvider`` 介面的兩個實作。工具
管線、權限政策、agent 迴圈**一行都不用改**——它們只知道 ``ctx.approval.request()``。

它會換的原因不是技術，是**介面不同**：終端機問 y/n，網頁跳 dialog。
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass
from typing import Any

from ...core.context import Context, plugin
from .types import Decision, ApprovalProvider, always_allowed, grant_always


@dataclass(frozen=True, slots=True)
class PendingApproval:
    """一個等待回答的詢問。"""

    id: str
    session_id: str
    """問題屬於哪個 session。

    **一個 ``WebApproval`` 服務所有 session**，所以每個訂閱者都收得到每一個問題。
    沒有這個欄位就沒辦法只把問題送給該看到它的那個分頁。
    """
    tool: str
    arguments: Any
    reason: str | None
    call_id: str | None = None


class WebApproval(ApprovalProvider):
    """把詢問廣播出去，等 HTTP 回答。

    等待用的是一個 Future：turn 被取消時 ``CancelledError`` 會傳到這個 await 點，
    工具管線把它物化成 ``ABORTED`` 結果——**不需要額外的逾時機制**。
    """

    def __init__(self, ctx: Context) -> None:
        """
        :param ctx: 用來廣播 ``approval/request`` 的 context。
        """
        self._ctx = ctx
        self._pending: dict[
            str, tuple[asyncio.Future[bool], PendingApproval, Any]
        ] = {}
        self._ids = itertools.count(1)

    async def request(self, execution: Any, reason: str | None) -> bool:
        agent = getattr(execution, "agent", None)
        if always_allowed(agent, execution.name):
            return True
        approval_id = f"ap-{next(self._ids)}"
        question = PendingApproval(
            id=approval_id,
            session_id=str(getattr(agent, "id", "")),
            tool=execution.name,
            arguments=execution.arguments,
            reason=reason,
            call_id=str(getattr(execution, "call_id", "")) or None,
        )
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[approval_id] = (future, question, agent)
        self._ctx.emit("approval/request", question)
        try:
            return await future
        finally:
            # 不管是被回答、被取消還是出錯，都要清掉，否則重連時會補送一個死問題。
            self._pending.pop(approval_id, None)
            self._ctx.emit("approval/resolved", approval_id)

    def answer(self, approval_id: str, decision: Decision) -> bool:
        """回答一個等待中的詢問。

        :param approval_id: 詢問的身分。
        :param decision: ``once`` 放行這次、``always`` 本 session 都放行這個工具、
            ``deny`` 拒絕。
        :returns: 有找到對應的詢問並回答為 ``True``。
        :raises ValueError: 不認得的答案，或這次執行沒有所屬 session 可以記錄授權。
        """
        if decision not in ("once", "always", "deny"):
            raise ValueError(f"不認得的核可答案：{decision!r}")
        entry = self._pending.get(approval_id)
        if entry is None:
            return False
        future, question, agent = entry
        if future.done():
            return False
        # **先記錄再放行。** 反過來的話工具已經跑起來了，記錄卻可能失敗，log 就會
        # 少掉一次授權——那正是這筆記錄要防的事。
        if decision == "always":
            grant_always(agent, question.tool, question.call_id)
        future.set_result(decision != "deny")
        return True

    def pending(self, session_id: str | None = None) -> list[PendingApproval]:
        """目前還在等待的詢問。

        重新連線的客戶端要靠它補回進行中的問題——否則使用者會看到 agent 卡住卻不知
        道它在等什麼。

        :param session_id: 只要這個 session 的問題；``None`` 表示全部。
        :returns: 依詢問順序的待答清單。
        """
        return [
            question
            for _, question, _ in self._pending.values()
            if session_id is None or question.session_id == session_id
        ]


@plugin()
def approval_web_plugin(ctx: Context, config: Any = None) -> None:
    """把網頁核可發布到 ``ctx.approval``。

    :param ctx: 這個插件的 context。
    :param config: 目前沒有可調參數。
    """
    ctx.provide("approval", WebApproval(ctx))


__all__ = ["PendingApproval", "WebApproval", "approval_web_plugin"]
