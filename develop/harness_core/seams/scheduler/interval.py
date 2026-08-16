"""[Service Provider] 行程內的排程器：一個 job 一條 asyncio task。

夠一個部署用。要換成 cron、Celery 或 Kubernetes CronJob 是**部署決定**——那時候換
掉這個檔案，`plugins/unattended.py` 一行都不用改。

⚠️ **同一個 job 不會重疊執行。** 迴圈是「等時間 → 跑完 → 再等」，所以一次跑了 20 分鐘
的話，下一次就順延。這是刻意的：報表 job 重疊執行只會寄出兩份互相矛盾的信。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from ...core.context import Service
from ...core.disposable import Disposer, once
from .types import Job, JobRun, JobRunner, Scheduler, SchedulerError

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SchedulerConfig:
    """排程器設定。"""

    clock: Callable[[], datetime] | None = None
    """現在幾點。**留一個注入點**：`at="08:00"` 要算「距離下一次八點還有多久」，
    寫死 ``datetime.now()`` 的測試只能等到明天早上才驗得了。"""
    autostart: bool = True
    """掛載後就開始跑時間迴圈。測試通常關掉，只用 :meth:`trigger`。"""


class IntervalScheduler(Scheduler, Service):
    """按間隔或每日時間觸發 job（``ctx.scheduler``）。"""

    name = "scheduler"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        Service.__init__(self, ctx, config)
        settings = config if isinstance(config, SchedulerConfig) else SchedulerConfig()
        self._clock = settings.clock or datetime.now
        self._autostart = settings.autostart
        self._jobs: dict[str, Job] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._runner: JobRunner | None = None

    async def stop(self) -> None:
        # 停之前把時間迴圈收乾淨。留著的話行程關不掉，而且會在拆到一半的 context 上
        # 觸發一次 job。
        for task in list(self._tasks.values()):
            task.cancel()
        for task in list(self._tasks.values()):
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()

    # ── 契約 ────────────────────────────────────────────────────────────

    def set_runner(self, runner: JobRunner) -> Disposer:
        if self._runner is not None:
            raise SchedulerError("已經註冊過 job 執行器了")
        self._runner = runner

        def clear() -> None:
            if self._runner is runner:
                self._runner = None

        return self.ctx.effect(once(clear))

    def register(self, job: Job) -> Disposer:
        job.validate()
        if job.id in self._jobs:
            raise SchedulerError(f"job '{job.id}' 已經排過了")
        self._jobs[job.id] = job
        if self._autostart:
            self._tasks[job.id] = asyncio.create_task(
                self._loop(job), name=f"job:{job.id}"
            )
        self.ctx.emit("scheduler/jobs-changed")

        def unregister() -> None:
            if self._jobs.get(job.id) is not job:
                return
            del self._jobs[job.id]
            task = self._tasks.pop(job.id, None)
            if task is not None:
                task.cancel()
            self.ctx.emit("scheduler/jobs-changed")

        return self.ctx.effect(once(unregister))

    def jobs(self) -> list[Job]:
        return list(self._jobs.values())

    async def trigger(self, job_id: str) -> JobRun:
        job = self._jobs.get(job_id)
        if job is None:
            raise SchedulerError(
                f"沒有 job '{job_id}'。已排的：{sorted(self._jobs) or '（一個都沒有）'}"
            )
        return await self._run(job)

    # ── 內部 ────────────────────────────────────────────────────────────

    async def _loop(self, job: Job) -> None:
        while True:
            await asyncio.sleep(self._delay(job))
            await self._run(job)

    def _delay(self, job: Job) -> float:
        if job.every_seconds is not None:
            return job.every_seconds
        return _until_next(self._clock(), str(job.at))

    async def _run(self, job: Job) -> JobRun:
        if self._runner is None:
            # 沒有執行器 = 排程器空轉。**大聲一點**，因為它的失敗症狀是「什麼都沒發生」，
            # 那是所有失敗裡最難察覺的一種。
            raise SchedulerError("沒有註冊 job 執行器（要掛 unattended 插件）")
        self.ctx.emit("scheduler/fired", job)
        try:
            run = await self._runner(job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("job '%s' 執行器丟錯", job.id)
            run = JobRun(job=job, session_id="", ok=False, reason=str(exc))
        self.ctx.emit("scheduler/finished", run)
        return run


def _until_next(now: datetime, at: str) -> float:
    """距離下一次 ``HH:MM`` 還有幾秒。

    已經過了今天那個時間就算明天的。**不會回 0 或負數**——回 0 的話迴圈會在同一秒
    連跑好幾次。
    """
    hour, _, minute = at.partition(":")
    target = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(1.0, (target - now).total_seconds())


__all__ = ["IntervalScheduler", "SchedulerConfig"]
