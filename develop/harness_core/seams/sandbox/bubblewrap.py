"""[Service Provider] Linux 的 bubblewrap（``bwrap``）。

跟 seatbelt 同一個定位：**不需要 daemon、不需要 root、不需要裝 Docker**。多數發行版
一個 `apt install bubblewrap` 就有，而且 Flatpak 底下用的就是它。

## ⚠️ 這一支沒有在真機上驗過

開發機是 macOS。argv 的組法有測試（純函數），但「跑起來會怎樣」沒有實測過——所以
`available()` 只檢查有沒有 `bwrap`，而**真正的把關是 `self_test()`**：掛載時跑一個
最小指令，不通過就大聲失敗。

寫在這裡而不是假裝它驗過，是因為「以為有沙箱其實沒有」比「知道沒有」危險得多。

## 手法：整個根目錄唯讀，只有工作區可寫

```
--ro-bind / /          整台機器唯讀掛進來
--bind <工作區> <工作區>  只有這裡可寫
--tmpfs <憑證位置>       用空目錄蓋掉——擋讀取的方式是「讓它看到空的」
--unshare-net          斷網
```

`--tmpfs` 這招比 seatbelt 的 deny 規則乾淨：agent 看到的是一個空目錄，不是一個
「Operation not permitted」——**它不會知道那裡本來有東西**，也就不會想繞。
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from ...core.context import Context, plugin
from .types import Confinement, Sandbox, SandboxError

BWRAP = "bwrap"


def available() -> bool:
    """這台機器能不能用 bubblewrap。"""
    return sys.platform.startswith("linux") and shutil.which(BWRAP) is not None


def arguments(confinement: Confinement, *, shell: str = "/bin/sh") -> tuple[str, ...]:
    """組出 bwrap 的參數。

    純函數，所以測得起來——不必真的有一台 Linux 才知道參數對不對。

    :param confinement: 這次允許什麼。
    :param shell: 用哪個 shell 跑指令。
    :returns: ``bwrap`` 之後的參數（不含 ``bwrap`` 自己，也不含要跑的指令）。
    """
    limits = confinement.resolved()
    args: list[str] = [
        # 父行程死掉時子行程跟著死。少了它，被取消的 turn 會在背景留下孤兒。
        "--die-with-parent",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
    ]
    for path in (*limits.writable, *( (limits.tmpdir,) if limits.tmpdir else () )):
        args += ["--bind", str(path), str(path)]
    for path in limits.deny_read:
        # 用空目錄蓋掉。要蓋的東西不存在時 bwrap 會失敗，所以只蓋真的存在的。
        if Path(path).exists():
            args += ["--tmpfs", str(path)]
    if not limits.network:
        args.append("--unshare-net")
    args += ["--", shell, "-c"]
    return tuple(args)


class BubblewrapSandbox(Sandbox):
    """用 ``bwrap`` 把指令關起來。"""

    def __init__(self, shell: str = "/bin/sh") -> None:
        if not available():
            raise SandboxError("這台機器上找不到 bwrap（apt install bubblewrap）")
        self._shell = shell

    @property
    def description(self) -> str:
        return "Linux bubblewrap（bwrap）"

    def wrap(self, command: str, confinement: Confinement) -> tuple[str, ...]:
        return (BWRAP, *arguments(confinement, shell=self._shell), command)


@plugin()
def bubblewrap_sandbox_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`BubblewrapSandbox` 發布到 ``ctx.sandbox``。

    :param ctx: 這個插件的 context。
    :param config: ``{'shell': '/bin/sh'}``。
    :raises SandboxError: 找不到 ``bwrap``。
    """
    settings = config or {}
    ctx.provide("sandbox", BubblewrapSandbox(shell=settings.get("shell", "/bin/sh")))


__all__ = [
    "BWRAP",
    "BubblewrapSandbox",
    "arguments",
    "available",
    "bubblewrap_sandbox_plugin",
]
