"""工具註冊表與守衛式執行管線（``ctx.tools``）。

管線分三段，**差別不是時間點，是它們拿得到什麼、能回傳什麼**：

======================= ============================== =========================
段                       拿得到                          回傳
======================= ============================== =========================
``tools/pre-execute``    呼叫（名稱、參數）                 allow / deny / ask
registered guards        同上                             只能拒絕
``tools/execute``        呼叫 + **``next()`` 就是執行本身**  結果
``tools/post-execute``   呼叫 + **結果**                   accept / block
======================= ============================== =========================

中間那段是 around dispatch：``next()`` 不是「下一個 listener」，是「真的去執行這個
工具」這個動作本身。所以 timeout 是一行、retry 是呼叫 ``next()`` 多次——這兩件事在
「前一個點 + 後一個點」的設計下**做不到**。

可見性只有一個解析函數，同時服務組 prompt、查工具、執行分派。**被過濾掉的工具在
prompt 裡消失且執行時拒絕，兩者完全一致**——中間狀態會讓模型以為自己參數寫錯，反覆
重試燒 token。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..context import Service
from ..conversation import ToolSchema
from ..disposable import Disposer
from ..json_value import NotJsonError, snapshot_json
from ..message import ContentBlock, TextBlock
from ..scope import Restriction, ScopeKey, ScopedList, ScopedRegistry
from .presentation import ToolCallView, ToolResultView
from .schema import ValidationError, assert_object_schema, assert_supported_schema
from .schema import validate as validate_value
from .types import (
    ABORTED,
    DENIED,
    INVALID_ARGS,
    INVALID_OUTPUT,
    TIMEOUT,
    UNKNOWN_TOOL,
    Accept,
    Allow,
    Ask,
    Block,
    Deny,
    ExecutionMode,
    PostToolDecision,
    PreToolDecision,
    ToolCallRequest,
    ToolDefinition,
    ToolError,
    ToolExecution,
    ToolFailure,
    ToolGuard,
    ToolOutput,
    ToolResult,
    ToolResultProjection,
    ToolRunContext,
    ToolSuccess,
)

logger = logging.getLogger(__name__)


def text_content(text: str) -> tuple[ContentBlock, ...]:
    """把純文字包成模型看得到的內容（最常見的投影）。

    :param text: 內容。
    :returns: 單一文字區塊。
    """
    return (TextBlock(text=text),)


class ToolRegistry(Service):
    """工具註冊表與執行管線（``ctx.tools``）。"""

    name = "tools"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._tools: ScopedRegistry[ToolDefinition] = ScopedRegistry()
        self._guards: ScopedList[ToolGuard] = ScopedList()

    async def start(self) -> None:
        if self.ctx.has("system_prompt"):
            # 工具 schema 自動流進 prompt——組裝每個 step 重跑一次，所以熱裝的工具
            # 下一個 step 就出現，dispose 的下一個 step 就消失。
            self.ctx.system_prompt.tools(
                lambda actx: self.schemas(actx.scope)
            )

    # ── 註冊 ────────────────────────────────────────────────────────────

    def register(
        self, definition: ToolDefinition, scope: ScopeKey | None = None
    ) -> Disposer:
        """註冊一個工具。scope 層的同名工具蓋掉 global。

        :param definition: 工具定義。
        :param scope: 註冊到哪個 scope；``None`` 表示 global。
        :returns: 取消註冊用的冪等 Disposer。
        :raises ToolError: 同一層已有同名工具，或 schema 不在支援的子集裡。
        """
        try:
            assert_object_schema(definition.parameters, path=f"{definition.name}.parameters")
            assert_supported_schema(definition.output.schema, path=f"{definition.name}.output")
        except ValueError as exc:
            raise ToolError("INVALID_SCHEMA", str(exc)) from None
        if definition.timeout_seconds is not None and definition.timeout_seconds <= 0:
            raise ToolError("INVALID_TIMEOUT", f"{definition.name} 的 timeout 必須為正數")

        try:
            disposer = self._tools.register(definition.name, definition, scope)
        except ValueError as exc:
            raise ToolError("DUPLICATE_TOOL", str(exc)) from None
        self.ctx.emit("tools/change")
        return self.ctx.effect(disposer)

    def restrict(self, filter: Restriction, scope: ScopeKey) -> Disposer:
        """過濾一個 scope 繼承來的 global 工具。多條取交集。

        :param filter: 過濾條件。
        :param scope: 套用到哪個 scope。
        :returns: 解除用的冪等 Disposer。
        """
        disposer = self._tools.restrict(filter, scope)
        self.ctx.emit("tools/change")
        return self.ctx.effect(disposer)

    def guard(self, guard: ToolGuard, scope: ScopeKey | None = None) -> Disposer:
        """註冊一道單調的守衛，跑在 ``tools/pre-execute`` 之後、工具本體之前。

        :param guard: 同步檢查；回傳字串即拒絕。
        :param scope: 只套用到某個 scope；``None`` 表示全域。
        :returns: 取消註冊用的冪等 Disposer。
        """
        return self.ctx.effect(self._guards.add(guard, scope))

    # ── 可見性（**唯一**的解析函數）────────────────────────────────────

    def get(self, name: str, scope: ScopeKey | None = None) -> ToolDefinition | None:
        """查一個工具在某個 scope 眼中的樣子。

        :param name: 工具名稱。
        :param scope: 查詢者的 scope。
        :returns: 解析到的定義，看不到則為 ``None``。
        """
        return self._tools.resolve(name, scope)

    def schemas(self, scope: ScopeKey | None = None) -> list[ToolSchema]:
        """投影出模型看得到的欄位。

        **白名單**：只有 name / description / parameters 會出去。執行函式、逾時、
        並行分類器、呈現器絕不可以流到 wire 上。

        :param scope: 查詢者的 scope。
        :returns: 每個可見工具一份 schema。
        """
        return [
            ToolSchema(
                name=d.name, description=d.description, parameters=dict(d.parameters)
            )
            for _, d in self._tools.entries(scope)
        ]

    def execution_mode(
        self, name: str, arguments: Any, scope: ScopeKey | None = None
    ) -> ExecutionMode:
        """分類一次待處理的呼叫。

        **只有明確回傳 ``True`` 才並行**——不認得、沒宣告、無效、丟錯的一律獨佔。
        往安全的方向倒。

        :param name: 工具名稱。
        :param arguments: 已解析的參數。
        :param scope: 呼叫者的 scope。
        :returns: fail-closed 的排程分類。
        """
        definition = self.get(name, scope)
        if definition is None or definition.is_concurrency_safe is None:
            return "exclusive"
        try:
            return "parallel" if definition.is_concurrency_safe(arguments) is True else "exclusive"
        except Exception:
            logger.exception("%s 的並行分類器丟錯，視為獨佔", name)
            return "exclusive"

    # ── 執行 ────────────────────────────────────────────────────────────

    async def execute(self, request: ToolCallRequest) -> ToolResult:
        """跑完 pre 政策、守衛、around dispatch、post 政策、內容定案與最終通知。

        工具與 listener 的失敗都會物化成錯誤結果——**呼叫失敗不會結束 turn**，模型
        看到錯誤訊息後自己決定怎麼辦。

        :param request: 同行程的呼叫輸入。
        :returns: 已物化的最終結果。
        """
        scope = request.agent
        try:
            arguments = snapshot_json(request.arguments)
        except NotJsonError as exc:
            return self._failure(INVALID_ARGS, f"參數不是無損 JSON：{exc}")

        execution = ToolExecution(
            call_id=request.call_id,
            name=request.name,
            arguments=arguments,
            root_call_id=request.root_call_id or request.call_id,
            agent=request.agent,
            parent=request.parent,
        )

        definition = self.get(request.name, scope)
        if definition is None:
            # 被 restrict 濾掉的工具跟不存在的工具**無法區分**——中間狀態會讓模型
            # 以為自己參數寫錯，反覆重試。
            result: ToolResult = self._failure(UNKNOWN_TOOL, f"沒有工具 '{request.name}'")
            self._notify(execution, result)
            return result

        result = await self._run(execution, definition, scope)
        result = await self._post(execution, definition, result, scope)
        result = self._finalize(execution, definition, result)
        self._notify(execution, result)
        return result

    async def _run(
        self, execution: ToolExecution, definition: ToolDefinition, scope: Any
    ) -> ToolResult:
        try:
            decision = await self.ctx.waterfall(
                "tools/pre-execute", execution, default=lambda: Allow(), scope=scope
            )
        except Exception as exc:
            return self._failure("PRE_EXECUTE_ERROR", str(exc))

        if isinstance(decision, Ask):
            decision = await self._ask(execution, decision)
        if isinstance(decision, Deny):
            return self._failure(DENIED, decision.reason)

        for guard in self._guards.all(scope):
            try:
                reason = guard(execution)
            except Exception as exc:
                return self._failure(DENIED, f"守衛丟錯：{exc}")
            if reason is not None:
                return self._failure(DENIED, reason)

        try:
            return await self.ctx.waterfall(
                "tools/execute",
                execution,
                default=lambda: self._dispatch(execution, definition),
                scope=scope,
            )
        except Exception as exc:
            return self._normalize(exc)

    async def _ask(self, execution: ToolExecution, ask: Ask) -> PreToolDecision:
        if not self.ctx.has("approval"):
            # 沒有 approval provider = 拒絕，不是放行。fail closed。
            return Deny("需要核可，但沒有可用的核可管道")
        granted = await self.ctx.approval.request(execution, ask.reason)
        return Allow() if granted else Deny("使用者拒絕了這次呼叫")

    async def _dispatch(
        self, execution: ToolExecution, definition: ToolDefinition
    ) -> ToolResult:
        try:
            validate_value(execution.arguments, definition.parameters)
        except ValidationError as exc:
            return self._failure(INVALID_ARGS, str(exc))

        run_ctx = ToolRunContext(execution)
        try:
            if definition.timeout_seconds is not None:
                value = await asyncio.wait_for(
                    definition.execute(execution.arguments, run_ctx),
                    timeout=definition.timeout_seconds,
                )
            else:
                value = await definition.execute(execution.arguments, run_ctx)
        except asyncio.TimeoutError:
            return self._failure(TIMEOUT, f"{definition.name} 超過 {definition.timeout_seconds} 秒")
        except asyncio.CancelledError:
            return self._failure(ABORTED, f"{definition.name} 被取消")
        except Exception as exc:
            return self._normalize(exc)

        return self._project(
            execution,
            definition,
            value,
            contexts=tuple(run_ctx.deferred_contexts),
            concludes=run_ctx.concludes_turn_requested,
        )

    def _project(
        self,
        execution: ToolExecution,
        definition: ToolDefinition,
        value: Any,
        *,
        contexts: tuple = (),
        concludes: bool = False,
    ) -> ToolResult:
        try:
            snapshot = snapshot_json(value)
            validate_value(snapshot, definition.output.schema)
        except (NotJsonError, ValidationError) as exc:
            return self._failure(INVALID_OUTPUT, f"{definition.name} 的輸出無效：{exc}")

        try:
            content = tuple(definition.output.render(execution.arguments, snapshot))
            meta = (
                definition.output.presentation_meta(execution.arguments, snapshot)
                if definition.output.presentation_meta is not None
                else None
            )
            if meta is not None:
                meta = snapshot_json(meta)
        except Exception as exc:
            return self._failure(INVALID_OUTPUT, f"{definition.name} 的投影丟錯：{exc}")

        return ToolSuccess(
            value=snapshot,
            content=content,
            meta=meta,
            additional_contexts=contexts,
            concludes_turn=concludes,
        )

    async def _post(
        self,
        execution: ToolExecution,
        definition: ToolDefinition,
        result: ToolResult,
        scope: Any,
    ) -> ToolResult:
        try:
            decision: PostToolDecision = await self.ctx.waterfall(
                "tools/post-execute",
                execution,
                result,
                default=lambda: Accept(),
                scope=scope,
            )
        except Exception as exc:
            return self._failure("POST_EXECUTE_ERROR", str(exc))

        if isinstance(decision, Block):
            return ToolFailure(
                code="BLOCKED",
                message="被 post-execute 政策擋下",
                content=tuple(decision.feedback),
                additional_contexts=tuple(decision.additional_contexts),
            )

        extra = tuple(decision.additional_contexts)
        if decision.has_value:
            if isinstance(result, ToolFailure):
                return result
            return self._project(
                execution,
                definition,
                decision.value,
                contexts=result.additional_contexts + extra,
                concludes=result.concludes_turn,
            )
        if decision.content is not None:
            content = tuple(decision.content)
            if isinstance(result, ToolSuccess):
                return ToolSuccess(
                    value=result.value,
                    content=content,
                    meta=result.meta,
                    additional_contexts=result.additional_contexts + extra,
                    concludes_turn=result.concludes_turn,
                )
            return ToolFailure(
                code=result.code,
                message=result.message,
                content=content,
                meta=result.meta,
                additional_contexts=result.additional_contexts + extra,
            )
        if not extra:
            return result
        if isinstance(result, ToolSuccess):
            return ToolSuccess(
                value=result.value,
                content=result.content,
                meta=result.meta,
                additional_contexts=result.additional_contexts + extra,
                concludes_turn=result.concludes_turn,
            )
        return ToolFailure(
            code=result.code,
            message=result.message,
            content=result.content,
            meta=result.meta,
            additional_contexts=result.additional_contexts + extra,
        )

    def _finalize(
        self, execution: ToolExecution, definition: ToolDefinition, result: ToolResult
    ) -> ToolResult:
        if definition.finalize_content is None:
            return result
        try:
            replacement = definition.finalize_content(execution, result)
        except Exception:
            # 契約說它必須是全函數且不可拋錯；違約時保留原內容而不是讓整條管線倒。
            logger.exception("%s 的 finalize_content 丟錯，保留原內容", definition.name)
            return result
        if replacement is None:
            return result
        content = tuple(replacement)
        if isinstance(result, ToolSuccess):
            return ToolSuccess(
                value=result.value,
                content=content,
                meta=result.meta,
                additional_contexts=result.additional_contexts,
                concludes_turn=result.concludes_turn,
            )
        return ToolFailure(
            code=result.code,
            message=result.message,
            content=content,
            meta=result.meta,
            additional_contexts=result.additional_contexts,
        )

    def _notify(self, execution: ToolExecution, result: ToolResult) -> None:
        self.ctx.emit("tools/result", execution, result, scope=execution.agent)

    # ── 呈現 ────────────────────────────────────────────────────────────

    def present_call(
        self, name: str, arguments: Any, scope: ScopeKey | None = None
    ) -> ToolCallView | None:
        """畫出「進行中」的卡片。純函數，失敗時退回 ``None``。

        :param name: 工具名稱。
        :param arguments: 已解析的參數。
        :param scope: 查詢者的 scope。
        :returns: 呈現意圖，或 ``None`` 表示用預設卡片。
        """
        return self._present(name, scope, lambda d: d.present_call and d.present_call(arguments))

    def present_result(
        self,
        name: str,
        arguments: Any,
        projection: ToolResultProjection,
        scope: ScopeKey | None = None,
    ) -> ToolResultView | None:
        """畫出「完成」的卡片。純函數，失敗時退回 ``None``。

        只收 :class:`ToolResultProjection`——**即時與重播走完全相同的輸入**，所以
        「即時正常、重播壞掉」這種錯誤寫不出來。

        :param name: 工具名稱。
        :param arguments: 已解析的參數。
        :param projection: 結果的持久部分（content / is_error / meta）。
        :param scope: 查詢者的 scope。
        :returns: 呈現意圖，或 ``None``。
        """
        return self._present(
            name,
            scope,
            lambda d: d.present_result and d.present_result(arguments, projection),
        )

    def _present(self, name: str, scope: Any, project):
        definition = self.get(name, scope)
        if definition is None:
            return None
        try:
            return project(definition) or None
        except Exception:
            logger.exception("%s 的呈現器丟錯，退回預設卡片", name)
            return None

    # ── 錯誤物化 ────────────────────────────────────────────────────────

    @staticmethod
    def _failure(code: str, message: str) -> ToolFailure:
        return ToolFailure(code=code, message=message, content=text_content(message))

    @classmethod
    def _normalize(cls, exc: BaseException) -> ToolFailure:
        if isinstance(exc, ToolError):
            return cls._failure(exc.code, exc.message)
        return cls._failure("TOOL_ERROR", f"{type(exc).__name__}: {exc}")


def define_tool(
    *,
    name: str,
    description: str,
    parameters: dict[str, Any],
    output_schema: dict[str, Any],
    execute,
    render=None,
    presentation_meta=None,
    timeout_seconds: float | None = None,
    is_concurrency_safe=None,
    finalize_content=None,
    present_call=None,
    present_result=None,
) -> ToolDefinition:
    """建一個 :class:`ToolDefinition`（省去手寫 :class:`ToolOutput` 的樣板）。

    :param name: 模型看到的名稱。
    :param description: 模型看到的說明。
    :param parameters: 參數的 JSON Schema，物件根。
    :param output_schema: 正規輸出值的 JSON Schema。
    :param execute: ``(args, run_ctx) -> 正規值``。
    :param render: ``(args, value) -> 內容區塊``；省略則把值轉成字串。
    :param presentation_meta: ``(args, value) -> meta``，呈現時要用但模型不看的資料。
    :param timeout_seconds: 合作式逾時預算。
    :param is_concurrency_safe: 純同步的重疊分類器。
    :param finalize_content: 最後一哩的同步內容轉換。
    :param present_call: 進行中的卡片（純函數）。
    :param present_result: 完成的卡片（純函數）。
    :returns: 建好的定義。
    """

    def default_render(_args: Any, value: Any) -> tuple[ContentBlock, ...]:
        return text_content(value if isinstance(value, str) else repr(value))

    return ToolDefinition(
        name=name,
        description=description,
        parameters=parameters,
        output=ToolOutput(
            schema=output_schema,
            render=render or default_render,
            presentation_meta=presentation_meta,
        ),
        execute=execute,
        timeout_seconds=timeout_seconds,
        is_concurrency_safe=is_concurrency_safe,
        finalize_content=finalize_content,
        present_call=present_call,
        present_result=present_result,
    )


__all__ = [
    "ToolRegistry",
    "ToolResultProjection",
    "define_tool",
    "text_content",
]
