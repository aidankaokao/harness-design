"""[Service Definition] 沙箱接縫（``ctx.sandbox``）。

**單一實作型**：一台機器上就是那一套隔離手段，不是使用者的業務決定。

## 它擋的是「工具執行」，不是這個應用

沙箱包住的是 agent 跑出去的**子行程**（`bash`）。使用者透過介面開檔案、選資料夾、
匯出報告，那是應用自己在做的事，完全不受影響。

⚠️ **`web_fetch` 與 LLM 請求都是主行程發的，不在沙箱裡。** 所以「沙箱斷網」不會讓模型
不能用，它只擋子行程裡的 `curl` / `pip install`。網路那條出口由 `seams/web/guard.py`
治理——**兩條出口分開，各自有各自的機制**。

## 三種強度不一樣的防護

| 面向 | 手段 | 強度 |
|---|---|---|
| **寫入** | 白名單：只有工作區與暫存目錄可寫 | 強。沒列到的地方就是寫不了 |
| **網路** | 預設整個關掉 | 強 |
| **讀取** | 黑名單：擋掉已知的憑證位置 | ⚠️ **弱** |

讀取為什麼只能用黑名單：白名單會把系統路徑一起擋掉，而任何程式（連 `/bin/echo`）都要
讀 dyld 快取、locale、共享函式庫——實測用讀取白名單時，連 `echo` 都直接 SIGABRT。

所以讀取這一層**擋得住「模型自己去翻 ~/.ssh」，擋不住「我沒想到的那個檔案」**。它是
`CLAUDE.md` 憑證防護兩層的延伸，不是取代品：主線仍然是**不要讓憑證出現在 agent 拿得到
的地方**。

## 沙箱綁的是工作區，不是使用者

`ExecutionWorld` 從第一天就是「事情在哪裡發生」。沙箱不是新概念，是它的限制版本——所以
綁定的鍵是工作區，不是使用者、更不是一個 UUID（UUID 對不回任何人看得懂的東西，留下來
的孤兒容器你不會知道那是誰的）。

之後有帳號了也不用改這一層：一個帳號 → 一個工作區 → 自然一人一沙箱。

⚠️ **`state/` 永遠留在主機**，沙箱只給工作區。這是「state 與 workspace 平行不巢狀」
那條規則的延伸，也讓沙箱變成**可丟棄的**：壞了就重建，沒有任何東西住在裡面。
"""

from __future__ import annotations

import asyncio
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

SELF_TEST_MARK = "harness-sandbox-ok"
"""自我測試要看到的字。"""


class SandboxError(RuntimeError):
    """沙箱建不起來，或建起來但不能用。"""


@dataclass(frozen=True, slots=True)
class Confinement:
    """這一次執行允許什麼。"""

    writable: tuple[Path, ...] = ()
    """可寫的目錄（工作區、暫存）。**其餘一律唯讀。**"""
    deny_read: tuple[Path, ...] = field(default_factory=tuple)
    """明確擋掉讀取的路徑（憑證位置、`state/`）。不存在的路徑列著也沒關係。"""
    network: bool = False
    """子行程能不能連網。**預設不行。**"""
    tmpdir: Path | None = None
    """給子行程用的暫存目錄；會被設成它的 ``TMPDIR``，而且可寫。

    ⚠️ **不要直接放行整個系統暫存目錄。** macOS 的 `$TMPDIR` 是
    `/var/folders/<使用者>/…`——那是**這個使用者私有的**目錄，裡面有其他應用的快取與
    暫存資料。第一版就是這樣寫的，測試立刻抓到：一個「寫在工作區外面」的檔案照樣寫
    成功了，因為它剛好落在 `$TMPDIR` 底下。

    共用的 `/tmp`（macOS 上是 `/private/tmp`）另外放行——它本來就是所有人都寫得進去的
    刮擦區，而很多腳本會寫死那個路徑。
    """

    def resolved(self) -> "Confinement":
        """把路徑正規化。

        ⚠️ macOS 上 `/tmp` 是指向 `/private/tmp` 的連結，而沙箱規則比對的是**解析後**
        的路徑——寫 `/tmp` 的規則對 `/private/tmp` 的存取不生效，症狀是「規則明明寫了
        卻還是被擋」。

        :returns: 每個路徑都經過 realpath 的副本。
        """
        return Confinement(
            writable=tuple(_real(p) for p in self.writable),
            deny_read=tuple(_real(p) for p in self.deny_read),
            network=self.network,
            tmpdir=_real(self.tmpdir) if self.tmpdir else None,
        )


class Sandbox(ABC):
    """把一個指令包成「在限制底下執行」的指令。"""

    @property
    @abstractmethod
    def description(self) -> str:
        """用的是哪一套隔離，一句話。會寫進啟動訊息與 `/api/info`。"""

    @abstractmethod
    def wrap(self, command: str, confinement: Confinement) -> tuple[str, ...]:
        """把一行 shell 指令包成完整的 argv。

        :param command: 模型給的指令（原樣，**不做任何字串處理**——過濾指令內容是
            擋不住的遊戲，沙箱的意義正是不必去猜指令會做什麼）。
        :param confinement: 這次允許什麼。
        :returns: 可以直接丟給 ``create_subprocess_exec`` 的 argv。
        :raises SandboxError: 這台機器上做不到。
        """

    async def self_test(self, confinement: Confinement) -> None:
        """跑一個最小的指令，確認沙箱真的能用。

        ⚠️ **這一步不能省。** 規則寫錯的時候，macOS 的沙箱是讓行程直接 SIGABRT——
        每一個 `bash` 都會神秘地失敗，而錯誤訊息不會提到沙箱。實測第一版規則就是這樣
        （連 `/bin/echo` 都跑不起來）。

        寧可在啟動時大聲失敗，也不要讓使用者在第五個工具呼叫時才發現。

        :param confinement: 要測的限制。
        :raises SandboxError: 沙箱起不來或行為不如預期。
        """
        argv = self.wrap(f"printf %s {SELF_TEST_MARK}", confinement)
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(confinement.writable[0]) if confinement.writable else None,
            )
            out, err = await asyncio.wait_for(process.communicate(), timeout=20)
        except (OSError, asyncio.TimeoutError) as exc:
            raise SandboxError(f"{self.description} 起不來：{exc}") from None
        if SELF_TEST_MARK not in out.decode("utf-8", "replace"):
            raise SandboxError(
                f"{self.description} 的自我測試沒有通過"
                f"（離開碼 {process.returncode}）：{err.decode('utf-8', 'replace')[:300]}"
            )


def _real(path: Path | str) -> Path:
    return Path(os.path.realpath(str(path)))


def home_secrets(home: Path | None = None) -> tuple[Path, ...]:
    """家目錄裡**已知會放憑證**的位置。

    這份清單是黑名單，所以它一定不完整——列的是「常見到值得寫死」的那些。真正的防線
    是憑證不要出現在 agent 拿得到的地方（`CLAUDE.md`）。

    :param home: 家目錄；省略用目前使用者的。
    :returns: 要擋掉讀取的路徑。
    """
    root = home or Path.home()
    return tuple(
        root / name
        for name in (
            ".ssh",
            ".aws",
            ".gnupg",
            ".kube",
            ".docker",
            ".config/gcloud",
            ".netrc",
            ".npmrc",
            ".pypirc",
            ".git-credentials",
            ".env",
        )
    )


__all__ = [
    "SELF_TEST_MARK",
    "Confinement",
    "Sandbox",
    "SandboxError",
    "home_secrets",
]
