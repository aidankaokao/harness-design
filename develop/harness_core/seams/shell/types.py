"""[Service Definition] Shell 執行接縫（``ctx.shell``）。

**單一實作型**，理由跟 ``ctx.fs`` 一樣：「在哪裡跑指令」是部署決定。

而且它必須跟 ``ctx.fs`` 讀**同一個** :class:`~harness_core.seams.world.ExecutionWorld`
——否則會出現「bash 寫得進去、read 讀不到」這種讓模型發瘋的分裂。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ShellResult:
    """一次指令執行的結果。"""

    stdout: str
    stderr: str
    exit_code: int | None
    """行程的離開碼；被信號終止時為 ``None``。"""
    signal: str | None = None
    truncated: bool = False
    """輸出是否被截斷。UI 才不會把不完整的輸出呈現成完整的。"""
    timed_out: bool = False


class ShellExecutor(ABC):
    """執行 shell 指令。provider 把「本機 / 沙箱 / 遠端」的差異關在自己裡面。"""

    @abstractmethod
    async def run(self, command: str, *, timeout_seconds: float) -> ShellResult:
        """跑一個指令，等它結束。

        工作目錄由執行世界決定，**不由呼叫端指定**——不然 fs 與 shell 就可能各自
        confine 到不同的地方。

        :param command: 要執行的 shell 指令。
        :param timeout_seconds: 等多久後放棄。
        :returns: 擷取到的輸出與離開狀態。
        """


__all__ = ["ShellExecutor", "ShellResult"]
