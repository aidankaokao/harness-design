"""時間 context：模型不知道今天幾號。

這個 bug 的症狀特別會騙人——模型用訓練時期的年份查資料，然後回報「這段期間沒有資料」，
**看起來像資料有問題**。
"""

from datetime import datetime, timedelta, timezone

from harness_core.plugins.time_context import (
    TimeContextConfig,
    render_time,
    time_context_plugin,
)
from harness_core.core.context import Context
from harness_core.core.prompt import SystemPrompt

TZ = timezone(timedelta(hours=8))


def test_講得出年月日與星期():
    text = render_time(datetime(2026, 8, 15, 22, 41, 33, tzinfo=TZ), 0)

    assert "2026-08-15" in text
    assert "週六" in text
    assert "22:41" in text
    assert "+08:00" in text


def test_對齊到區間才不會每個_step_都多一則():
    """時間一直在變。不對齊的話，一場對話會被時間戳灌爆。"""
    base = datetime(2026, 8, 15, 22, 41, 33, tzinfo=TZ)

    a = render_time(base, 600)
    b = render_time(base + timedelta(seconds=90), 600)

    assert a == b


def test_跨過區間就會更新():
    base = datetime(2026, 8, 15, 22, 41, 33, tzinfo=TZ)

    a = render_time(base, 600)
    b = render_time(base + timedelta(minutes=15), 600)

    assert a != b


async def test_進的是_context_不是_system_prompt():
    """放進 system prompt 的話，每個 step 都會產生新的 request/header——
    log 被灌爆，而且「設定變了」這個訊號從此失去意義。"""
    ctx = Context()
    ctx.use(SystemPrompt)
    ctx.use(
        time_context_plugin,
        TimeContextConfig(clock=lambda: datetime(2026, 8, 15, 8, 0, tzinfo=TZ)),
    )
    await ctx.start()

    assembly = await ctx.system_prompt.assemble()

    assert "2026-08-15" not in (assembly.system or "")
    assert any("2026-08-15" in c for c in assembly.contexts)
    await ctx.dispose()
