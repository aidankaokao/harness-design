"""工具管線的型別：定義、執行、決定、結果。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Union

from ..ids import CallId
from ..json_value import JsonValue
from ..message import ContentBlock, UserMessage
from .presentation import ToolCallView, ToolResultView


class ToolError(Exception):
    """工具執行失敗，帶結構化的分類。"""

    def __init__(self, code: str, message: str) -> None:
        """
        :param code: 分類，例如 ``INVALID_ARGS`` / ``UNKNOWN_TOOL``。
        :param message: 人看的說明。
        """
        super().__init__(message)
        self.code = code
        self.message = message


UNKNOWN_TOOL = "UNKNOWN_TOOL"
INVALID_ARGS = "INVALID_ARGS"
INVALID_OUTPUT = "INVALID_TOOL_OUTPUT"
DENIED = "DENIED"
TIMEOUT = "TIMEOUT"
ABORTED = "ABORTED"


# ── 執行身分 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolExecution:
    """管線裡的一次工具呼叫。

    參數在進政策之前就已經跨過一次無損 JSON 的物化邊界並凍結，**而且不可改寫**——
    log、稽核、UI 與實際執行必須看到同一份參數。要改就拒絕並說明原因，讓模型自己
    重新呼叫；那樣 log 裡兩次呼叫都看得見，完整的真相。
    """

    call_id: CallId
    name: str
    arguments: JsonValue
    root_call_id: CallId
    agent: Any = None
    """代表哪個 agent 執行；同時是 scope 的路由 key。"""
    parent: object | None = None
    """外層傳輸執行的不透明 token（Code Mode 的巢狀派送用）。"""


class ToolRunContext:
    """交給工具實作的執行期上下文。"""

    __slots__ = ("execution", "_contexts", "_concludes")

    def __init__(self, execution: ToolExecution) -> None:
        self.execution = execution
        self._contexts: list[UserMessage] = []
        self._concludes = False

    @property
    def deferred_contexts(self) -> tuple[UserMessage, ...]:
        """這次執行延後掛上的 context。"""
        return tuple(self._contexts)

    @property
    def concludes_turn_requested(self) -> bool:
        """這次執行有沒有要求結束 turn。"""
        return self._concludes

    @property
    def call_id(self) -> CallId:
        """這次呼叫的身分。"""
        return self.execution.call_id

    @property
    def agent(self) -> Any:
        """代表哪個 agent 執行。"""
        return self.execution.agent

    def defer_context(self, context: UserMessage) -> None:
        """把一則 context 掛到**這次執行自己的結果**上。

        不是在還開著的呼叫裡直接注入——迴圈會在 ``tool/result`` 之後才把它接上，
        這樣 call 與 result 的相鄰關係不會被打斷。

        :param context: 要延後送出的 context。
        """
        self._contexts.append(context)

    def conclude_turn(self) -> None:
        """把這次成功的結果標記為當前 turn 的終點。

        意思是「**別再開新的了**」，不是「立刻中止」——已經在 inbox 裡的工作仍會跑完。
        跟取消是不同的兩件事。
        """
        self._concludes = True


# ── 結果 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolSuccess:
    """成功的執行結果。"""

    value: JsonValue
    """執行期的正規值。**刻意不寫進持久事件**——重播能重現呈現，但不重現中間值。"""
    content: tuple[ContentBlock, ...]
    """模型看到的投影。"""
    meta: JsonValue = None
    """呈現時需要、但模型不用看的資料。純呈現函數靠它才不必去外面查。"""
    additional_contexts: tuple[UserMessage, ...] = ()
    concludes_turn: bool = False
    is_error: Literal[False] = False


@dataclass(frozen=True, slots=True)
class ToolFailure:
    """失敗的執行結果。失敗**永遠不帶成功的值**。"""

    code: str
    message: str
    content: tuple[ContentBlock, ...]
    meta: JsonValue = None
    additional_contexts: tuple[UserMessage, ...] = ()
    is_error: Literal[True] = True


ToolResult = Union[ToolSuccess, ToolFailure]
"""一次工具呼叫的執行期結果。"""


@dataclass(frozen=True, slots=True)
class ToolResultProjection:
    """呈現器看得到的東西——**只有持久的部分**。

    刻意**不含 ``value``**：正規值是執行期的，不會進 ``tool/result`` 事件。呈現器
    如果讀得到 value，即時看起來一切正常，但從 log 重播時就拿不到——三個月後重開
    對話畫面就壞了，而且是在使用者面前壞。

    型別擋掉這個錯誤：呈現器根本拿不到 value，所以**寫不出依賴它的程式碼**。要用的
    東西就放進 ``meta``（那會進 log）。
    """

    content: tuple[ContentBlock, ...]
    is_error: bool
    meta: JsonValue = None

    @staticmethod
    def of(result: "ToolResult") -> "ToolResultProjection":
        """從執行期結果取出持久的部分。

        :param result: 執行期結果。
        :returns: 呈現器看得到的投影。
        """
        return ToolResultProjection(
            content=result.content, is_error=result.is_error, meta=result.meta
        )


# ── 三段管線的決定 ──────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Allow:
    """放行。"""

    kind: Literal["allow"] = "allow"


@dataclass(frozen=True, slots=True)
class Deny:
    """拒絕，並說明原因。"""

    reason: str
    kind: Literal["deny"] = "deny"


@dataclass(frozen=True, slots=True)
class Ask:
    """問人。**沒有 approval provider 時等同拒絕**（fail closed，不是放行）。"""

    reason: str | None = None
    kind: Literal["ask"] = "ask"


PreToolDecision = Union[Allow, Deny, Ask]
"""``tools/pre-execute`` 的回傳值。

