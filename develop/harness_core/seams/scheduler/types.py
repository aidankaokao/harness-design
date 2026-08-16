"""[Service Definition] 排程接縫（``ctx.scheduler``）。

**單一實作型**：一個部署一個排程器。之後要換成 cron、Celery、Kubernetes CronJob，
那是部署決定，不是使用者的業務決定。

⚠️ **這一版沒有工具。** agent 不能自己排程——「agent 可以安排自己未來執行」是一個
大得多的授權問題（誰批准的？跑幾次？停不停得下來？），不該搭在第一個場景上一起做。
job 由組合設定提供。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Awaitable, Callable, TypeAlias

from ...core.disposable import Disposer


class SchedulerError(RuntimeError):
    """job 設定不合法，或觸發失敗。"""


@dataclass(frozen=True, slots=True)
class Job:
    """一件排定要做的事。"""

    id: str
    prompt: str
    """要交代 agent 的事，就是使用者會打的那段話。"""
    allow: tuple[str, ...] = ()
    """**預先授權**的工具白名單。

    這是無人值守 turn 的授權來源——沒有人可以按核可，所以授權必須事前寫好。空的話
    這個 job 一個工具都不能用（fail closed），不是「全部都可以」。
    """
    every_seconds: float | None = None
    """每隔幾秒跑一次。跟 :attr:`at` 二擇一。"""
    at: str | None = None
    """每天幾點跑，``"HH:MM"``。跟 :attr:`every_seconds` 二擇一。"""
    route: str | None = None
    """用哪條 LLM 路由；留空用「使用中」的那條。"""
    model: str | None = None
    notify_on_error: str | None = None
    """跑失敗時要通知哪條管道。

    ⚠️ **這不是可有可無的欄位。** 無人值守的 turn 失敗時沒有人會發現——而「報告沒寄來」
    跟「今天沒異常」在收件匣裡長得一模一樣。
    """
    metadata: dict[str, str] = field(default_factory=dict)

    def validate(self) -> None:
        """檢查設定合不合法。

        :raises SchedulerError: 缺欄位或兩種時間都給了/都沒給。
        """
        if not self.id:
            raise SchedulerError("job 沒有 id")
        if not self.prompt.strip():
            raise SchedulerError(f"job '{self.id}' 沒有 prompt")
        given = [x is not None for x in (self.every_seconds, self.at)]
        if sum(given) != 1:
            raise SchedulerError(
                f"job '{self.id}' 要剛好指定一種時間：every_seconds 或 at"
            )
        if self.every_seconds is not None and self.every_seconds <= 0:
            raise SchedulerError(f"job '{self.id}' 的 every_seconds 要大於 0")
        if self.at is not None and not _valid_time(self.at):
            raise SchedulerError(f"job '{self.id}' 的 at='{self.at}' 不是 HH:MM")


def _valid_time(text: str) -> bool:
    hour, _, minute = text.partition(":")
    if not (hour.isdigit() and minute.isdigit()):
        return False
    return 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59


@dataclass(frozen=True, slots=True)
class JobRun:
    """一次執行的結果。"""

    job: Job
    session_id: str
    ok: bool
    reason: str = "completed"
    """turn 的結束原因，或一句錯誤訊息。"""


JobRunner: TypeAlias = Callable[[Job], Awaitable[JobRun]]
"""真正把一個 job 跑起來的函式。"""


class Scheduler(ABC):
    """按時間觸發 job。

    **它只管時間，不管怎麼跑。** 「建一個 agent、餵 prompt、收尾」是政策，住在
    ``plugins/unattended.py``；排程器只負責在對的時候呼叫它。跟
    ``AgentRegistry.set_factory`` 同一個手法——這樣換排程器不用連帶重寫怎麼跑 turn。
    """

    @abstractmethod
    def set_runner(self, runner: JobRunner) -> Disposer:
        """註冊真正執行 job 的函式。

        :param runner: 執行器。
        :returns: 清空執行器用的冪等 Disposer。
        :raises SchedulerError: 已經註冊過了。
        """

    @abstractmethod
    def register(self, job: Job) -> Disposer:
        """排一個 job。

        :param job: 要排的工作。
        :returns: 取消排程用的冪等 Disposer。
        :raises SchedulerError: job 設定不合法，或 id 重複。
        """

    @abstractmethod
    def jobs(self) -> list[Job]:
        """目前排著的 job。"""

    @abstractmethod
    async def trigger(self, job_id: str) -> JobRun:
        """**立刻**跑一次，不等時間到。

        存在的理由有兩個，而且兩個都重要：測試不必等時鐘；使用者要一個「現在跑一次」
        的按鈕來確認 job 設對了——排程最糟的失敗模式是「設好了，然後每天安靜地什麼
        都沒發生」。

        :param job_id: 要跑的 job。
        :returns: 這次執行的結果。
        :raises SchedulerError: 沒有這個 job。
        """


__all__ = ["Job", "JobRun", "JobRunner", "Scheduler", "SchedulerError"]
