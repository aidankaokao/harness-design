"""Agent 介面、Inbox、以及 ``agent/*`` 事件詞彙（``ctx.agents``）。

這裡只有**契約**；具體的 driver 在 :mod:`harness_core.core.loop`。擴充插件依賴這個
模組，不依賴 driver，所以迴圈本身是可換的。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Protocol

from .context import Context, Service
from .disposable import Disposer, once
from .ids import SessionId
from .message import MessageSource, UserMessage
from .session import Session

InboxTarget = Literal["next-turn", "next-step"]
"""agent 擁有的兩條待處理佇列。"""

AgentStatus = Literal["idle", "running"]
"""``running`` 描述整個 driver 的排空區間，可能橫跨連續數個 turn；它**不代表**現在
有一個 turn 開著。"""

RUNTIME_CONTEXT_SOURCE = MessageSource("runtime-context")
"""動態 prompt context 物化成訊息時帶的來源，跟人類輸入區分開。"""


class AgentError(RuntimeError):
    """agent 的生命週期或投遞操作無效。"""


@dataclass(frozen=True, slots=True)
class AgentOptions:
    """建立 agent 時的選項。人格屬於 prompt section，不在這裡。"""

    provider: str = ""
    model: str = ""
    max_tokens: int | None = None
    temperature: float | None = None


@dataclass(frozen=True, slots=True)
class CancelCause:
    """一個活著的 driver 為什麼被取消。"""

    kind: Literal["user", "parent", "hook", "disposed"]
    reason: str | None = None


# ── Inbox ───────────────────────────────────────────────────────────────


class Inbox:
    """兩條有序的待處理訊息佇列。

    純資料——通知由 agent 負責發，因為 inbox 不該認識 context。
    """

    __slots__ = ("_next_turn", "_next_step")

    def __init__(self) -> None:
        self._next_turn: list[UserMessage] = []
        self._next_step: list[UserMessage] = []

    @property
    def next_turn(self) -> tuple[UserMessage, ...]:
        """等待下一個 turn 邊界的訊息。"""
        return tuple(self._next_turn)

    @property
    def next_step(self) -> tuple[UserMessage, ...]:
        """等待下一個 step 邊界的訊息。"""
        return tuple(self._next_step)

    def is_empty(self) -> bool:
        """兩條佇列都空了嗎。

        :returns: 都空為 ``True``。
        """
        return not self._next_turn and not self._next_step

    def send(self, message: UserMessage, target: InboxTarget) -> None:
        """把訊息放進一條佇列。

        :param message: 要投遞的訊息。
        :param target: 放哪一條。
        :raises AgentError: 這個 message id 已經在待處理中。
        """
        if any(m.id == message.id for m in (*self._next_turn, *self._next_step)):
            raise AgentError(f"訊息 '{message.id}' 已經在 inbox 裡了")
        bucket = self._next_step if target == "next-step" else self._next_turn
        bucket.append(message)

    def claim(self, at_turn_boundary: bool) -> list[UserMessage]:
        """把下一個 step 要處理的訊息**移出** inbox。

        拿走**所有** ``next-step``；在 turn 邊界時**額外拿一則** ``next-turn``——只拿
        一則是因為每則使用者提問應該是自己的一個 turn，三則排隊的提問要跑三個 turn。

        :param at_turn_boundary: 現在是不是 turn 邊界。
        :returns: 認領到的訊息，依 next-step 先、next-turn 後的順序。
        """
        batch = self._next_step[:]
        self._next_step.clear()
        if at_turn_boundary and self._next_turn:
            batch.append(self._next_turn.pop(0))
        return batch

    def clear(self) -> list[UserMessage]:
        """清空兩條佇列。

        :returns: 被丟棄的訊息。
        """
        discarded = [*self._next_turn, *self._next_step]
        self._next_turn.clear()
        self._next_step.clear()
        return discarded


# ── Agent 契約 ──────────────────────────────────────────────────────────


class Agent(ABC):
    """每個插件（UI、hooks、orchestrator）programming 的對象。"""

    @property
    @abstractmethod
    def id(self) -> SessionId:
        """跟 session 共用的唯一身分。"""

    @property
    @abstractmethod
    def options(self) -> AgentOptions:
        """這個 agent 的請求走哪個路由與模型。"""

    @property
    @abstractmethod
    def session(self) -> Session:
        """這個 agent 驅動的 session；它的 log 是持久的真相來源。"""

    @property
    @abstractmethod
    def inbox(self) -> Inbox:
        """待處理工作的投影。"""

    @property
    @abstractmethod
    def status(self) -> AgentStatus:
        """目前的生命週期狀態。"""

    @property
    @abstractmethod
    def ctx(self) -> Context:
        """agent 的 scoped context；透過它註冊的東西隨這個 agent 消亡。"""

    @abstractmethod
    def send(self, message: UserMessage, target: InboxTarget, wakeup: bool) -> None:
        """把訊息投遞到一條佇列，並決定要不要叫醒 driver。

        ``wakeup`` 是**獨立的維度**——「放哪一條佇列」跟「要不要開始工作」是兩件事。

        :param message: 要投遞的訊息。
        :param target: 放哪一條佇列。
        :param wakeup: 是否叫醒 driver。
        """

    def followup(self, message: UserMessage) -> None:
        """排一個普通的後續 turn 並叫醒 driver。

        :param message: 使用者的提問。
        """
        self.send(message, "next-turn", True)

    def steer(self, message: UserMessage) -> None:
        """對最近的 step 轉向。閒置的 driver 會被叫醒。

        :param message: 轉向內容。
        """
        self.send(message, "next-step", True)

    def inject(self, message: UserMessage) -> None:
        """給下一個 step 注入模型可見的 context，**不叫醒 driver**。

        因為注入 context 不構成讓 agent 工作的理由——否則檔案監控會讓你存個檔 agent
        就自己動起來。副作用是 agent 一直閒置時它可能永遠不生效；**這是刻意的**。

        :param message: 要注入的 context。
        """
        self.send(message, "next-step", False)

    @abstractmethod
    def cancel(self, cause: CancelCause, *, keep_inbox: bool = False) -> None:
        """中止目前活著的 turn。

        :param cause: 取消的原因。
        :param keep_inbox: 保留待處理工作，只中止進行中的 turn。
        """

    @abstractmethod
    async def when_idle(self) -> None:
        """等到這個 agent 沒有任何活著的 driver。"""


class AgentFactory(Protocol):
    """建立 agent 的介面。driver 註冊它，消費端就不必依賴具體的迴圈套件。"""

    async def create(self, owner_ctx: Context, options: "CreateAgentOptions") -> Agent:
        """建立並發布一個 agent。

        :param owner_ctx: 結構上擁有這個生命週期的 context。
        :param options: 身分、session 中繼資料、agent 選項與 setup。
        :returns: 已發布的 agent。
        """
        ...

    async def dispose(self, agent: Agent) -> None:
        """拆掉 :meth:`create` 建出來的東西。

        **建立的每一樣東西都要有人負責拆。** 建立是工廠做的三件事（session、scoped
        context、註冊），所以拆也只有工廠知道要拆什麼；註冊表只負責把它從表上拿掉。

        :param agent: 要拆掉的 agent。
        """
        ...


@dataclass(frozen=True, slots=True)
class CreateAgentOptions:
    """建立一個 agent 需要的一切。"""

    id: SessionId
    options: AgentOptions = field(default_factory=AgentOptions)
    cwd: str | None = None
    setup: Callable[[Context], None | Awaitable[None]] | None = None
    resume: bool = False
    """session 已經在 store 裡（剛從持久層復原），綁上去而不是新建。

    做成明確的欄位，不是讓 ``create`` 看到同名 session 就自動接管——後者會讓「不小心
    用了已存在的 id」從一個大聲的錯誤變成一次無聲的接管。
    """
    parent_session: SessionId | None = None
    """委派來源。**血緣是資料，不影響可見性**——子 agent 看不到父的歷史，
    要什麼得由呼叫端寫進任務描述。"""
    delegation_depth: int = 0
    """第幾層委派。0 是使用者直接開的。限制深度就讀這個數字。"""
    """在 agent 與 session **尚未發布之前**組出它的 scoped 世界。

    只註冊，不驅動。這裡拋錯會回滾整個建立過程，不會留下半成品。
    """


class AgentRegistry(Service):
    """活著的 agent 註冊表（``ctx.agents``）。

    建立本身由實作 :class:`AgentFactory` 的插件提供，所以消費端用 ``ctx.agents`` 就好，
    不必依賴具體的迴圈。
    """

    name = "agents"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._agents: dict[SessionId, Agent] = {}
        self._removers: dict[SessionId, Disposer] = {}
        self._factory: AgentFactory | None = None

    def set_factory(self, factory: AgentFactory) -> Disposer:
        """註冊建立 agent 的工廠（driver 在建構時呼叫）。

        :param factory: 工廠實作。
        :returns: 清空工廠槽用的冪等 Disposer。
        :raises AgentError: 已經註冊過工廠。
        """
        if self._factory is not None:
            raise AgentError("已經註冊過 agent 工廠了")
        self._factory = factory

        def clear() -> None:
            if self._factory is factory:
                self._factory = None

        return self.ctx.effect(once(clear))

    async def create(self, options: CreateAgentOptions) -> Agent:
        """透過已註冊的工廠建立並發布一個 agent。

        :param options: 身分、session 中繼資料與 agent 選項。
        :returns: 已發布的 agent。
        :raises AgentError: 沒有註冊工廠。
        """
        if self._factory is None:
            raise AgentError("沒有註冊 agent 工廠（要掛載一個 driver 插件）")
        return await self._factory.create(self.ctx, options)

    def register(self, agent: Agent) -> Disposer:
        """把一個已建好的 agent 記進註冊表並發布 ``agent/created``。

        :param agent: 已建好的 agent。
        :returns: 取消註冊用的冪等 Disposer；它會發布 ``agent/disposed``。
        :raises AgentError: 這個 id 已經有活著的 agent。
        """
        if agent.id in self._agents:
            raise AgentError(f"agent '{agent.id}' 已經註冊了")
        self._agents[agent.id] = agent
        self.ctx.emit("agent/created", agent, scope=agent)

        def unregister() -> None:
            if self._agents.get(agent.id) is agent:
                del self._agents[agent.id]
                self._removers.pop(agent.id, None)
                self.ctx.emit("agent/disposed", agent, scope=agent)

        remover = once(unregister)
        # 自己也留一份：``dispose()`` 要能從 id 找到怎麼移除，不能只靠呼叫端保管。
        self._removers[agent.id] = remover
        return remover

    def get(self, id: SessionId) -> Agent | None:
        """查一個活著的 agent。

        :param id: 共用的 agent/session 身分。
        :returns: agent，不存在則為 ``None``。
        """
        return self._agents.get(id)

    def list(self) -> list[Agent]:
        """所有活著的 agent，依註冊順序。

        :returns: 新的 list；改它不影響註冊表。
        """
        return list(self._agents.values())

    async def dispose(self, id: SessionId) -> bool:
        """拆掉一個活著的 agent，連同它的 session。

        **先讓工廠拆掉它建的東西，最後才把它從表上移除。** 順序反過來的話，
        ``agent/disposed`` 會在東西還沒拆完時就發出去——那則事件的意思就變成
        「正在拆」而不是「已經拆完」。

        :param id: 共用的 agent/session 身分。
        :returns: 真的有拆到東西為 ``True``；不存在則為 ``False``（不是錯誤）。
        :raises AgentError: 沒有註冊工廠。
        """
        agent = self._agents.get(id)
        if agent is None:
            return False
        if self._factory is None:
            raise AgentError("沒有註冊 agent 工廠（要掛載一個 driver 插件）")
        await self._factory.dispose(agent)
        remove = self._removers.get(id)
        if remove is not None:
            remove()
        return True


# ── pre-step 的決定 ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Reject:
    """不進入這個 step。turn 仍會開了又關，所以 log 記得這次嘗試。"""

    kind: Literal["reject"] = "reject"


@dataclass(frozen=True, slots=True)
class Enter:
    """進入這個 step，並用這批訊息。"""

    messages: tuple[UserMessage, ...]
    kind: Literal["enter"] = "enter"


PreStepDecision = Reject | Enter
"""``agent/pre-step`` 的回傳值。"""


__all__ = [
    "RUNTIME_CONTEXT_SOURCE",
    "Agent",
    "AgentError",
    "AgentFactory",
    "AgentOptions",
    "AgentRegistry",
    "AgentStatus",
    "CancelCause",
    "CreateAgentOptions",
    "Enter",
    "Inbox",
    "InboxTarget",
    "PreStepDecision",
    "Reject",
]
