"""拿舊 log 的輸入，換一組條件再跑一次。

流程很短，因為困難的部分早就被不變式解掉了：

.. code-block:: text

    舊 log ──▶ Transcript（只留使用者輸入）──▶ 新 agent（工具用替身）──▶ 新 log
                     │                                                    │
                     └──────────────── 比對 ◀──────────────────────────────┘

**新的一場就是一個正常的 session**——同樣的事件、同樣的持久化、同樣能在網頁上打開來
看。所以「重跑的結果」不需要自己一種格式，也就不需要自己一套工具。

⚠️ 這裡不負責組 context。呼叫端先把 harness 組好（要換什麼模型、要不要存、權限模式
是什麼，全部是**組合期**的決定），這個函式只管餵輸入。
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass

from ..core.agent import AgentOptions, CreateAgentOptions
from ..core.context import Context
from ..core.ids import SessionId
from ..core.message import text_message
from ..core.session.types import TITLE
from .recorded_tools import RecordedTools, ReplayReport, recorded_tools_setup  # noqa: F401
from .transcript import Transcript, from_events


@dataclass(frozen=True, slots=True)
class RerunOptions:
    """重跑一場要換掉什麼。全部留空就是「同樣的輸入、現在的 harness」。"""

    session_id: str | None = None
    """新 session 的 id；留空就從來源 id 衍生一個帶時戳的。"""
    provider: str | None = None
    """換路由。留空用組合期決定的那個。"""
    model: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    live: bool = False
    """**工具真的執行**，不用替身。

    替身模式把世界凍在錄音那一刻，所以差異全部歸給模型——前提是**模型會走同一條路**。
    實測發現這個前提對「參數是自由文字」的工具不成立：模型每次寫的 SQL 都差一點點，
    配對就落空，然後它拿到「沒錄到」的失敗、開始亂試，整場統計變成在量錄音的覆蓋率。

    真跑模式沒有這個問題，代價是**工具有副作用**：查資料庫是唯讀的沒差，寫檔跑指令
    就會真的動到工作區。所以 CLI 的 ``--live`` 會把權限降到 ``read-only``。
    """


@dataclass(frozen=True, slots=True)
class RerunResult:
    """一次重跑的產物。"""

    source: Transcript
    """原始那一場。"""
    produced: Transcript
    """重跑這一場——用**同一個** :class:`~harness_core.eval.transcript.Transcript`
    型別，所以比對邏輯兩邊對稱，不必為「新的那一份」另外寫一個讀取器。"""
    replay: ReplayReport
    session_id: SessionId

    @property
    def diverged(self) -> bool:
        """工具層面有沒有偏離原始紀錄。"""
        return self.replay.diverged


async def rerun(
    ctx: Context,
    source: Transcript,
    *,
    cwd: str | None = None,
    options: RerunOptions | None = None,
) -> RerunResult:
    """把一份紀錄的使用者輸入重跑一遍。

    :param ctx: 已經組好並啟動的 harness context。
    :param source: 要重跑的紀錄。
    :param cwd: 新 agent 的工作區；留空沿用原始 header 的。
    :param options: 要換掉什麼。
    :returns: 兩份紀錄與工具替身的報告。
    :raises ValueError: 這份紀錄沒有任何使用者輸入——沒有輸入就沒有東西可跑，
        這是設定錯了（挑錯 session、篩選寫錯），不該安靜地跑出一場空對話。
    """
    opts = options or RerunOptions()
    if not source.turns:
        raise ValueError(f"session '{source.id}' 裡沒有可以重跑的使用者輸入")

    recorded = RecordedTools(source.calls)
    session_id = SessionId(opts.session_id or _derive_id(source.id))

    agent = await ctx.agents.create(
        CreateAgentOptions(
            id=session_id,
            options=_options_for(ctx, opts),
            cwd=cwd or source.header.cwd,
            # 真跑模式**什麼都不掛**——工具就是平常那些工具。替身是一個 scope 級的
            # 註冊，不掛它就沒有它，不需要任何「要不要用替身」的旗標穿到管線裡。
            setup=None if opts.live else recorded_tools_setup(recorded),
        )
    )

    # 自己命名，不勞煩模型。重跑會產生很多場，全部叫「（未命名）」在網頁上根本挑不
    # 出來；而叫模型取名要多打一次 API，只為了一個我們早就知道答案的名字。
    agent.session.append(
        TITLE, {"title": f"重跑 {source.title or source.id}", "source": "rerun"}
    )

    # 一則輸入一個 turn，做完一個才送下一個。原本就是這樣發生的——把三則一起塞進
    # inbox 會讓它們擠進同一個 turn，那是一場沒發生過的對話。
    for index, turn in enumerate(source.turns, start=1):
        agent.followup(text_message(turn.prompt, id=f"rerun-{index}"))
        await agent.when_idle()

    return RerunResult(
        source=source,
        produced=from_events(agent.session.header, list(agent.session.events)),
        # 真跑模式沒有替身，報告是空的（不是「零命中」——根本沒有這個維度）。
        replay=ReplayReport() if opts.live else recorded.finish(),
        session_id=session_id,
    )


def _options_for(ctx: Context, opts: RerunOptions) -> AgentOptions:
    """要用哪個路由與模型：明確指定的優先，其餘沿用設定裡「使用中」的那個。"""
    active = ctx.settings.active() if ctx.has("settings") else None
    return AgentOptions(
        provider=opts.provider or (active.name if active else ""),
        model=opts.model or (active.model if active else ""),
        max_tokens=opts.max_tokens,
        temperature=opts.temperature,
    )


_ORDINAL = itertools.count(1)
"""同一個行程裡的第幾次重跑。**`--repeat N` 會在同一秒內跑好幾次**，光靠時戳會撞名。"""


def _derive_id(source: SessionId) -> str:
    """從來源 id 衍生一個新的。

    帶時戳是因為**同一場會被重跑很多次**（改一次 prompt 重跑一次），固定後綴會在第二次
    就撞到已存在的 session；再加一個序號是因為 ``--repeat`` 一秒內就跑得完好幾次。
    """
    return f"{source}~rerun-{int(time.time())}-{next(_ORDINAL)}"


__all__ = ["RerunOptions", "RerunResult", "rerun"]
