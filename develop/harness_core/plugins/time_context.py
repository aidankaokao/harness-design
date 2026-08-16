"""告訴模型現在幾點。

**模型不知道今天幾號。** 這不是小事：問它「L3 這條線 8 月表現如何」，它會產生
``WHERE date LIKE '2023-08%'``——用訓練時期的年份，然後回報「這段期間沒有資料」。
那個錯誤**看起來像資料有問題**，不像模型不知道日期，所以查起來特別花時間。

互動使用時，這個資訊常常是使用者順口帶進來的（「昨天的資料」＋人類知道今天是哪天）。
無人值守沒有人可以順口，所以排程那條路自己補了一句；那是個補丁，這裡是正式的解法。

## ⚠️ 為什麼是 context 不是 system prompt section

時間一直在變。放進 system prompt 的話，每一個 step 都會產生一份新的 ``request/header``
——log 被灌爆，而且「設定變了」這個訊號從此失去意義。

動態 context 物化成訊息，而且**只在文字真的變了才記一筆**。再加上把時間對齊到區間，
一場對話最多每 ``refresh_seconds`` 多一則。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from ..core.context import Context, plugin
from ..core.prompt import PromptContext

TIME_ORDER = 100
DEFAULT_REFRESH_SECONDS = 600
"""時間對齊到幾秒的區間。

10 分鐘是折衷：夠精確到能回答「今天」「這個小時」，又不會每個 step 都在 log 裡多一則。
要秒級精度的任務應該自己去讀時鐘（`bash: date`），不是靠 prompt 裡的一句話。
"""

WEEKDAYS = "一二三四五六日"


@dataclass(frozen=True, slots=True)
class TimeContextConfig:
    """時間 context 的設定。"""

    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    clock: Callable[[], datetime] | None = None
    """現在幾點。留一個注入點，測試才不必等時鐘走。"""


def render_time(now: datetime, refresh_seconds: int) -> str:
    """把時間畫成一句話，並對齊到區間。

    :param now: 現在。
    :param refresh_seconds: 對齊的區間長度。
    :returns: 給模型看的一句話。
    """
    if refresh_seconds > 0:
        stamp = int(now.timestamp()) // refresh_seconds * refresh_seconds
        now = datetime.fromtimestamp(stamp, tz=now.tzinfo)
    weekday = WEEKDAYS[now.weekday()]
    zone = now.strftime("%z")
    suffix = f" {zone[:3]}:{zone[3:]}" if zone else ""
    return f"現在是 {now:%Y-%m-%d}（週{weekday}）{now:%H:%M}{suffix}。"


@plugin("system_prompt")
def time_context_plugin(ctx: Context, config: Any = None) -> None:
    """註冊「現在幾點」這段動態 context。

    :param ctx: 這個插件的 context。
    :param config: :class:`TimeContextConfig`。
    """
    settings = config if isinstance(config, TimeContextConfig) else _coerce(config)
    clock = settings.clock or (lambda: datetime.now().astimezone())

    ctx.system_prompt.context(
        PromptContext(
            "time",
            TIME_ORDER,
            lambda _actx: render_time(clock(), settings.refresh_seconds),
        )
    )


def _coerce(config: Any) -> TimeContextConfig:
    settings = config or {}
    return TimeContextConfig(
        refresh_seconds=int(settings.get("refresh_seconds", DEFAULT_REFRESH_SECONDS)),
        clock=settings.get("clock"),
    )


__all__ = [
    "DEFAULT_REFRESH_SECONDS",
    "TIME_ORDER",
    "TimeContextConfig",
    "render_time",
    "time_context_plugin",
]
