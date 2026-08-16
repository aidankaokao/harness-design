"""執行世界：``ctx.fs`` 與 ``ctx.shell`` 共享的那個「在哪裡做事」。

接縫不是各自獨立的。fs 指向 Docker、shell 指向本機的話：

* agent ``bash("echo hi > /tmp/a")`` 成功，``read("/tmp/a")`` 找不到 → 模型瘋掉、燒 token
* fs 限制在工作區、shell 沒限制 → 模型繞過 fs 用 bash 寫任何地方 → **沙箱形同虛設**

所以共識抽成**第三個服務**，兩邊都從它讀。狠處不是「方便一起改」，而是**讓「不一致」
變成不可表達的狀態**——它們根本沒有各自的 root 可以設定。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..core.context import Context, plugin

WorldKind = Literal["local", "docker", "remote"]
"""事情實際在哪裡發生。v0 只有 ``local``，但切法先留對。"""


class WorldError(ValueError):
    """路徑逃出了工作區。"""


@dataclass(frozen=True, slots=True)
class ExecutionWorld:
    """fs 與 shell 共享的世界。"""

    workspace_root: Path
    kind: WorldKind = "local"

    def resolve(self, path: str | Path) -> Path:
        """把模型給的路徑解析成工作區內的絕對路徑。

        相對路徑以工作區為基準。**symlink 也會被解析後才檢查**，否則一條指向 ``/etc``
        的連結就能繞過整個限制。

        :param path: 模型或呼叫端給的路徑。
        :returns: 已解析、確認在工作區內的絕對路徑。
        :raises WorldError: 解析後落在工作區之外。
        """
        root = Path(os.path.realpath(self.workspace_root))
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = Path(os.path.realpath(candidate))
        if resolved != root and root not in resolved.parents:
            raise WorldError(f"路徑逃出工作區：{path}")
        return resolved

    def assert_outside(self, path: str | Path, what: str) -> Path:
        """確認某個檔案**不在**工作區裡，否則拒絕。

        :meth:`resolve` 的相反面。給的是主機自己的狀態檔——session 資料庫、金鑰保管庫
        ——那些東西一旦落進工作區，agent 就能用普通的檔案讀取把它們整個帶走。憑證遮蔽
        只擋 ``tool/result`` 裡的值，擋不住「把整個檔案讀出去」。

        一樣先 realpath 再比對，symlink 才繞不過去。

        :param path: 要檢查的路徑（不必存在）。
        :param what: 出現在錯誤訊息裡的東西名稱。
        :returns: 解析後的絕對路徑。
        :raises WorldError: 它在工作區裡面。
        """
        root = Path(os.path.realpath(self.workspace_root))
        resolved = Path(os.path.realpath(path))
        if resolved == root or root in resolved.parents:
            raise WorldError(
                f"{what}不能放在工作區裡（{resolved}）——agent 讀得到工作區的任何檔案。"
                f"請改用 --state-dir 指到工作區外面。"
            )
        return resolved

    def relative(self, path: Path) -> str:
        """把絕對路徑轉回相對於工作區的顯示用字串。

        :param path: 工作區內的絕對路徑。
        :returns: 相對路徑字串。
        """
        try:
            return str(path.relative_to(os.path.realpath(self.workspace_root)))
        except ValueError:
            return str(path)


@plugin()
def world_plugin(ctx: Context, config: Any = None) -> None:
    """把 :class:`ExecutionWorld` 發布到 ``ctx.world``。

    :param ctx: 這個插件的 context。
    :param config: :class:`ExecutionWorld` 實例，或 ``{'workspace_root': ..., 'kind': ...}``。
    """
    if isinstance(config, ExecutionWorld):
        world = config
    else:
        settings = config or {}
        world = ExecutionWorld(
            workspace_root=Path(settings["workspace_root"]).resolve(),
            kind=settings.get("kind", "local"),
        )
    ctx.provide("world", world)


__all__ = ["ExecutionWorld", "WorldError", "WorldKind", "world_plugin"]
