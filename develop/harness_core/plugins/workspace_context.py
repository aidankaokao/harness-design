"""告訴模型它在哪裡工作。

**沒有這一段，模型不知道工作區的根在哪。** 使用者說「檢查 workspace/cart.py」，而
`workspace/` 本身就是根——正確的路徑是 `cart.py`。模型照字面去讀，拿到「檔案不存在」，
然後**它的結論會是「這個檔案不見了」，不是「我的路徑寫錯了」**。

實跑時它就這樣連續猜錯四次，中間還發了兩封通知說檔案遺失。

錯誤訊息裡有相對路徑（`檔案不存在：workspace/cart.py`），但那句話對模型沒有幫助——
它看不出那個路徑是相對於誰。**位置資訊必須先講，不能等它撞牆再從錯誤訊息裡推。**

⚠️ 用 prompt **section** 而不是動態 context：工作區在一個 agent 的一生中不會變，
所以它屬於「這個 agent 是什麼」，不是「現在發生什麼事」。放進 context 的話每次
物化都要判斷有沒有變，那是在解一個不存在的問題。
"""

from __future__ import annotations

from typing import Any

from ..core.context import Context, plugin
from ..core.prompt import section

WORKSPACE_ORDER = -50
"""排在身分（-100）之後、人格（0）之前。**位置資訊要早講**——它是讀所有後續指示的前提。"""


def workspace_text(root: str) -> str:
    """工作區那一段。

    :param root: 工作區的絕對路徑。
    :returns: 給模型看的說明。
    """
    return (
        f"你的工作區是 `{root}`。\n"
        "**所有檔案路徑都相對於工作區根目錄**——`cart.py` 指的就是工作區裡的 cart.py，"
        "不要在前面補上工作區自己的名字。`bash` 的工作目錄也固定在這裡。\n"
        "工作區以外的東西你看不到也碰不到；路徑逃出去會被拒絕。"
    )


@plugin("system_prompt", "world")
def workspace_context_plugin(ctx: Context, config: Any = None) -> None:
    """把工作區位置寫進 system prompt。

    :param ctx: 這個插件的 context。
    :param config: 目前沒有可調參數（根目錄來自 ``ctx.world``）。
    """
    root = str(ctx.world.workspace_root)
    ctx.system_prompt.section(section("workspace", WORKSPACE_ORDER, workspace_text(root)))


__all__ = ["WORKSPACE_ORDER", "workspace_context_plugin", "workspace_text"]
