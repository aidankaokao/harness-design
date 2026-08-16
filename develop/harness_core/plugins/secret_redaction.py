"""第二層防護：把憑證的**值**從工具結果裡遮蔽掉。

第一層是不讓憑證出現在子行程環境裡（見
:data:`~harness_core.seams.shell.local.SECRET_NAME_PATTERN`）。但那擋不住另一條路：
**agent 讀了專案裡的 ``.env`` 檔**——那是完全合法的檔案讀取，key 就進了 context，
而 context 會進 session log、進之後每一次請求。

⚠️ **遮蔽是保險，不是主要防線。** 被 base64 編碼、被切成兩半、被逐字元印出來的值都
比對不到。真正的防線是「一開始就不要讓它出現在 agent 拿得到的地方」。

掛在 ``tools/post-execute``——所有工具都會經過，不只 shell。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..core.context import Context, plugin
from ..core.message import TextBlock
from ..core.tools.types import Accept, ToolFailure, ToolSuccess

PLACEHOLDER = "[已遮蔽的憑證]"

MIN_SECRET_LENGTH = 12
"""比這短的值不遮蔽。

短字串會誤傷——一個值是 ``"1"`` 的環境變數會讓輸出裡每個 1 都變成佔位符，那比洩漏
還糟（模型看到的內容全毀）。
"""


@dataclass(frozen=True, slots=True)
class RedactionConfig:
    """要遮蔽哪些憑證。"""

    env_names: frozenset[str] = field(default_factory=frozenset)
    """要遮蔽其**值**的環境變數名。通常就是設定裡的憑證參照。"""
    extra_values: frozenset[str] = frozenset()
    """額外要遮蔽的字面值。"""
    value_source: Any = None
    """**每次呼叫才問一次**的值來源（``Callable[[], Iterable[str]]``）。

    路由是使用者在執行期註冊的，掛載當下不知道有哪些憑證；而且 vault 模式的值根本不在
    環境變數裡。靠這個 callable 去問 ``ctx.settings`` + ``ctx.secrets``。

    ⚠️ 它問的是**已設定的那些參照**，不是「保管庫裡所有東西」——:class:`SecretVault`
    刻意沒有列舉介面，免得任何拿到 ctx 的插件都變成外洩管道。"""


@plugin("tools")
def secret_redaction_plugin(ctx: Context, config: Any = None) -> None:
    """把已知的憑證值從工具結果裡換成佔位符。

    :param ctx: 這個插件的 context。
    :param config: :class:`RedactionConfig`，或 ``{'env_names': [...], 'extra_values': [...]}``。
    """
    settings = _coerce(config)

    async def redact(execution: Any, result: Any, next_: Any) -> Any:
        decision = await next_()
        secrets = _current_secrets(settings)
        if not secrets:
            return decision

        # 每次都重讀環境：憑證輪替後，下一次結果就用新的值比對。
        content = _content_of(decision, result)
        cleaned = tuple(_scrub_block(block, secrets) for block in content)
        if cleaned == content:
            return decision
        if isinstance(decision, Accept):
            return Accept(
                content=cleaned,
                value=decision.value,
                has_value=decision.has_value,
                additional_contexts=decision.additional_contexts,
            )
        return Accept(content=cleaned)

    ctx.on("tools/post-execute", redact)


def _content_of(decision: Any, result: Any) -> tuple:
    if isinstance(decision, Accept) and decision.content is not None:
        return tuple(decision.content)
    if isinstance(result, (ToolSuccess, ToolFailure)):
        return tuple(result.content)
    return ()


def _scrub_block(block: Any, secrets: Iterable[str]) -> Any:
    if not isinstance(block, TextBlock):
        return block
    text = block.text
    for secret in secrets:
        text = text.replace(secret, PLACEHOLDER)
    return block if text == block.text else TextBlock(text=text)


def _current_secrets(settings: RedactionConfig) -> tuple[str, ...]:
    values = {
        value
        for name in settings.env_names
        if (value := os.environ.get(name)) and len(value) >= MIN_SECRET_LENGTH
    }
    values.update(v for v in settings.extra_values if len(v) >= MIN_SECRET_LENGTH)
    if settings.value_source is not None:
        values.update(
            v for v in settings.value_source() if v and len(v) >= MIN_SECRET_LENGTH
        )
    # 長的先換，避免短的先換掉之後長的就比對不到了。
    return tuple(sorted(values, key=len, reverse=True))


def _coerce(config: Any) -> RedactionConfig:
    if isinstance(config, RedactionConfig):
        return config
    settings = config or {}
    return RedactionConfig(
        env_names=frozenset(settings.get("env_names", ())),
        extra_values=frozenset(settings.get("extra_values", ())),
        value_source=settings.get("value_source"),
    )


__all__ = [
    "MIN_SECRET_LENGTH",
    "PLACEHOLDER",
    "RedactionConfig",
    "secret_redaction_plugin",
]
