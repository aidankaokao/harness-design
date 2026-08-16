"""[Service Definition] 子 agent 接縫（``ctx.subagents``）。

## 它解決的問題不是「平行」，是**context 汙染**

一個「把這三十個檔案讀過一遍，告訴我哪裡用到 X」的任務，會在主對話裡塞進三十份檔案
內容。那些內容之後每一次請求都要重送，而它們的價值在得到答案的那一刻就結束了。

子 agent 拿一個**乾淨的 context** 去做那件事，只把結論帶回來。主對話裡留下的是一次
工具呼叫與一段答案，不是三十份檔案。

> 所以判準是：**過程很吵、結論很短** 的任務適合委派。反過來（過程短、結論要細節）
> 就不適合——那只是多繞一圈。

## ⚠️ 子 agent 看不到父的歷史

血緣是**資料**，不是可見性（`SessionHeader.delegation_depth` 的註解就這麼寫）。子
agent 從空白開始，要什麼脈絡得由呼叫端寫進任務描述裡。

這是刻意的：把父的歷史複製過去，就等於把「省 context」這件事整個抵銷掉。代價是任務
描述必須自足——而那正好逼呼叫端把任務想清楚。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class SubagentError(RuntimeError):
    """委派失敗，或設定不合法。"""


MAX_DELEGATION_DEPTH = 1
"""委派層數上限。

**預設只允許一層。** 子 agent 再開子 agent 很快就變成一棵沒有人看得懂的樹，而且每一層
都在花錢。要放寬是明確的決定，不是預設值。
"""

MAX_RESULT_CHARS = 20000
"""帶回來的結論上限。

子 agent 的價值在「把很多東西換成一段結論」。回傳兩萬字以上的話，它只是把 context
汙染從子搬到父，一點都沒有省到。
"""


@dataclass(frozen=True, slots=True)
class SubagentSpec:
    """一種子 agent。"""

    name: str
    description: str
    """什麼時候該派它。**會寫進工具描述給模型看**，所以要寫得像「讀一批檔案找出某個
    東西」，不是「通用助理」。"""
    instructions: str = ""
    """加在子 agent system prompt 上的指引。"""
    allow: tuple[str, ...] = ()
    """子 agent 能用的工具。空的話沿用父的工具集（**扣掉 subagent 自己**）。"""
    model: str | None = None
    provider: str | None = None
    max_turns: int = 1
    """最多跑幾個 turn。

    v1 固定一個 turn：任務進去、結論出來。多輪需要「誰來回答子 agent 的追問」這個
    答案，而現在沒有人在那一端。
    """


@dataclass(frozen=True, slots=True)
class SubagentResult:
    """一次委派的結果。"""

    text: str
    session_id: str
    ok: bool
    reason: str = "completed"
    tool_calls: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class SubagentRunner(ABC):
    """真的把子 agent 跑起來。"""

    @abstractmethod
    async def run(self, spec: SubagentSpec, task: str, *, parent: Any) -> SubagentResult:
        """跑一次委派。

        :param spec: 要派哪一種。
        :param task: 任務描述，**必須自足**——子 agent 看不到父的歷史。
        :param parent: 委派的 agent。
        :returns: 結論。
        :raises SubagentError: 深度超過上限，或建不起來。
        """


__all__ = [
    "MAX_DELEGATION_DEPTH",
    "MAX_RESULT_CHARS",
    "SubagentError",
    "SubagentResult",
    "SubagentRunner",
    "SubagentSpec",
]
