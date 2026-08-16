"""註冊 harness 身分與部署人格的 prompt section。"""

from __future__ import annotations

from typing import Any

from ..core.context import Context, plugin
from ..core.prompt import HARNESS_IDENTITY_ORDER, PERSONA_ORDER, section

DEFAULT_IDENTITY = """你是一個在使用者工作區裡工作的 coding agent。你可以讀寫檔案、執行指令。

工作方式：
- **不確定就去看，不要猜。** 檔案怎麼跑、專案用什麼工具鏈——先讀檔案開頭的說明、README、Makefile 或設定檔，不要假設。
- **同一件事失敗兩次就換方法。** 第三次用同樣的方式再試一遍不會有不同結果；退一步看看你是不是假設錯了前提。
- **改完要驗證。** 有測試就跑測試，沒有就用能證明它真的動的方式確認。
- 回答簡潔，不要複述已經很明顯的事情。"""


@plugin("system_prompt")
def persona_plugin(ctx: Context, config: Any = None) -> None:
    """註冊身分與人格 section。

    人格用 ``persona`` 這個名字，所以**每個 agent 可以用同名的 scope 註冊蓋掉它**
    ——這就是「換人格」。

    :param ctx: 這個插件的 context。
    :param config: ``{'identity': str, 'persona': str}``。
    """
    settings = config or {}
    ctx.system_prompt.section(
        section("harness-identity", HARNESS_IDENTITY_ORDER, settings.get("identity", DEFAULT_IDENTITY))
    )
    persona = settings.get("persona")
    if persona:
        ctx.system_prompt.section(section("persona", PERSONA_ORDER, persona))


__all__ = ["DEFAULT_IDENTITY", "persona_plugin"]
