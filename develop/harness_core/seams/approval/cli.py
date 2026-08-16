"""[Service Provider] 在終端機詢問核可，以及一個自動放行的變體。"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from ...core.context import Context, plugin
from .types import ApprovalProvider, always_allowed, grant_always


class CliApproval(ApprovalProvider):
    """在終端機問 y / n / a。

    ``a`` 是「這個 session 內都放行**這個工具**」。有它是因為**核可疲勞本身就是安全
    問題**：同一件事問十次，使用者就會去加 ``--yes``，之後所有東西都不問了。給一個
    範圍明確的中間選項，比逼人在「每次都問」與「完全不問」之間二選一安全。

    授權記在 session log 而不是這個物件上——理由見 :mod:`.types`。CLI 只有一個
    session，存哪裡看起來都一樣；但兩個 provider 用同一套推導，範圍與稽核記錄才不會
    因為 UI 不同而不同。
    """

    def __init__(self, *, stream: Any = None) -> None:
        """
        :param stream: 輸出詢問的串流；預設 ``sys.stderr``，才不會污染 stdout。
        """
        self._stream = stream or sys.stderr

    async def request(self, execution: Any, reason: str | None) -> bool:
        agent = getattr(execution, "agent", None)
        if always_allowed(agent, execution.name):
            return True
        args = json.dumps(execution.arguments, ensure_ascii=False)[:400]
        prompt = f"\n需要核可：{execution.name} {args}"
        if reason:
            prompt += f"\n原因：{reason}"
        prompt += f"\n放行嗎？[y=這次 / a=本次 session 都放行 {execution.name} / N=拒絕] "
        # input() 是阻塞的——直接呼叫會卡住整個 event loop，連帶卡住其他 agent。
        answer = (await asyncio.to_thread(self._ask, prompt)).strip().lower()
        if answer in {"a", "always"}:
            grant_always(agent, execution.name, str(execution.call_id))
            return True
        return answer in {"y", "yes"}

    def _ask(self, prompt: str) -> str:
        print(prompt, end="", file=self._stream, flush=True)
        try:
            return input()
        except EOFError:
            # 沒有互動終端時視為拒絕，而不是放行——fail closed。
            return "n"


class AutoApproval(ApprovalProvider):
    """一律放行。**只給自動化與測試用**，不要當成部署預設。"""

    async def request(self, execution: Any, reason: str | None) -> bool:
        return True


@plugin()
def approval_cli_plugin(ctx: Context, config: Any = None) -> None:
    """把終端機核可發布到 ``ctx.approval``。

    :param ctx: 這個插件的 context。
    :param config: ``{'auto': bool}``——``True`` 改用一律放行的變體。
    """
    settings = config or {}
    provider = AutoApproval() if settings.get("auto") else CliApproval()
    ctx.provide("approval", provider)


__all__ = ["AutoApproval", "CliApproval", "approval_cli_plugin"]
