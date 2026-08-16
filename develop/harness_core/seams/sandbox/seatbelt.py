"""[Service Provider] macOS 的 seatbelt（``sandbox-exec``）。

**選它的理由只有一個：使用者不用裝任何東西。** 這是一個桌面應用，要求先裝 Docker 會
在安裝那一步就掉一大截使用者，而「大部分人沒開的防護」等於沒有防護。

## ⚠️ Apple 說它 deprecated

`sandbox-exec` 的 man page 從 macOS 10.14 就寫著 deprecated，但它到現在還在，而且
Chrome、Firefox 用的是同一套底層（`sandbox_init`）。實務判斷：**它會活得比這個專案的
v1 久**，而且真的哪天沒了，換成容器 provider 是換一個檔案的事——這正是接縫的用途。

## 規則的形狀

```
(allow default)          ← 先全開
(deny file-write*)       ← 再關掉寫入
(allow file-write* ...)  ← 白名單放行工作區與暫存
(deny network*)
(deny file-read* ...)    ← 黑名單擋掉已知的憑證位置
```

**為什麼是「先全開再關」而不是「先全關再開」**：實測過反過來的版本，連 `/bin/echo`
都直接 SIGABRT——任何程式都要讀 dyld 快取、locale、共享函式庫，那份白名單列不完，而
漏一項的症狀是「所有指令都神秘地掛掉」。寫入與網路可以用白名單（真的只需要那幾個），
讀取不行。這個取捨寫在 `types.py`。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from ...core.context import Context, plugin
from .types import Confinement, Sandbox, SandboxError

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

ALWAYS_WRITABLE = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/dtracehelper")
"""這幾個不放行的話，連 `cmd > /dev/null` 都會失敗。"""


def available() -> bool:
    """這台機器能不能用 seatbelt。"""
    return sys.platform == "darwin" and Path(SANDBOX_EXEC).exists()


def profile(confinement: Confinement) -> str:
    """產生 SBPL 規則。

    純函數，所以規則長什麼樣子測得起來——不必真的 spawn 一個行程才知道有沒有寫對。

    :param confinement: 這次允許什麼。
    :returns: 可以餵給 ``sandbox-exec -p`` 的規則字串。
    """
    limits = confinement.resolved()
    # ⚠️ **不放行整個 $TMPDIR**（macOS 上那是使用者私有的目錄，裡面有別的應用的資料）。
    # 只放行共用的 /tmp 與我們自己配的那一個。見 types.Confinement.tmpdir。
    writable = [str(p) for p in limits.writable] + ["/private/tmp"]
    if limits.tmpdir:
        writable.append(str(limits.tmpdir))
    lines = [
        "(version 1)",
        # 先全開，再一項一項關。反過來連 echo 都跑不起來（見模組開頭）。
        "(allow default)",
        "(deny file-write*)",
        "(allow file-write*"
        + "".join(f' (subpath "{_escape(os.path.realpath(p))}")' for p in dict.fromkeys(writable))
        + "".join(f' (literal "{p}")' for p in ALWAYS_WRITABLE)
        + ")",
    ]
    if not limits.network:
        lines.append("(deny network*)")
    if limits.deny_read:
        # subpath 對檔案也成立（就是它自己），所以不必分目錄與檔案兩種寫法。
        lines.append(
            "(deny file-read*"
            + "".join(f' (subpath "{_escape(str(p))}")' for p in limits.deny_read)
            + ")"
        )
    return "\n".join(lines)


def _escape(path: str) -> str:
    """SBPL 是 S-expression，字串裡的引號與反斜線要跳脫。

    路徑裡有引號很罕見，但**罕見不是不會**——而這裡沒跳脫的後果是規則被截斷，
    然後沙箱安靜地變寬鬆。
    """
    return path.replace("\\", "\\\\").replace('"', '\\"')


class SeatbeltSandbox(Sandbox):
    """用 ``sandbox-exec`` 把指令關起來。"""

    def __init__(self, shell: str = "/bin/sh") -> None:
        if not available():
            raise SandboxError("這台機器沒有 sandbox-exec（只有 macOS 有）")
        self._shell = shell

    @property
    def description(self) -> str:
        return "macOS seatbelt（sandbox-exec）"

    def wrap(self, command: str, confinement: Confinement) -> tuple[str, ...]:
        # 規則走 -p 直接帶在 argv 上，不寫暫存檔：暫存檔要管生命週期，而且
        # **規則檔本身會落在檔案系統上**，那是一個沒必要的攻擊面。
        return (SANDBOX_EXEC, "-p", profile(confinement), self._shell, "-c", command)


@plugin()
def seatbelt_sandbox_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`SeatbeltSandbox` 發布到 ``ctx.sandbox``。

    :param ctx: 這個插件的 context。
    :param config: ``{'shell': '/bin/sh'}``。
    :raises SandboxError: 這台機器沒有 sandbox-exec。**大聲失敗**——要「有就用、
        沒有就算了」的判斷寫在組合期，不是這裡默默不掛。
    """
    settings = config or {}
    ctx.provide("sandbox", SeatbeltSandbox(shell=settings.get("shell", _shell())))


def _shell() -> str:
    return shutil.which("sh") or "/bin/sh"


__all__ = [
    "ALWAYS_WRITABLE",
    "SANDBOX_EXEC",
    "SeatbeltSandbox",
    "available",
    "profile",
    "seatbelt_sandbox_plugin",
]
