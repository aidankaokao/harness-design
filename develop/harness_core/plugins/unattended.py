"""無人值守的 turn：由排程觸發、沒有人可以按核可。

目前所有 turn 都由使用者發起。排程是**系統發起**的，這打破兩個一直成立的假設：

**① 沒有人可以按核可。** ``ask`` 模式在早上八點等於整輪卡死到你上班。解法**不是**
退回 ``allow``（那等於沒有防護），而是**預先授權**：job 宣告白名單，其餘一律拒絕。

> 授權的**來源**變了（不是當場問人，是事前寫在 job 裡），但「守衛只能拒絕」那條沒有
> 變。不變式 #4 在無人值守下同樣成立——白名單只能跳過「問人」，翻不掉任何一道拒絕。

**② 產出沒有地方去。** 沒有人在看畫面，所以失敗必須主動說出來。見 §失敗通知。

設計見 ``docs/scheduled-report-design.md``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from ..core.agent import AgentOptions, CreateAgentOptions
from ..core.context import Context, plugin
from ..core.ids import SessionId
from ..core.message import text_message
from ..core.scope import restriction
from ..core.session.types import TITLE
from ..core.tools.types import Allow, Deny
from ..seams.notify.tool import notify_tool
from ..seams.notify.types import NotifyError, Notification
from ..seams.scheduler.types import Job, JobRun

logger = logging.getLogger(__name__)

NOTIFY_TOOL = "notify"


@dataclass(frozen=True, slots=True)
class UnattendedConfig:
    """無人值守 turn 的設定。"""

    cwd: str | None = None
    """job agent 的工作區。"""
    clock: Callable[[], datetime] | None = None
    """現在幾點——session id 要帶時戳，而且 prompt 裡會告訴 agent 今天是哪天。"""


def unattended_setup(job: Job):
    """做一個 ``CreateAgentOptions.setup``，把這個 job 的授權套到 agent 上。

    **兩層，方向相反：**

    1. **收窄 scope** —— 白名單外的工具在這個 agent 眼裡**不存在**（連 schema 都看
       不到），所以它不會去試、也不會浪費一輪在被拒絕上
    2. **預先授權** —— ``tools/pre-execute`` 對白名單內的回 ``Allow``，外的回 ``Deny``

    第 2 層在第 1 層之後看起來多餘。**它不是多餘的**：restrict 管「看得見什麼」，
    pre-execute 管「准不准做」。哪天有人加了一個從別的路徑註冊工具的插件，第 1 層就
    漏了；兩層都在，漏一層還有一層。

    :param job: 要套用的 job。
    :returns: 可以傳給 ``CreateAgentOptions(setup=...)`` 的函式。
    """
    allowed = frozenset(job.allow)

    def setup(ctx: Context) -> None:
        # ⚠️ 白名單是空的就是**一個工具都不能用**，不是「全部都可以」。fail closed。
        ctx.tools.restrict(restriction(allow=allowed), ctx.scope)

        # notify 預設**不在全域工具集**裡（見 seams/notify/tool.py 開頭）：它會把東西
        # 送出系統之外，而工具只要在手邊模型就會用。無人值守的 turn 需要它當輸出裝置，
        # 所以在這裡、而且**只在 job 明確寫了它的時候**，註冊進這個 agent 自己的 scope。
        if NOTIFY_TOOL in allowed and ctx.has("notify") and ctx.has("world"):
            ctx.tools.register(notify_tool(ctx.notify, ctx.world), ctx.scope)

        async def pre_execute(execution: Any, next_: Any) -> Any:
            if execution.name not in allowed:
                return Deny(f"job '{job.id}' 沒有預先授權 '{execution.name}'")
            # 呼叫 next_() 才算委派——後面的政策與守衛照跑。這裡只是把「要問人」
            # 這一步換成「事前已經授權過了」，不是放行一切。
            decision = await next_()
            return Allow() if _is_ask(decision) else decision

        # ⚠️ **一定要 prepend。** 權限政策收到要問人的工具時會直接回 `Ask` 而**不呼叫
        # next_()**（刻意短路）。排在它後面的話這個 listener 根本不會被執行到，排程就
        # 會停在一個沒有人會回答的核可上——而且症狀是「卡住」，不是「報錯」。
        ctx.on("tools/pre-execute", pre_execute, prepend=True)

    return setup


def _is_ask(decision: Any) -> bool:
    return getattr(decision, "kind", None) == "ask"


@plugin("scheduler", "agents")
def unattended_plugin(ctx: Context, config: Any = None) -> None:
    """讓排程器有辦法真的把 job 跑起來。

    :param ctx: 這個插件的 context。
    :param config: :class:`UnattendedConfig`。
    """
    settings = config if isinstance(config, UnattendedConfig) else UnattendedConfig()
    clock = settings.clock or datetime.now

    async def run(job: Job) -> JobRun:
        now = clock()
        session_id = SessionId(f"job-{job.id}-{now.strftime('%Y%m%d-%H%M%S')}")
        agent = await ctx.agents.create(
            CreateAgentOptions(
                id=session_id,
                options=_options_for(ctx, job),
                cwd=settings.cwd,
                setup=unattended_setup(job),
            )
        )
        agent.session.append(TITLE, {"title": f"排程 {job.id}", "source": "scheduler"})
        try:
            agent.followup(text_message(_prompt_for(job, now), id=f"{session_id}-1"))
            await agent.when_idle()
            reason = _end_reason(agent)
            run = JobRun(
                job=job, session_id=str(session_id), ok=reason == "completed", reason=reason
            )
        finally:
            # 建了就要拆。不拆的話每天多一個活的 agent 掛在記憶體裡，而且它的
            # scoped 註冊（restrict、pre-execute）也會一直留著。
            await ctx.agents.dispose(session_id)

        if not run.ok:
            await _report_failure(ctx, run)
        return run

    ctx.scheduler.set_runner(run)


def _options_for(ctx: Context, job: Job) -> AgentOptions:
    active = ctx.settings.active() if ctx.has("settings") else None
    return AgentOptions(
        provider=job.route or (active.name if active else ""),
        model=job.model or (active.model if active else ""),
    )


def _prompt_for(job: Job, now: datetime) -> str:
    """job 的 prompt 前面補上「現在幾點」。

    ⚠️ **模型不知道今天幾號。** 「查昨天的資料」對它來說沒有意義，除非有人告訴它今天
    是哪一天——而互動使用時那個資訊是使用者順口帶進來的，無人值守沒有人可以順口。
    """
    return f"（現在是 {now.strftime('%Y-%m-%d %H:%M')}，這是一次排程執行）\n\n{job.prompt}"


def _end_reason(agent: Any) -> str:
    for event in reversed(agent.session.events):
        if event.type == "turn/end":
            return str(event.data.get("reason", "completed"))
    return "沒有跑出任何 turn"


async def _report_failure(ctx: Context, run: JobRun) -> None:
    """跑失敗了就主動通知。

    ⚠️ **沒有這一段，失敗就是靜默的**——「報告沒寄來」跟「今天沒異常」在收件匣裡長得
    一模一樣，而且會一直長得一樣，直到有人月底對帳才發現三個星期沒收到。
    """
    channel = run.job.notify_on_error
    if not channel or not ctx.has("notify"):
        logger.error("job '%s' 失敗（%s），而且沒有設失敗通知", run.job.id, run.reason)
        return
    try:
        await ctx.notify.send(
            channel,
            Notification(
                subject=f"[排程失敗] {run.job.id}",
                body=(
                    f"job：{run.job.id}\n"
                    f"session：{run.session_id}\n"
                    f"結束原因：{run.reason}\n\n"
                    f"指示內容：\n{run.job.prompt}"
                ),
            ),
        )
    except NotifyError:
        # 通知也失敗了就只剩 log。這是最後一道，不能再往上拋——拋出去會讓排程器
        # 把「job 失敗」變成「排程器壞掉」。
        logger.exception("job '%s' 失敗，而且失敗通知也送不出去", run.job.id)


__all__ = ["UnattendedConfig", "unattended_plugin", "unattended_setup"]
