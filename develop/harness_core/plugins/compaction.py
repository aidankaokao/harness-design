"""什麼時候壓縮，以及怎麼安全地做。

接縫（``ctx.compaction``）負責**怎麼摘要**；這裡負責**什麼時候摘、摘哪一段、怎麼寫進
log**。分開的理由跟排程一樣：換一個摘要器不該連帶重寫觸發政策。

## ⚠️ 只在 turn 邊界做

壓縮會改寫 surface。turn 跑到一半改寫歷史，等於在模型正在讀的東西底下抽桌巾——已經
送出去的請求跟接下來的請求會看到兩份不同的歷史。

所以它掛在 ``agent/pre-step`` 而且**只在一個 turn 的第一個 step 動作**。那一刻沒有
任何請求在飛，是整個迴圈裡唯一安全的點。

## 用真實的 token 數，不要自己估

`assistant/message` 事件裡有 provider 回報的 `usage.input`——那是**它實際算出來的**
context 大小。自己用字元數估，中英文混排就會差兩三倍，而估錯的方向決定了你是「太早
壓縮（浪費錢又損失資訊）」還是「太晚壓縮（請求直接被拒絕）」。

沒有 usage 可用時（provider 沒回報）就不壓縮，並且**說出來**——安靜地不作用是最糟的
失敗模式。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..core.context import Context, plugin
from ..core.message import MessageSource, text_message
from ..core.session.surface import derive_event_message
from ..core.session.types import ReplaceOp
from ..seams.compaction.types import (
    COMPACTION_SOURCE,
    CompactionError,
    plan_compaction,
)

logger = logging.getLogger(__name__)

DEFAULT_RATIO = 0.7
"""用掉宣告的 context window 幾成就開始壓縮。

