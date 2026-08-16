"""[Service Definition] 通知接縫（``ctx.notify``）。

**註冊表型**：一家公司會同時有「寄給主管的 email」「丟進產線群組的 Teams」「異常才
發的 LINE」。用哪一個是**使用者的業務決定**，而且要並存——所以是註冊表，不是單一實作。

⚠️ **對無人值守的 turn 來說，這不是附加功能，是輸出裝置。** 排程在早上八點跑完一份
報告，沒有人在看畫面；沒有 notify，那份報告就跟沒產生一樣。見
``docs/scheduled-report-design.md`` §1。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class NotifyError(RuntimeError):
    """送不出去。"""


@dataclass(frozen=True, slots=True)
class Notification:
    """一則要送出去的訊息。

    刻意只有三個欄位。**不放 ``to``**——收件人是**管道的設定**，不是每次呼叫的參數：
    讓模型自己填收件人，等於把「這封信可以寄給誰」交給模型決定。
    """

    subject: str
    body: str
    attachments: tuple[str, ...] = field(default_factory=tuple)
    """要附上的檔案，**工作區內的相對路徑**。

    由 Consumer 負責解析與確認沒有逃出工作區——provider 收到的已經是可以直接讀的
    絕對路徑。
    """


class NotifyChannel(ABC):
    """一條把訊息送出去的管道。"""

    @property
    @abstractmethod
    def description(self) -> str:
        """這條管道會送到哪，一句話。

        **會被寫進工具描述給模型看**，所以要寫得像「email 給生產部主管」，不是
        ``SmtpMailer(host=...)``。模型靠這句話決定該用哪一條。
        """

    @abstractmethod
    async def send(self, message: Notification, attachments: tuple[str, ...] = ()) -> str:
        """把訊息送出去，等它真的送完。

        :param message: 要送的內容。
        :param attachments: 已經解析好的絕對路徑；provider 直接讀就好。
        :returns: 一句收據（送到哪、什麼時候），會回給模型。
        :raises NotifyError: 送不出去。**不要吞掉**——無人值守的 turn 沒有人會發現
            信沒寄出去，而「報告沒寄來」跟「今天沒異常」在收件匣裡長得一模一樣。
        """


__all__ = ["NotifyChannel", "NotifyError", "Notification"]
