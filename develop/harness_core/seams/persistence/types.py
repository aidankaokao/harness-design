"""[Service Definition] 持久化接縫（``ctx.persistence``）。

它會被換掉的原因是**部署規模**：個人用 SQLite 檔案，多人共用要 Postgres，測試要記憶體。
同一份 log，三種存法——所以是**單一實作**接縫，不是註冊表：「用哪一個」是部署決定，
不是使用者的業務決定。

⚠️ **沒有 provider 時 harness 照常運作，只是關掉就沒了。** 這裡跟核可接縫相反：核可缺席
要 fail closed（拒絕），持久化缺席只是少一個能力，不該讓 agent 不能跑。

設計理由與陷阱見 ``docs/persistence-design.md``。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Iterable, Sequence

from ...core.ids import SessionId
from ...core.session import SessionHeader
from ...core.session.types import SessionEvent


class PersistenceError(RuntimeError):
    """持久層拒絕了一個操作。"""


@dataclass(frozen=True, slots=True)
class SessionSummary:
    """列表用的中繼資料——**不含事件**。

    列清單時把每個 session 的事件都讀出來，開一次程式就要掃完整個資料庫。清單只需要
    「有哪些、多大、多新」。
    """

    header: SessionHeader
    event_count: int
    updated_at: int
    owner: str = "guest"
    title: str | None = None
    """去正規化的標題。

    **log 才是真相**（最後一筆 ``session/title``），這裡只是一份給清單用的快取——
    列表不能為了拿名字就把每個 session 的事件全讀出來，那樣懶載入就白做了。"""


class PersistenceProvider(ABC):
    """把 session log 存下來，並且叫得回來。

    寫入面（:meth:`append`/:meth:`flush`）由插件訂 ``session/event`` 驅動；讀取面由
    ``app/api.py`` 直接呼叫。同一個物件兼任兩者。

    **這裡沒有 start / close。** 開連線、建 schema、關閉前刷緩衝都是**掛載**的事，
    由 :class:`~harness_core.core.context.Service` 的 ``start``/``stop`` 負責。接縫契約
    只描述能力——把生命週期寫進來，等於逼每個 provider 都得長成 Service。
    """

    # ── 寫入 ────────────────────────────────────────────────────────────

    @abstractmethod
    def append(self, header: SessionHeader, events: Sequence[SessionEvent]) -> None:
        """把事件排進緩衝。**不落盤**——落盤在 :meth:`flush`。

        同步而且不做 I/O：它被 ``session/event`` 直接呼叫，一次 turn 可能有上百次
        （一次真實任務 751 個事件裡 644 個是 ``assistant/chunk``）。

        :param header: session 的中繼資料；第一次見到就順便建立列。
        :param events: 要寫的事件，依 ``seq`` 排好。
        """

    @abstractmethod
    async def flush(self, session_id: SessionId | None = None) -> None:
        """把緩衝真的寫進去，等寫完才回來。

        :param session_id: 只刷這一個；``None`` 表示全部。
        :raises PersistenceError: 寫入失敗。**不要吞掉**——不變式 #1 要求進了模型請求的
            東西必須能重建，寫不進去就是這個保證破了。
        """

    # ── 讀取 ────────────────────────────────────────────────────────────

    @abstractmethod
    async def list_sessions(self, owner: str | None = None) -> list[SessionSummary]:
        """列出存過的 session，最近更新的排前面。

        :param owner: 只列這個擁有者的；``None`` 表示全部。
        """

    @abstractmethod
    async def load(self, session_id: SessionId) -> tuple[SessionHeader, list[SessionEvent]]:
        """讀回一個完整的 session。

        :raises PersistenceError: 沒有這個 session。
        """

    @abstractmethod
    async def delete(self, session_id: SessionId) -> bool:
        """硬刪。事件一併刪掉。

        不做軟刪：資料庫裡養一堆「其實已經刪了」的資料，之後每個查詢都要記得排除它們，
        漏一次就是資料外洩。要留就先匯出。

        :returns: 真的刪到東西為 ``True``。
        """

    # ── 匯出 ────────────────────────────────────────────────────────────

    @abstractmethod
    async def export_jsonl(self, session_id: SessionId) -> Iterable[str]:
        """匯出成 JSONL，一行一筆（含結尾換行）。

        **匯出是傾印，不是翻譯**——欄位就是儲存的欄位。格式一旦要轉換，去識別化與重跑
        就會各自長出自己的解析器。
        """


__all__ = [
    "PersistenceError",
    "PersistenceProvider",
    "SessionSummary",
]