留三成不是保守：壓縮本身要把整段歷史送去摘要，那一次請求也要塞得進去。
"""

DEFAULT_KEEP_TURNS = 2


@dataclass(frozen=True, slots=True)
class CompactionConfig:
    """什麼時候壓縮。"""

    enabled: bool = True
    ratio: float = DEFAULT_RATIO
    keep_turns: int = DEFAULT_KEEP_TURNS
    """至少保留最後幾個 turn 不動。"""
    max_input_tokens: int | None = None
    """直接指定門檻，蓋過 ``ratio × context_window``。

    路由沒宣告 context window 時的唯一出路。
    """


class _Compactor:
    """一個 agent 一份狀態都不需要——判斷全部從 log 推導。"""

    def __init__(self, ctx: Context, settings: CompactionConfig) -> None:
        self._ctx = ctx
        self._settings = settings
        self._warned = False

    async def maybe_compact(self, agent: Any) -> None:
        """該壓就壓。失敗不會讓 turn 掛掉。"""
        session = getattr(agent, "session", None)
        if session is None:
            return
        budget = self._budget(agent)
        if budget is None:
            return
        used = last_input_tokens(session)
        if used is None or used < budget:
            return

        plan = plan_compaction(
            session.events, session.surface.nodes, keep_turns=self._settings.keep_turns
        )
        if plan is None:
            # 一個 turn 就爆掉 context 的情況，turn 級的壓縮救不了——那需要修剪工具
            # 結果（dsh 的 tool-result-pruner）。講出來，不要安靜地什麼都沒發生。
            logger.warning(
                "session %s 用了 %d tokens（門檻 %d），但沒有可以壓縮的完整 turn",
                session.id, used, budget,
            )
            return

        messages = _messages_of(session, plan.shadowed)
        try:
            summary = await self._ctx.compaction.summarize(messages, agent=agent)
        except CompactionError as exc:
            # 壓縮失敗就**維持原狀**繼續跑。log 是 append-only，什麼都沒有損失；
            # 下一個 turn 邊界會再試一次。
            logger.warning("session %s 壓縮失敗，維持原狀：%s", session.id, exc)
            return
        except Exception:  # noqa: BLE001 —— provider 壞掉不該讓對話跟著死
            logger.exception("session %s 壓縮時丟出非預期的錯誤", session.id)
            return

        message = text_message(
            summary,
            id=f"compaction-{session.seq}",
            source=MessageSource(
                COMPACTION_SOURCE,
                # 中繼資料掛在 source.data 上，不另開事件型別：它描述的是**這則訊息
                # 怎麼來的**，而那正是 source 的用途。
                {
                    "turns": plan.turns,
                    "shadowed": len(plan.shadowed),
                    "input_tokens": used,
                },
            ),
        )
        session.append(
            "user/message",
            message.to_json(),
            surface_op=ReplaceOp(start=plan.start, end=plan.end),
            source_event_seqs=plan.shadowed,
        )
        logger.info(
            "session %s 壓縮了 %d 個 turn（%d 個節點），原本 %d tokens",
            session.id, plan.turns, len(plan.shadowed), used,
        )

    def _budget(self, agent: Any) -> int | None:
        """超過多少 token 就壓縮。"""
        if self._settings.max_input_tokens:
            return self._settings.max_input_tokens
        window = self._context_window(agent)
        if window:
            return int(window * self._settings.ratio)
        if not self._warned:
            # 只講一次。每個 step 都喊會把 log 淹掉，但完全不講的話，使用者會遇到
            # 「對話越來越慢然後突然爆掉」而完全不知道為什麼。
            self._warned = True
            logger.warning(
                "路由沒有宣告 context window，也沒有設 max_input_tokens——壓縮不會啟動。"
                "請在 LLM 設定的進階能力裡填入脈絡長度。"
            )
        return None

    def _context_window(self, agent: Any) -> int | None:
        return context_window(self._ctx, agent)


def context_window(ctx: Any, agent: Any) -> int | None:
    """這個 agent 用的路由宣告了多長的脈絡。

    **由路由宣告，不是由模型名稱猜**——同一個名字在不同服務上長度不一樣，猜錯的方向
    決定了你是太早壓縮還是請求直接被拒絕。

    :param ctx: 根 context。
    :param agent: 要問的 agent。
    :returns: token 數；沒宣告或路由不在了就是 ``None``。
    """
    provider = getattr(getattr(agent, "options", None), "provider", "")
    if not provider or not ctx.has("llm"):
        return None
    try:
        return ctx.llm.capabilities(provider).context_window
    except Exception:  # noqa: BLE001 —— 路由被刪掉了之類
        return None


def last_input_tokens(session: Any) -> int | None:
    """provider 上一次回報的 input token 數。"""
    for event in reversed(session.events):
        if event.type != "assistant/message" or not isinstance(event.data, dict):
            continue
        usage = event.data.get("usage")
        if isinstance(usage, dict):
            total = int(usage.get("input", 0)) + int(usage.get("cached_input", 0))
            return total or None
        # 找到最後一則 assistant 訊息但它沒帶 usage：再往前找也沒有意義，
        # 因為這個 provider 就是不回報。
        return None
    return None


def _messages_of(session: Any, seqs: tuple[int, ...]) -> list:
    """把要被摘掉的節點投影成訊息。

    **用 ``derive_event_message``，不自己寫一套投影。** 兩套規則遲早會分岔，然後摘要
    看到的東西跟模型當初看到的不一樣——而那種錯只會表現成「摘要怪怪的」。
    """
    wanted = set(seqs)
    out = []
    for event in session.events:
        if event.seq not in wanted:
            continue
        message = derive_event_message(event)
        if message is not None:
            out.append(message)
    return out


@plugin("agents", "compaction")
def compaction_plugin(ctx: Context, config: Any = None) -> None:
    """在 turn 邊界檢查要不要壓縮。

    :param ctx: 這個插件的 context。
    :param config: :class:`CompactionConfig`。
    """
    settings = config if isinstance(config, CompactionConfig) else _coerce(config)
    if not settings.enabled:
        return
    compactor = _Compactor(ctx, settings)

    async def gate(payload: Any, next_: Any) -> Any:
        # step 1 = 這個 turn 的第一次進入。**只有這一刻沒有請求在飛。**
        if payload.get("step") == 1:
            await compactor.maybe_compact(payload.get("agent"))
        return await next_()

    ctx.on("agent/pre-step", gate)


def _coerce(config: Any) -> CompactionConfig:
    settings = config or {}
    return CompactionConfig(
        enabled=settings.get("enabled", True),
        ratio=float(settings.get("ratio", DEFAULT_RATIO)),
        keep_turns=int(settings.get("keep_turns", DEFAULT_KEEP_TURNS)),
        max_input_tokens=settings.get("max_input_tokens"),
    )


__all__ = [
    "COMPACTION_SOURCE",
    "context_window",
    "last_input_tokens",
    "DEFAULT_KEEP_TURNS",
    "DEFAULT_RATIO",
    "CompactionConfig",
    "compaction_plugin",
]
