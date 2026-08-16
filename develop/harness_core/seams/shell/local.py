"""[Service Provider] 在本機跑 shell 指令。"""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Callable, Iterable

from ...core.context import Context, plugin
from ..sandbox.types import Confinement, Sandbox
from ..world import ExecutionWorld
from .types import ShellExecutor, ShellResult

MAX_OUTPUT_BYTES = 100_000
"""擷取輸出的上限。超過就截斷並標記——把整份 build log 塞進 context 沒有意義。"""

SECRET_NAME_PATTERN = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.IGNORECASE
)
"""會從子行程環境裡拿掉的變數名樣式。

**這是第一層防護**：模型跑一次 ``env`` 就能把你的 API key 讀進 tool result，而
tool result 會進 session log、進模型的 context、進之後每一次請求。所以憑證根本不該
出現在子行程的環境裡。

第二層是 :mod:`harness_core.plugins.secret_redaction`（防止從檔案讀到）。單靠遮蔽
不夠——被 base64 或切段的值就比對不到了，所以「一開始就不要給」才是主要防線。
"""


class LocalShell(ShellExecutor):
    """在執行世界的工作區裡 spawn 行程。"""

    def __init__(
        self,
        world: ExecutionWorld,
        *,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        hidden_env: Iterable[str] = (),
        hidden_env_source: Callable[[], Iterable[str]] | None = None,
        hide_secret_names: bool = True,
        sandbox: Sandbox | None = None,
        confinement: Confinement | None = None,
    ) -> None:
        """
        :param world: fs 與 shell 共享的世界；工作目錄從這裡來。
        :param max_output_bytes: 每個串流的擷取上限。
        :param hidden_env: 額外要從子行程環境拿掉的變數名。
        :param hidden_env_source: **每次執行才問一次**的變數名來源。路由是使用者在
            執行期註冊的，掛載當下還不知道有哪些憑證參照——寫死一份清單會漏掉之後
            才新增的那些。
        :param hide_secret_names: 是否一併拿掉名字看起來像憑證的變數
            （見 :data:`SECRET_NAME_PATTERN`）。
        :param sandbox: 有的話，指令會**包在沙箱裡**執行（`seams/sandbox/`）。
            ``None`` 就是現況：只有工作區邊界與憑證過濾。
        :param confinement: 沙箱允許什麼；有沙箱時必填。
        """
        self._world = world
        self._max_output = max_output_bytes
        self._hidden = frozenset(hidden_env)
        self._hidden_source = hidden_env_source
        self._hide_secret_names = hide_secret_names
        self._sandbox = sandbox
        self._confinement = confinement or Confinement()

    async def run(self, command: str, *, timeout_seconds: float) -> ShellResult:
        process = await self._spawn(command)
        try:
            out, err = await asyncio.wait_for(
                process.communicate(), timeout=timeout_seconds
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return ShellResult(
                stdout="", stderr=f"指令超過 {timeout_seconds} 秒", exit_code=None,
                timed_out=True,
            )

        stdout, cut_out = self._clip(out)
        stderr, cut_err = self._clip(err)
        code = process.returncode
        return ShellResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=code if code is None or code >= 0 else None,
            signal=f"SIG{-code}" if code is not None and code < 0 else None,
            truncated=cut_out or cut_err,
        )

    async def _spawn(self, command: str):
        """開一個子行程——有沙箱就包起來。

        ⚠️ **指令字串原樣傳進去，不做任何過濾。** 想從指令內容判斷它會不會做壞事是
        擋不住的遊戲（`$(echo cm0gLXJm | base64 -d)`），而沙箱的意義正是**不必去猜**。
        """
        common = dict(
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self._world.workspace_root),
            env=self._child_env(),
        )
        if self._sandbox is None:
            return await asyncio.create_subprocess_shell(command, **common)
        argv = self._sandbox.wrap(command, self._confinement)
        return await asyncio.create_subprocess_exec(*argv, **common)

    def _child_env(self) -> dict[str, str]:
        """子行程看得到的環境——憑證已經拿掉。

        :returns: 過濾後的環境變數。
        """
        env = {
            name: value
            for name, value in os.environ.items()
            if not self._is_secret(name)
        }
        # 沙箱只放行我們自己配的暫存目錄，所以子行程的 TMPDIR 要指到那裡——不然
        # 每一個會寫暫存檔的工具（python、git、compiler）都會在沙箱裡失敗。
        if self._sandbox is not None and self._confinement.tmpdir:
            env["TMPDIR"] = str(self._confinement.tmpdir)
        return env

    def _is_secret(self, name: str) -> bool:
        if name in self._hidden:
            return True
        # 每次執行才問：路由是執行期註冊的，掛載當下不知道有哪些憑證參照。
        if self._hidden_source is not None and name in set(self._hidden_source()):
            return True
        return self._hide_secret_names and bool(SECRET_NAME_PATTERN.search(name))

    def _clip(self, raw: bytes) -> tuple[str, bool]:
        text = raw.decode("utf-8", errors="replace")
        if len(text) <= self._max_output:
            return text, False
        return text[: self._max_output] + "\n…（輸出已截斷）", True


@plugin("world")
def shell_local_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`LocalShell` 發布到 ``ctx.shell``。

    :param ctx: 這個插件的 context。
    :param config: ``{'max_output_bytes': int, 'hidden_env': [str],
        'hide_secret_names': bool}``。
    """
    settings = config or {}
    # ⚠️ 沙箱是**可選的依賴**：沒有它 shell 照跑（只是少一層）。所以這裡用 ctx.has
    # 而不是把 "sandbox" 寫進 @plugin 的宣告——寫進去的話，沒有沙箱的平台上連 shell
    # 都不會掛，那是把「少一層防護」升級成「整個功能不見」。
    sandbox = ctx.sandbox if ctx.has("sandbox") else None
    ctx.provide(
        "shell",
        LocalShell(
            ctx.world,
            max_output_bytes=settings.get("max_output_bytes", MAX_OUTPUT_BYTES),
            hidden_env=settings.get("hidden_env", ()),
            hidden_env_source=settings.get("hidden_env_source"),
            hide_secret_names=settings.get("hide_secret_names", True),
            sandbox=sandbox,
            confinement=settings.get("confinement"),
        ),
    )


@plugin("world", "sandbox")
def sandboxed_shell_plugin(ctx: Context, config: Any = None) -> None:
    """跟 :func:`shell_local_plugin` 一樣，但**等沙箱就緒才掛**。

    為什麼要兩個插件而不是在一個裡面判斷：``ctx.use()`` 的順序**不該影響結果**
    （`compose.py` 開頭那條）。用 ``ctx.has("sandbox")`` 判斷的話，結果就取決於誰先
    掛——沙箱晚一輪掛好，shell 就安靜地變成沒有沙箱的版本。

    宣告成依賴，`ctx.start()` 會等到它就緒；而選哪一個是**組合期**的決定。

    :param ctx: 這個插件的 context。
    :param config: 同 :func:`shell_local_plugin`。
    """
    shell_local_plugin(ctx, config)


__all__ = [
    "MAX_OUTPUT_BYTES",
    "SECRET_NAME_PATTERN",
    "LocalShell",
    "sandboxed_shell_plugin",
    "shell_local_plugin",
]
