"""具體的 agent driver：turn / step 迴圈（``ctx.agent_loop``）。

這是 :class:`~harness_core.core.agent.Agent` 契約**唯一**的實作。擴充插件依賴
``agent`` 模組的事件與服務，不依賴這裡，所以迴圈本身可以整個換掉。

一個 **step** 是一次模型請求加上它呼叫的工具；一個 **turn** 是**零**到多個 step。
零很重要——被 ``agent/pre-step`` 擋下的輸入，turn 仍會開了又關，log 記得
「使用者確實送過，但被擋」。只有 step 那一層的話，這件事無處可記。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from .agent import (
    RUNTIME_CONTEXT_SOURCE,
    Agent,
    AgentError,
    AgentOptions,
    AgentRegistry,
    AgentStatus,
    CancelCause,
    CreateAgentOptions,
    Enter,
    Inbox,
    InboxTarget,
    PreStepDecision,
    Reject,
)
from .context import Context, Service
from .conversation import LlmError, LlmRequest, MessageAssembler
from .ids import MessageId, SessionId
from .message import MessageSource, TextBlock, ToolUseBlock, UserMessage
from .prompt import AssembleContext, PromptAssembly
from .tools import ToolRegistry
from .tools.types import ToolCallRequest, ToolResult, ToolSuccess
from .session import Session, SessionStore
from .session.types import TurnEndReason

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _StepOutcome:
    """一個 step 跑完之後，turn 需要知道的事。"""

    finish_reason: str | None
    owes_more: bool
    """模型欠我們一次「看過工具結果之後」的回應。"""


def _parse_arguments(raw: str) -> Any:
    """把模型產生的參數字串解析成值。

    解析失敗不在這裡爆——交給管線物化成 ``INVALID_ARGS`` 錯誤結果，模型看得到訊息，
    turn 也不會因此中斷。
    """
    import json

    try:
        return json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return raw


class LoopAgent(Agent):
    """``Agent`` 契約的具體實作。

    這個類別是套件內部的——外面的東西只透過 ``ctx.agents`` 拿到 :class:`Agent`。
    """

    def __init__(
        self,
        ctx: Context,
        session: Session,
        options: AgentOptions,
    ) -> None:
        self._ctx = ctx
        self._agent_ctx: Context | None = None
        self._session = session
        self._options = options
        self._inbox = Inbox()
        self._status: AgentStatus = "idle"
        self._task: asyncio.Task[None] | None = None
        self._turn_no = 0
        self._started = False
        self._cancel_cause: CancelCause | None = None

    # ── Agent 契約 ──────────────────────────────────────────────────────

    @property
    def id(self) -> SessionId:
        return self._session.id

    @property
    def options(self) -> AgentOptions:
        return self._options

    @property
    def session(self) -> Session:
        return self._session

    @property
    def inbox(self) -> Inbox:
        return self._inbox

    @property
    def status(self) -> AgentStatus:
        return self._status

    @property
    def ctx(self) -> Context:
        if self._agent_ctx is None:
            raise AgentError("這個 agent 的 scoped context 還沒綁定")
        return self._agent_ctx

    def _attach_ctx(self, ctx: Context) -> None:
        """由工廠在建構後綁定 scoped context。

        分兩步是因為 scope key 就是 agent 自己：context 開得出來之前，agent 物件必須
        先存在。
        """
        self._agent_ctx = ctx

    def send(self, message: UserMessage, target: InboxTarget, wakeup: bool) -> None:
        self._inbox.send(message, target)
        self._ctx.emit("agent/inbox/inserted", self, message, scope=self)
        if wakeup:
            self._wake()

    def cancel(self, cause: CancelCause, *, keep_inbox: bool = False) -> None:
        self._cancel_cause = cause
        if not keep_inbox:
            for message in self._inbox.clear():
                self._ctx.emit("agent/inbox/discarded", self, message, scope=self)
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def when_idle(self) -> None:
        while True:
            task = self._task
            if task is None or task.done():
                return
            # asyncio.wait 不傳播例外——driver 的失敗走 agent/error，不該從這裡冒出來。
            await asyncio.wait([task])

    # ── driver ─────────────────────────────────────────────────────────

    def _wake(self) -> None:
        if self._task is not None and not self._task.done():
            return  # 活著的 driver 自己會認領佇列
        self._set_status("running")
        self._task = asyncio.create_task(self._drive())

    def _set_status(self, status: AgentStatus) -> None:
        if self._status == status:
            return
        self._status = status
        self._ctx.emit("agent/status", self, status, scope=self)

    async def _drive(self) -> None:
        try:
            if not self._started:
                self._started = True
                self._ctx.emit("agent/session-start", self, "startup", scope=self)
            while not self._inbox.is_empty():
                await self._turn()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("agent %s 的 driver 失敗", self.id)
            self._ctx.emit("agent/error", self, self._turn_no, exc, scope=self)
        finally:
            self._set_status("idle")

    async def _turn(self) -> None:
        self._turn_no += 1
        turn = self._turn_no
        self._session.append("turn/start", {"turn": turn})

        reason: TurnEndReason = "completed"
        error_payload: dict[str, Any] | None = None
        step = 0
        at_turn_boundary = True
        try:
            while True:
                batch = self._inbox.claim(at_turn_boundary)
                at_turn_boundary = False
                for message in batch:
                    self._ctx.emit("agent/inbox/claimed", self, message, turn, scope=self)

                decision = await self._pre_step(
                    batch, turn, step + 1, initial=step == 0
                )
                if isinstance(decision, Reject):
                    # 被擋的訊息就停在這裡：不丟回 inbox、不變成 user/message。
                    # 但 turn 仍然開了又關，log 記得這次嘗試。
                    reason = "blocked"
                    break

                step += 1
                outcome = await self._step(decision.messages, turn, step)
                if outcome.finish_reason == "max-tokens":
                    # max-tokens 是黏的：任何一個 step 被截斷，整個 turn 就是被截斷的，
                    # 之後正常完成的 step 不能把結論降級回 completed。
                    reason = "max-tokens"

                if outcome.owes_more:
                    continue  # 模型欠我們一次「看過工具結果之後」的回應

                # 只有 next-step 能延長這個 turn。next-turn 的訊息屬於**下一個** turn，
                # 由 driver 的外層迴圈開新的 turn 來處理——每則提問是自己的一個 turn。
                if self._inbox.next_step:
                    continue

                # 想讓 turn 繼續的 listener 是 agent.steer() 塞訊息，不是回傳投票——
                # 機器重讀 inbox，所以 listener 的註冊順序不影響結果。
                await self._ctx.serial("agent/turn-stopping", self, turn, scope=self)
                if not self._inbox.next_step:
                    break
        except asyncio.CancelledError:
            reason = "aborted"
            raise
        except LlmError as exc:
            reason = "error"
            error_payload = exc.failure.to_json()
            raise
        except Exception as exc:
            reason = "error"
            error_payload = {
                "code": "UNKNOWN",
                "message": str(exc),
                "provider": None,
                "retryable": False,
            }
            raise
        finally:
            # turn 開了就必須關——留下永遠開著的 turn 會擋住之後的 fork 與壓縮。
            payload: dict[str, Any] = {"turn": turn, "reason": reason}
            if error_payload is not None:
                payload["error"] = error_payload
            self._session.append("turn/end", payload)

    async def _pre_step(
        self, batch: list[UserMessage], turn: int, step: int, *, initial: bool
    ) -> PreStepDecision:
        payload = {"agent": self, "messages": tuple(batch), "turn": turn, "step": step}
        decision = await self._ctx.waterfall(
            "agent/pre-step",
            payload,
            default=lambda: Enter(messages=tuple(batch)),
            scope=self,
        )
        if initial and isinstance(decision, Enter) and not decision.messages:
            # 把 turn 的**第一次**認領改寫成空的等同於拒絕：沒有輸入就沒有 step 可跑。
            # 但工具續行的批次本來就是空的（模型欠我們一次看過結果的回應），那不是拒絕。
            return Reject()
        return decision

    async def _step(
        self, messages: tuple[UserMessage, ...], turn: int, step: int
    ) -> "_StepOutcome":
        session = self._session
        session.append("step/start", {"turn": turn, "step": step})

        for message in messages:
            session.append("user/message", message.to_json(), surface_op="append")

        assembly = await self._ctx.system_prompt.assemble(
            AssembleContext(scope=self, agent=self)
        )
        self._materialize_contexts(assembly)

        request = self._build_request(assembly)
        self._log_header_if_changed(request, assembly)

        assembler = MessageAssembler(request.provider, request.model)
        chunk_seqs: list[int] = []
        async for chunk in self._ctx.llm.stream(request):
            event = session.append(
                "assistant/chunk",
                {"turn": turn, "step": step, "chunk": chunk.to_json()},
            )
            chunk_seqs.append(event.seq)
            assembler.feed(chunk)

        message = assembler.build()
        data: dict[str, Any] = {"turn": turn, "step": step, "message": message.to_json()}
        if assembler.usage is not None:
            data["usage"] = assembler.usage.to_json()
        session.append(
            "assistant/message",
            data,
            surface_op="append",
            source_event_seqs=chunk_seqs,
        )

        calls = [b for b in message.content if isinstance(b, ToolUseBlock)]
        concluded = False
        if calls:
            concluded = await self._run_tools(calls, turn, step)

        session.append("step/end", {"turn": turn, "step": step})
        return _StepOutcome(
            finish_reason=assembler.finish_reason,
            owes_more=bool(calls) and not concluded,
        )

    async def _run_tools(
        self, calls: list[ToolUseBlock], turn: int, step: int
    ) -> bool:
        """執行這個 step 要求的工具呼叫，回傳是否有結果宣告 turn 該結束。

        排程用工具自己的並行分類：連續的 parallel 呼叫一起跑，exclusive 的獨佔並形成
        屏障。分類是 fail-closed 的——沒宣告就是獨佔。
        """
        session = self._session
        tools: ToolRegistry = self._ctx.tools
        for call in calls:
            session.append(
                "tool/call",
                {
                    "turn": turn,
                    "step": step,
                    "call_id": str(call.call_id),
                    "name": call.name,
                    "arguments": call.arguments,
                },
            )

        results = await self._dispatch_calls(calls, tools)

        concluded = False
        deferred: list[UserMessage] = []
        for call, result in zip(calls, results):
            session.append(
                "tool/result",
                {
                    "turn": turn,
                    "step": step,
                    "call_id": str(call.call_id),
                    "content": [b.to_json() for b in result.content],
                    "is_error": result.is_error,
                    **({"meta": result.meta} if result.meta is not None else {}),
                },
                surface_op="append",
            )
            deferred.extend(result.additional_contexts)
            if isinstance(result, ToolSuccess) and result.concludes_turn:
                concluded = True

        # additionalContexts 在**記錄完所有工具結果之後**才接上，這樣 call 與 result
        # 的相鄰關係不會被打斷。
        for context in deferred:
            self._inbox.send(context, "next-step")
            self._ctx.emit("agent/inbox/inserted", self, context, scope=self)

        return concluded

    async def _dispatch_calls(
        self, calls: list[ToolUseBlock], tools: ToolRegistry
    ) -> list[ToolResult]:
        results: list[ToolResult] = []
        batch: list[ToolUseBlock] = []

        async def flush() -> None:
            if not batch:
                return
            settled = await asyncio.gather(
                *(self._execute_call(c, tools) for c in batch)
            )
            results.extend(settled)
            batch.clear()

        for call in calls:
            mode = tools.execution_mode(
                call.name, _parse_arguments(call.arguments), scope=self
            )
            if mode == "parallel":
                batch.append(call)
                continue
            await flush()
            results.append(await self._execute_call(call, tools))
        await flush()
        return results

    async def _execute_call(
        self, call: ToolUseBlock, tools: ToolRegistry
    ) -> ToolResult:
        return await tools.execute(
            ToolCallRequest(
                call_id=call.call_id,
                name=call.name,
                arguments=_parse_arguments(call.arguments),
                agent=self,
            )
        )

    def _materialize_contexts(self, assembly: PromptAssembly) -> None:
        """把動態 context 物化成 log 裡的訊息。

        它們是模型可見的，所以必須 logged——而且**只在變了的時候記**，不然 git branch
        這種東西會把 log 灌爆。
        """
        if not assembly.contexts:
            return
        text = "\n\n".join(assembly.contexts)
        for event in reversed(self._session.events):
            if event.type != "user/message":
                continue
            source = event.data.get("source") or {}
            if source.get("kind") != RUNTIME_CONTEXT_SOURCE.kind:
                continue
            blocks = event.data.get("content") or []
            if blocks and blocks[0].get("text") == text:
                return  # 沒變，不記
            break
        message = UserMessage(
            id=MessageId(f"ctx:{self._session.seq}"),
            content=(TextBlock(text=text),),
            source=RUNTIME_CONTEXT_SOURCE,
        )
        self._session.append("user/message", message.to_json(), surface_op="append")

    def _build_request(self, assembly: PromptAssembly) -> LlmRequest:
        options = self._options
        if not options.provider or not options.model:
            raise AgentError("agent 沒有設定 provider / model")
        return LlmRequest(
            provider=options.provider,
            model=options.model,
            messages=tuple(self._session.derive_messages()),
            system=assembly.system,
            tools=assembly.tools,
            max_tokens=options.max_tokens,
            temperature=options.temperature,
        )

    def _log_header_if_changed(
        self, request: LlmRequest, assembly: PromptAssembly
    ) -> None:
        header = {
            "config": {
                "provider": request.provider,
                "model": request.model,
                "max_tokens": request.max_tokens,
                "temperature": request.temperature,
            },
            "system": request.system,
            "tools": [t.to_json() for t in assembly.tools],
        }
        previous = self._session.request_header()
        if isinstance(previous, dict) and previous.get("header") == header:
            return
        reason = "initial" if previous is None else "change"
        self._session.append("request/header", {"header": header, "reason": reason})


class AgentLoop(Service):
    """agent 工廠與 driver（``ctx.agent_loop``）。"""

    name = "agent_loop"
    inject = ("agents", "sessions", "system_prompt", "llm")

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._registry: AgentRegistry = ctx.agents
        self._sessions: SessionStore = ctx.sessions

    async def start(self) -> None:
        self._registry.set_factory(self)

    async def create(self, owner_ctx: Context, options: CreateAgentOptions) -> Agent:
        """建立一個 agent 與它的 session。

        建立是一筆交易：``setup`` 在兩個身分都還沒發布之前組出 scoped 世界，途中失敗
        會回滾，不會留下半成品。

        :param owner_ctx: 結構上擁有這個生命週期的 context。
        :param options: 身分、session 中繼資料、agent 選項與 setup。
        :returns: 已發布的 agent。
        """
        if options.resume:
            session = self._sessions.get(options.id)
            if session is None:
                raise AgentError(
                    f"resume 需要 session '{options.id}' 已經在 store 裡"
                    "（先呼叫 sessions.restore）"
                )
        else:
            session = self._sessions.create(
                options.id,
                cwd=options.cwd,
                parent_session=options.parent_session,
                delegation_depth=options.delegation_depth,
            )
        agent = LoopAgent(self.ctx, session, options.options)
        # scope key 就是活的 agent 自己（dsh 的慣例），所以 context 只能在 agent 物件
        # 存在之後才開得出來——一個事實同時驅動 scope 可見性與 scope 生命週期。
        agent_ctx = owner_ctx.child(scope=agent)
        agent._attach_ctx(agent_ctx)

        try:
            if options.setup is not None:
                result = options.setup(agent_ctx)
                if result is not None:
                    await result
        except Exception:
            await agent_ctx.dispose()
            self._sessions.dispose(session.id)
            raise

        unregister = self._registry.register(agent)
        owner_ctx.effect(unregister)
        return agent

    async def dispose(self, agent: Any) -> None:
        """拆掉 :meth:`create` 建的三樣東西：進行中的 turn、scoped context、session。

        **先取消再等它閒下來。** 直接拆掉 scoped context 會讓進行中的 step 踩到已經
        消失的服務——那是「即時看起來沒事、下一個 await 才炸」的那種錯誤。

        :param agent: 要拆掉的 agent。
        """
        agent.cancel(CancelCause(kind="disposed"))
        await agent.when_idle()
        agent_ctx = getattr(agent, "_agent_ctx", None)
        if agent_ctx is not None:
            await agent_ctx.dispose()
        self._sessions.dispose(agent.session.id)


__all__ = ["AgentLoop", "LoopAgent"]
