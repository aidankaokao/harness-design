"""[Service Provider] 在同一個行程裡開一個子 agent。

它建的是**一個正常的 agent**：自己的 session、自己的 scoped context、走同一個
turn/step 迴圈。所以持久化、重播、匯出、權限政策全都免費適用——不必為子 agent 再造
一套。

⚠️ 三件必須做對的事，每一件都有具體的災難：

1. **子 agent 不能看到 `subagent` 工具** —— 否則它會再派一個，然後那個再派一個。
   靠 ``restrict`` 在 scope 上拿掉，而且**不管 spec 怎麼寫都拿掉**。
2. **建了就要拆** —— 不拆的話每次委派都留一個活的 agent 在記憶體裡，連同它的 scoped
   註冊。用 ``finally``，不是「跑完再拆」。
3. **父被取消時子要跟著死** —— 不然使用者按了停止，子 agent 還在背景燒錢。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from ...core.agent import AgentOptions, CancelCause, CreateAgentOptions
from ...core.context import Context, plugin
from ...core.ids import SessionId
from ...core.message import text_message
from ...core.prompt import section
from ...core.scope import restriction
from ...core.session.types import TITLE
from .types import (
    MAX_DELEGATION_DEPTH,
    MAX_RESULT_CHARS,
    SubagentError,
    SubagentResult,
    SubagentRunner,
    SubagentSpec,
)

logger = logging.getLogger(__name__)

SUBAGENT_TOOL = "subagent"
INSTRUCTIONS_ORDER = 450


@dataclass(frozen=True, slots=True)
class InProcessConfig:
    """行程內執行者的設定。"""

    max_depth: int = MAX_DELEGATION_DEPTH
    max_result_chars: int = MAX_RESULT_CHARS


class InProcessRunner(SubagentRunner):
    """在同一個行程裡開一個乾淨的 agent 去做事。"""

    def __init__(self, ctx: Context, settings: InProcessConfig) -> None:
        self._ctx = ctx
        self._settings = settings
        self._counter = 0

    async def run(self, spec: SubagentSpec, task: str, *, parent: Any) -> SubagentResult:
        depth = _depth_of(parent) + 1
        if depth > self._settings.max_depth:
            raise SubagentError(
                f"委派深度 {depth} 超過上限 {self._settings.max_depth}——"
                "子 agent 不能再派子 agent"
            )
        if not task.strip():
            raise SubagentError("任務描述是空的")

        self._counter += 1
        parent_id = getattr(parent, "id", "root")
        child_id = SessionId(f"{parent_id}~sub-{self._counter}")

        child = await self._ctx.agents.create(
            CreateAgentOptions(
                id=child_id,
                options=_options_for(spec, parent),
                cwd=_cwd_of(parent),
                setup=_setup(spec),
                parent_session=SessionId(str(parent_id)),
                delegation_depth=depth,
            )
        )
        child.session.append(
            TITLE, {"title": f"子任務 {task.strip()[:20]}", "source": "subagent"}
        )
        try:
            child.followup(text_message(task, id=f"{child_id}-task"))
            await child.when_idle()
            return self._collect(child, spec)
        except asyncio.CancelledError:
            # 父被取消了。子必須跟著死，不然使用者按了停止它還在背景燒錢。
            child.cancel(CancelCause(kind="parent"))
            raise
        finally:
            await self._ctx.agents.dispose(child_id)

    def _collect(self, child: Any, spec: SubagentSpec) -> SubagentResult:
        events = child.session.events
        reason = "completed"
        for event in reversed(events):
            if event.type == "turn/end" and isinstance(event.data, dict):
                reason = str(event.data.get("reason", "completed"))
                break
        text = _final_text(events)[: self._settings.max_result_chars]
        calls = sum(1 for event in events if event.type == "tool/call")
        if not text and reason == "completed":
            # 跑完了卻什麼都沒說，對呼叫端來說跟失敗沒有兩樣——講出來，不要回空字串。
            reason = "沒有產出任何結論"
        return SubagentResult(
            text=text,
            session_id=str(child.session.id),
            ok=bool(text) and reason == "completed",
            reason=reason,
            tool_calls=calls,
            metadata={"spec": spec.name},
        )


def _setup(spec: SubagentSpec):
    """組出子 agent 的 scoped 世界。"""

    def setup(ctx: Context) -> None:
        # ⚠️ **不管 spec 怎麼寫，subagent 一定拿掉。** 白名單模式下順便限制成 allow，
        # 沒給白名單就只拿掉 subagent 一個。
        if spec.allow:
            allowed = frozenset(spec.allow) - {SUBAGENT_TOOL}
            ctx.tools.restrict(restriction(allow=allowed), ctx.scope)
        else:
            ctx.tools.restrict(restriction(deny=(SUBAGENT_TOOL,)), ctx.scope)
        if spec.instructions.strip():
            ctx.system_prompt.section(
                section(f"subagent:{spec.name}", INSTRUCTIONS_ORDER, spec.instructions),
                ctx.scope,
            )

    return setup


def _options_for(spec: SubagentSpec, parent: Any) -> AgentOptions:
    inherited = getattr(parent, "options", None)
    return AgentOptions(
        provider=spec.provider or getattr(inherited, "provider", ""),
        model=spec.model or getattr(inherited, "model", ""),
        max_tokens=getattr(inherited, "max_tokens", None),
        temperature=getattr(inherited, "temperature", None),
    )


def _cwd_of(parent: Any) -> str | None:
    header = getattr(getattr(parent, "session", None), "header", None)
    return getattr(header, "cwd", None)


def _depth_of(parent: Any) -> int:
    header = getattr(getattr(parent, "session", None), "header", None)
    return int(getattr(header, "delegation_depth", 0) or 0)


def _final_text(events) -> str:
    """子 agent 最後說的那段話。

    只取最後一則——中間那些是它做事的過程，而委派的整個重點就是**不要把過程帶回來**。
    """
    for event in reversed(events):
        if event.type != "assistant/message" or not isinstance(event.data, dict):
            continue
        message = event.data.get("message")
        if not isinstance(message, dict):
            continue
        text = "".join(
            str(block.get("text", ""))
            for block in message.get("content", [])
            if isinstance(block, dict) and block.get("type") == "text"
        ).strip()
        if text:
            return text
    return ""


@plugin("subagents", "agents", "tools", "system_prompt")
def in_process_subagent_plugin(ctx: Context, config: Any = None) -> None:
    """把行程內執行者接到 ``ctx.subagents``。

    :param ctx: 這個插件的 context。
    :param config: :class:`InProcessConfig`。
    """
    settings = config if isinstance(config, InProcessConfig) else _coerce(config)
    ctx.subagents.set_runner(InProcessRunner(ctx, settings))


def _coerce(config: Any) -> InProcessConfig:
    settings = config or {}
    return InProcessConfig(
        max_depth=int(settings.get("max_depth", MAX_DELEGATION_DEPTH)),
        max_result_chars=int(settings.get("max_result_chars", MAX_RESULT_CHARS)),
    )


__all__ = [
    "INSTRUCTIONS_ORDER",
    "SUBAGENT_TOOL",
    "InProcessConfig",
    "InProcessRunner",
    "in_process_subagent_plugin",
]