刻意**沒有「改寫參數」**——history、稽核、UI 與執行必須一致。
"""


@dataclass(frozen=True, slots=True)
class Accept:
    """接受結果，可選擇替換投影或附加 context。

    **content 與 value 只能改一個**：改 content 是展示層政策，保留正規值；改 value
    會重新驗證並重算 content。要藏掉值就用 :class:`Block`。
    """

    content: tuple[ContentBlock, ...] | None = None
    value: JsonValue = None
    has_value: bool = False
    additional_contexts: tuple[UserMessage, ...] = ()
    kind: Literal["accept"] = "accept"


@dataclass(frozen=True, slots=True)
class Block:
    """擋下結果，把糾正回饋變成錯誤結果。"""

    feedback: tuple[ContentBlock, ...]
    additional_contexts: tuple[UserMessage, ...] = ()
    kind: Literal["block"] = "block"


PostToolDecision = Union[Accept, Block]
"""``tools/post-execute`` 的回傳值。"""


ToolGuard = Callable[[ToolExecution], Union[str, None]]
"""最後一道政策，跑在可擴充的 ``tools/pre-execute`` 之後、工具本體之前。

回傳字串 = 拒絕；``None`` = 不表態。**刻意沒有 allow 這個回傳值**——guard 只能減少
權限，所以後面的 guard 無法推翻前面的拒絕，**安全性不依賴註冊順序**。
"""


ExecutionMode = Literal["parallel", "exclusive"]
"""一次待處理呼叫的排程分類。"""


# ── 工具定義 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolOutput:
    """工具自己宣告的正規輸出契約。"""

    schema: dict[str, Any]
    """對每個成功的正規值強制執行。"""
    render: Callable[[JsonValue, JsonValue], "tuple[ContentBlock, ...]"]
    """``(args, value) -> 模型看到的內容``。純投影。"""
    presentation_meta: Callable[[JsonValue, JsonValue], JsonValue] | None = None
    """``(args, value) -> meta``。純投影，只對頂層呼叫計算。"""


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """一個註冊好的工具。

    ``schemas()`` 用**白名單**投影出模型看得到的欄位——``execute`` / ``timeout`` /
    並行分類 / 呈現器**絕不可以流到 wire 上**。
    """

    name: str
    description: str
    parameters: dict[str, Any]
    """JSON Schema，物件根。"""
    output: ToolOutput
    execute: Callable[[JsonValue, ToolRunContext], Awaitable[Any]]
    timeout_seconds: float | None = None
    """合作式的逾時預算。宣告它等於承諾這個實作在被取消時能收斂。"""
    is_concurrency_safe: Callable[[JsonValue], bool] | None = None
    """純同步的重疊分類器。**只有明確回傳 ``True`` 才並行**——沒宣告、丟例外、回傳
    非 ``True`` 一律獨佔。因為猜錯的代價不對等：誤判成並行可能讓兩個 write 撞同一個
    檔案，誤判成獨佔只是慢一點。"""
    finalize_content: (
        Callable[[ToolExecution, ToolResult], "tuple[ContentBlock, ...] | None"] | None
    ) = None
    """最後一哩的同步內容轉換。**必須是全函數且不可拋錯**——連管線失敗也會走到它。"""
    present_call: Callable[[JsonValue], ToolCallView | None] | None = None
    """進行中的卡片。**必須是純函數**（即時串流與 log 重播都會呼叫）。"""
    present_result: (
        Callable[[JsonValue, "ToolResultProjection"], ToolResultView | None] | None
    ) = None
    """完成的卡片。**必須是純函數**，而且只能用 :class:`ToolResultProjection` 裡的
    東西——那是唯一在重播時還拿得到的資料。"""


@dataclass(frozen=True, slots=True)
class ToolCallRequest:
    """呼叫端交給 :meth:`ToolRegistry.execute` 的輸入。"""

    call_id: CallId
    name: str
    arguments: JsonValue
    agent: Any = None
    root_call_id: CallId | None = None
    parent: object | None = None


__all__ = [
    "ABORTED",
    "DENIED",
    "INVALID_ARGS",
    "INVALID_OUTPUT",
    "TIMEOUT",
    "UNKNOWN_TOOL",
    "Accept",
    "Allow",
    "Ask",
    "Block",
    "Deny",
    "ExecutionMode",
    "PostToolDecision",
    "PreToolDecision",
    "ToolCallRequest",
    "ToolDefinition",
    "ToolError",
    "ToolExecution",
    "ToolFailure",
    "ToolGuard",
    "ToolOutput",
    "ToolResult",
    "ToolResultProjection",
    "ToolRunContext",
    "ToolSuccess",
]
