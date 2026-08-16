"""重跑時的工具替身：用上一次錄下來的結果回答，不真的執行。

**為什麼預設是替身而不是真跑。** 工具有副作用。`shell` 對著已經被改過的工作區跑，
第二次結果本來就不同——那個差異來自世界變了，不是模型變了，混在一起就沒辦法回答
「換模型之後有沒有退步」。用替身等於把世界凍在當初那一刻，剩下的差異全部歸給模型。

代價說清楚：**這樣評的是模型的決策品質，不是端到端正確性。** 要驗端到端（換了
skills 包、換了工具實作）得複製一份乾淨工作區真跑，那是另一種模式，共用同一份
:class:`~harness_core.eval.transcript.Transcript`。

掛在 ``tools/execute``：**不呼叫 ``next()`` 就是刻意短路**（不變式 #3），工具本體
根本不會被叫到。守衛與 ``tools/pre-execute`` 政策仍然照跑——不變式 #4 說安全性不能
靠註冊順序，重跑也不例外。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from ..core.context import Context
from ..core.message import TextBlock
from ..core.tools.types import ToolFailure, ToolSuccess
from .transcript import RecordedCall, canonical

NO_RECORDING = "NO_RECORDING"
"""這次呼叫在原始 log 裡找不到對應的結果。"""

RECORDED_ERROR = "RECORDED_ERROR"
"""原始 log 裡這次呼叫就是失敗的，重跑照樣讓它失敗。"""

MISS_MESSAGE = (
    "這是一次重跑，工具沒有真的執行。原始紀錄裡沒有這個呼叫，所以沒有結果可以給你。"
    "不要重試同一個呼叫——請用你已經知道的資訊繼續。"
)
"""給模型看的未命中訊息。

寫成「不要重試」是因為一般的工具錯誤模型會重試，而重試在這裡永遠不會成功，會把
剩下的 turn 燒在同一個死路上。
"""


@dataclass
class ReplayReport:
    """這次重跑用掉了哪些錄音、哪些沒對上。"""

    hits: int = 0
    repeats: int = 0
    """同一個呼叫出現的次數比錄音多，重複用了最後一筆的結果。"""
    misses: list[tuple[str, str]] = field(default_factory=list)
    """``(工具名, 正規化參數)``——原始紀錄裡完全沒有的呼叫。"""
    unused: list[tuple[str, str]] = field(default_factory=list)
    """錄音裡有、但這次沒被叫到的呼叫。**這一面同樣重要**：只看未命中會漏掉
    「新版本偷偷少做了一件事」。"""

    @property
    def diverged(self) -> bool:
        """有沒有偏離原始紀錄。"""
        return bool(self.misses or self.unused)


class RecordedTools:
    """一組錄下來的工具結果，可以當替身回答。

    配對用 ``(工具名, 正規化參數)``，**不用 call_id**——重跑會產生全新的 id。同一個
    鍵錄了好幾次就依序取用；取完再叫就重複用最後一筆並記一次 ``repeat``。

    重複用而不是報未命中，是因為「同一個問題問第二次」在真跑時本來就會拿到同樣的
    答案；把它算成未命中會製造大量假分歧。但它仍然被數出來，因為次數變多本身就是
    一種行為改變（模型變囉嗦了）。
    """

    def __init__(self, calls: Sequence[RecordedCall]) -> None:
        self._queues: dict[tuple[str, str], list[RecordedCall]] = {}
        for call in calls:
            self._queues.setdefault(call.key, []).append(call)
        self._cursor: dict[tuple[str, str], int] = {}
        self.report = ReplayReport()

    def answer(self, name: str, arguments: Any) -> ToolSuccess | ToolFailure:
        """查一次呼叫該回什麼。

        :param name: 工具名稱。
        :param arguments: 這次的參數（已解析的 JSON）。
        :returns: 錄下來的結果；找不到則是一個標了 :data:`NO_RECORDING` 的失敗。
        """
        key = (name, canonical(arguments))
        queue = self._queues.get(key)
        if not queue:
            self.report.misses.append(key)
            return ToolFailure(
                code=NO_RECORDING,
                message=MISS_MESSAGE,
                content=(TextBlock(text=MISS_MESSAGE),),
            )

        index = self._cursor.get(key, 0)
        if index >= len(queue):
            self.report.repeats += 1
            call = queue[-1]
        else:
            self._cursor[key] = index + 1
            self.report.hits += 1
            call = queue[index]

        if call.is_error:
            # 錯誤也要照樣重現。把當初的失敗換成成功，等於偷偷給模型一條它當初沒有的
            # 路——之後的每一步都不再可比。
            return ToolFailure(
                code=RECORDED_ERROR,
                message="（重跑）原始紀錄裡這次呼叫就是失敗的",
                content=call.content,
                meta=call.meta,
            )
        # ⚠️ ``value=None`` 是**刻意的**，不是偷懶。不變式 #6：``value`` 不進
        # ``tool/result`` 事件，所以 log 裡本來就沒有它。模型只看得到 ``content``，
        # 而重跑只需要讓模型看到跟當初一樣的東西。
        return ToolSuccess(value=None, content=call.content, meta=call.meta)

    def finish(self) -> ReplayReport:
        """收尾，把沒被叫到的錄音補進報告。

        :returns: 這次重跑的比對材料。
        """
        for key, queue in self._queues.items():
            for _ in range(len(queue) - self._cursor.get(key, 0)):
                self.report.unused.append(key)
        return self.report


def recorded_tools_setup(recorded: RecordedTools):
    """做一個 ``CreateAgentOptions.setup``，把替身掛到這個 agent 上。

    掛在 **agent 的 scoped context**，所以它只影響這一個 agent——同一個行程裡再開
    一個正常的 agent 不會被波及。

    :param recorded: 要用的錄音。
    :returns: 可以傳給 ``CreateAgentOptions(setup=...)`` 的函式。
    """

    def setup(ctx: Context) -> None:
        async def substitute(execution: Any, next_: Any) -> Any:
            # **不呼叫 next_()** —— 這就是短路的意思。工具本體不會執行。
            return recorded.answer(execution.name, execution.arguments)

        ctx.on("tools/execute", substitute)

    return setup


__all__ = [
    "MISS_MESSAGE",
    "NO_RECORDING",
    "RECORDED_ERROR",
    "RecordedTools",
    "ReplayReport",
    "recorded_tools_setup",
]
