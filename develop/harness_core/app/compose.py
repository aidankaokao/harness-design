"""把插件組成一個能跑的 agent。

這就是 dsh 的 ``cordis.yml`` 在做的事，只是用 Python 寫。**順序不影響結果**——每個
插件宣告自己需要哪些服務，``ctx.start()`` 反覆掛載到收斂為止；有依賴永遠滿足不了就
大聲失敗。

等需要「使用者可以自己改組合」時，這個函式會演化成 YAML loader。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from harness_core.core.agent import AgentOptions, AgentRegistry, CreateAgentOptions
from harness_core.core.context import Context, plugin
from harness_core.core.ids import SessionId
from harness_core.core.loop import AgentLoop
from harness_core.core.prompt import SystemPrompt
from harness_core.core.session import SessionStore, ends_outside_turn
from harness_core.core.tools import ToolRegistry
from harness_core.plugins.assistant import Assistant
from harness_core.plugins.auto_title import AutoTitle, AutoTitleConfig
from harness_core.plugins.compaction import CompactionConfig, compaction_plugin
from harness_core.plugins.datasources import DataSources
from harness_core.plugins.llm_routes import LlmRoutes
from harness_core.plugins.permission import PermissionConfig, permission_plugin
from harness_core.plugins.persona import persona_plugin
from harness_core.plugins.project_instructions import (
    ProjectInstructionsConfig,
    project_instructions_plugin,
)
from harness_core.plugins.secret_redaction import RedactionConfig, secret_redaction_plugin
from harness_core.plugins.time_context import time_context_plugin
from harness_core.plugins.tool_result_pruning import (
    PruningConfig,
    tool_result_pruning_plugin,
)
from harness_core.plugins.workspace_context import workspace_context_plugin
from harness_core.plugins.todo import todo_plugin
from harness_core.plugins.unattended import UnattendedConfig, unattended_plugin
from harness_core.seams.approval.cli import approval_cli_plugin
from harness_core.seams.approval.web import approval_web_plugin
from harness_core.seams.fs.local import fs_local_plugin
from harness_core.seams.fs.tool import fs_tools_plugin
from harness_core.seams.compaction.llm import LlmCompactionConfig, llm_compaction_plugin
from harness_core.seams.datasource.registry import DataSourceRegistry
from harness_core.seams.datasource.sqlite import SqliteSourceConfig, sqlite_source_plugin
from harness_core.seams.datasource.tool import datasource_tools_plugin
from harness_core.seams.llm import LlmRegistry
from harness_core.seams.notify.outbox import OutboxConfig, outbox_plugin
from harness_core.seams.notify.registry import NotifyRegistry
from harness_core.seams.notify.tool import notify_tool_plugin
from harness_core.seams.persistence.sqlite import (
    DEFAULT_STATE_DIR,
    PersistenceConfig,
    SqlitePersistence,
)
from harness_core.seams.persistence.types import PersistenceError  # noqa: F401
from harness_core.seams.sandbox.types import Confinement, SandboxError, home_secrets
from harness_core.seams.scheduler.interval import IntervalScheduler
from harness_core.seams.secrets.file import FileVault, VaultConfig
from harness_core.seams.secrets.types import SecretError
from harness_core.seams.settings.json_file import JsonSettings, SettingsConfig
from harness_core.seams.skill.filesystem import FileSkillsConfig, file_skills_plugin
from harness_core.seams.skill.registry import SkillRegistry
from harness_core.seams.skill.tool import skill_tool_plugin
from harness_core.seams.subagent.in_process import in_process_subagent_plugin
from harness_core.seams.subagent.registry import SubagentRegistry
from harness_core.seams.subagent.tool import subagent_tool_plugin
from harness_core.seams.subagent.types import SubagentSpec
from harness_core.seams.shell.local import sandboxed_shell_plugin, shell_local_plugin
from harness_core.seams.shell.tool import shell_tools_plugin
from harness_core.seams.web.http import HttpFetchConfig, http_fetch_plugin
from harness_core.seams.web.search import SearchConfig, brave_search_plugin
from harness_core.seams.web.tool import web_fetch_tool_plugin, web_search_tool_plugin
from harness_core.seams.world import world_plugin

from .config import AppConfig

logger = logging.getLogger(__name__)

BUILTIN_SKILLS = Path(
    os.environ.get("HARNESS_BUILTIN_SKILLS")
    or Path(__file__).resolve().parent.parent / "skills"
)
"""跟著程式出貨的 skill。

⚠️ 打包之後位置會變（PyInstaller 把資料檔解到別的地方，而且**不能放在
`harness_core/` 底下**——那會把真正的套件遮掉）。所以位置可以用環境變數指定，
**打包的細節不滲進這個模組**。"""


async def compose(config: AppConfig) -> Context:
    """組出一個完整的 harness。

    :param config: 部署設定。
    :returns: 已啟動的根 context。
    :raises PluginError: 有插件的依賴永遠無法滿足。
    """
    ctx = Context()
    state_dir = config.state_dir

    # ── core spine ──
    ctx.use(SessionStore)
    ctx.use(SystemPrompt)
    ctx.use(ToolRegistry)
    ctx.use(AgentRegistry)
    ctx.use(AgentLoop)

    # ── 接縫 ──
    # ExecutionWorld 先發布：fs 與 shell **都從它讀**工作區，所以它們不可能不一致。
    ctx.use(world_plugin, {"workspace_root": config.workspace, "kind": "local"})
    ctx.use(LlmRegistry)
    # **路由不再來自環境變數，來自使用者在介面上註冊的設定。** 憑證只存參照，值在
    # ctx.secrets（env 模式則根本不存）。見 docs/llm-routes-design.md。
    ctx.use(FileVault, VaultConfig(state_dir=state_dir))
    ctx.use(JsonSettings, SettingsConfig(state_dir=state_dir))
    ctx.use(LlmRoutes)
    # 介面上那個助手的自由問答。**沒有工具、沒有 session**——一個能回答「怎麼刪除對話」
    # 的東西，不需要能刪除對話。見 plugins/assistant.py。
    ctx.use(Assistant)
    # 持久層是可選的：沒有它 harness 照常跑，只是關掉就沒了。跟核可接縫相反——
    # 那個缺席要 fail closed，這個缺席只是少一個能力。
    if config.persistence:
        ctx.use(
            SqlitePersistence,
            PersistenceConfig(url=config.database_url, state_dir=config.state_dir),
        )
    # 結構化資料：模型只能透過 data_query 問問題，不能用 read 把資料庫整個讀走。
    ctx.use(DataSourceRegistry)
    # 使用者在設定頁加的來源。**跟 LLM 路由同一條路**：設定 → 註冊表，改了就重掛。
    ctx.use(DataSources)
    # 啟動參數帶進來的（`HARNESS_DATASOURCE`）。留著是因為排程與 CLI 用得到，而且
    # 測試不必先寫一份設定檔。⚠️ 兩邊撞名時**這一邊會掛不上去並喊一聲**——不是安靜
    # 覆蓋，因為「我明明設定了卻是另一個資料庫」是最難查的那種問題。
    for name, source in config.datasources.items():
        ctx.use(
            sqlite_source_plugin,
            SqliteSourceConfig(
                name=name,
                path=source.path,
                description=source.description,
                notes=dict(source.notes),
            ),
        )
    # Skill：只有 name 與 description 進 system prompt，正文要模型自己載入。
    # **預設全部關閉**——正文會進 prompt，等於「誰能寫 SKILL.md 誰就能下指令」。
    ctx.use(SkillRegistry)
    ctx.use(
        file_skills_plugin,
        FileSkillsConfig(root=BUILTIN_SKILLS, source="builtin", rank=600),
    )
    ctx.use(
        file_skills_plugin,
        # 使用者安裝的放 state/，**不是 workspace**——workspace 是 agent 寫得到的地方。
        FileSkillsConfig(
            root=(state_dir or DEFAULT_STATE_DIR) / "skills", source="user", rank=400
        ),
    )
    # 子 agent：把「過程很吵、結論很短」的任務丟到乾淨的 context 去做。
    ctx.use(SubagentRegistry)
    if config.subagents:
        ctx.use(in_process_subagent_plugin)
        for spec in config.subagents:
            ctx.use(_subagent_spec_plugin, spec)
    # 通知：無人值守的 turn 沒有人在看畫面，這是它唯一的輸出裝置。
    # 見 docs/scheduled-report-design.md §1。
    ctx.use(NotifyRegistry)
    if config.outbox:
        ctx.use(
            outbox_plugin,
            OutboxConfig(
                name="outbox",
                directory=(state_dir or DEFAULT_STATE_DIR) / "outbox",
                description="寫進本機收件匣（開發用，不會真的寄出去）",
            ),
        )
    # 網路：抓網頁隨時能做，搜尋**預設鎖住**（要明確打開，而且要有 key）。
    # 沒掛 provider 就是沒有那個能力——工具根本不存在，不是存在但每次都失敗。
    # 掛一個註定失敗的工具，模型只會一直重試，不會推論出「這台機器沒有搜尋能力」。
    search = (
        config.web
        and config.web_search
        and bool(os.environ.get(config.web_search_key_env))
    )
    if config.web:
        ctx.use(http_fetch_plugin, HttpFetchConfig())
        if search:
            ctx.use(brave_search_plugin, SearchConfig(api_key_env=config.web_search_key_env))
    ctx.use(fs_local_plugin)
    # 沙箱：`bash` 跑出去的子行程被關起來（只有工作區可寫、預設斷網、憑證位置擋讀）。
    # ⚠️ 選 provider 是**組合期**的決定；接縫本身不知道有哪些平台。
    sandbox = _sandbox_plugin(config)
    if sandbox is not None:
        ctx.use(sandbox)
    # 憑證不進子行程的環境——模型跑一次 `env` 就會把 key 讀進 tool result，
    # 而 tool result 會進 session log、進之後每一次請求。
    # 名單是**每次執行才問**的：路由由使用者在執行期註冊，掛載當下還不知道有哪些。
    shell_settings = {
        "hidden_env_source": lambda: _credential_env_names(ctx),
        "confinement": _confinement(config, state_dir),
    }
    # ⚠️ 有沙箱時用**宣告依賴**的那一個插件，不是在 shell 裡 ctx.has 一下：
    # `ctx.use()` 的順序不該影響結果，而 has 的答案取決於誰先掛。
    ctx.use(sandboxed_shell_plugin if sandbox else shell_local_plugin, shell_settings)
    # 同一個接縫的兩個 provider：終端機問 y/n，網頁跳 dialog。工具管線、權限政策、
    # agent 迴圈**一行都不用改**——它們只知道 ctx.approval.request()。
    if config.approval == "web":
        ctx.use(approval_web_plugin)
    else:
        ctx.use(approval_cli_plugin, {"auto": config.auto_approve})

    # ── Consumer（模型看得到的工具）──
    ctx.use(fs_tools_plugin)
    ctx.use(shell_tools_plugin)
    # ⚠️ notify **預設不進全域工具集**——排程 job 白名單它才會在那個 scope 拿到。
    if config.notify_tool:
        ctx.use(notify_tool_plugin)
    ctx.use(datasource_tools_plugin)
    if config.web:
        ctx.use(web_fetch_tool_plugin)
        # ⚠️ 掛了但 provider 不在的話，``ctx.start()`` 會**大聲失敗**（依賴永遠滿足
        # 不了）。而 ``use()`` 是延遲掛載的，這一刻還不能用 ``ctx.has`` 問——條件只能
        # 跟上面那個 provider 用同一個。
        if search:
            ctx.use(web_search_tool_plugin)
    ctx.use(skill_tool_plugin)
    ctx.use(subagent_tool_plugin)
    # 三步以上的任務會失焦。事件型別一開始就註冊了，工具現在才補上。
    ctx.use(todo_plugin)

    # ── 政策與貢獻者 ──
    ctx.use(persona_plugin, {"persona": config.persona})
    # 模型不知道工作區的根在哪，就會照字面把使用者說的 `workspace/x.py` 讀成
    # `<workspace>/workspace/x.py`，然後把「檔案不存在」當成檔案真的不見了。
    ctx.use(workspace_context_plugin)
    # 專案自己的規則（AGENTS.md）跟著工作區走，不跟著部署設定走。
    # ⚠️ 它是**內容**不是模板——裡面的 {{x}} 會被拆開，否則 assemble 會整個失敗。
    ctx.use(
        project_instructions_plugin,
        ProjectInstructionsConfig(enabled=config.project_instructions),
    )
    # 模型不知道今天幾號——不講的話它會拿訓練時期的年份去查資料，然後回報「查無資料」。
    ctx.use(time_context_plugin)
    # 第一輪結束後自動命名。不走 agent 迴圈——見 plugins/auto_title.py。
    ctx.use(AutoTitle, AutoTitleConfig(enabled=config.auto_title))
    ctx.use(permission_plugin, PermissionConfig(mode=config.permission_mode))
    # 壓縮：接縫管「怎麼摘」，插件管「什麼時候摘、摘哪一段」。
    # ⚠️ 它靠路由宣告的脈絡長度決定門檻——設定頁的「進階能力」終於有消費端了。
    if config.compaction:
        ctx.use(llm_compaction_plugin, LlmCompactionConfig())
        ctx.use(compaction_plugin, CompactionConfig(ratio=config.compaction_ratio))
        # 一個 turn 裡就爆掉 context 的情況，turn 級壓縮碰不到（它只切完整的 turn）。
        # 這一個在 step 邊界修剪**正在跑的這個 turn**裡比較舊的工具結果。
        ctx.use(
            tool_result_pruning_plugin, PruningConfig(ratio=config.compaction_ratio)
        )
    # 排程：只有真的排了 job 才掛。沒有 job 的排程器是一條永遠不會醒來的 task。
    if config.jobs:
        ctx.use(IntervalScheduler)
        ctx.use(unattended_plugin, UnattendedConfig(cwd=str(config.workspace)))
        for job in config.jobs:
            ctx.use(_job_plugin, job)
    # 第二層：擋不住的路徑是「agent 讀了專案裡的 .env」——那是完全合法的檔案讀取。
    # 值來源同樣是動態的，而且涵蓋 vault 模式——那些值根本不在環境變數裡。
    ctx.use(
        secret_redaction_plugin,
        RedactionConfig(value_source=lambda: _credential_values(ctx)),
    )

    await ctx.start()
    # ⚠️ 沙箱**一定要自我測試**：規則寫錯的時候 macOS 是讓行程直接 SIGABRT，每一個
    # bash 都會神秘地失敗，而錯誤訊息不會提到沙箱。寧可現在大聲失敗。
    if ctx.has("sandbox"):
        await ctx.sandbox.self_test(_confinement(config, state_dir))
    # skill 來源是插件註冊的，所以掃描只能在全部掛完之後——見 SkillRegistry 的註解。
    if ctx.has("skills"):
        await ctx.skills.refresh()
    return ctx


def _sandbox_plugin(config: AppConfig):
    """挑一個這個平台跑得動的沙箱 provider。

    :param config: 部署設定。
    :returns: 要掛的插件；不掛就是 ``None``。
    :raises SandboxError: ``sandbox="required"`` 但這個平台沒有支援。**大聲失敗**
        ——「以為有沙箱其實沒有」比「知道沒有」危險得多。
    """
    mode = (config.sandbox or "auto").lower()
    if mode == "off":
        return None
    if mode not in ("auto", "required"):
        raise ValueError(f"sandbox 只能是 off / auto / required，收到 '{config.sandbox}'")

    from harness_core.seams.sandbox import bubblewrap, seatbelt

    if seatbelt.available():
        return seatbelt.seatbelt_sandbox_plugin
    if bubblewrap.available():
        return bubblewrap.bubblewrap_sandbox_plugin
    if mode == "required":
        raise SandboxError(
            "設定要求沙箱，但這台機器上沒有可用的實作"
            "（macOS 要 sandbox-exec、Linux 要 bwrap）。"
            "要在沒有沙箱的情況下跑，請明確設 sandbox='off'。"
        )
    logger.warning(
        "這個平台沒有可用的沙箱實作，`bash` 只有工作區邊界與憑證過濾這兩層防護。"
    )
    return None


def _confinement(config: AppConfig, state_dir: Any) -> Confinement:
    """沙箱允許什麼。

    ⚠️ ``state_dir`` 一定要擋讀取：裡面有 `sessions.db`、憑證保管庫與金鑰檔。
    工作區邊界擋得住 `read` 工具，擋不住 `bash` 裡的 `cat`——那正是沙箱要補的洞。
    """
    from harness_core.seams.persistence.sqlite import DEFAULT_STATE_DIR

    root = Path(state_dir or DEFAULT_STATE_DIR)
    return Confinement(
        writable=(config.workspace, *config.sandbox_writable),
        deny_read=(root, *home_secrets()),
        network=config.sandbox_network,
        tmpdir=_sandbox_tmpdir(config.workspace),
    )


def _sandbox_tmpdir(workspace: Path) -> Path:
    """沙箱裡的子行程專用的暫存目錄。

    名字由工作區路徑推導（**不是隨機的**）：一個工作區固定一個，重跑幾次都是同一個，
    不會每次啟動就在系統暫存區留一個新的空目錄。
    """
    import hashlib
    import tempfile

    stamp = hashlib.sha256(str(workspace.resolve()).encode()).hexdigest()[:12]
    path = Path(tempfile.gettempdir()) / f"harness-sandbox-{stamp}"
    path.mkdir(parents=True, exist_ok=True)
    return path


@plugin("subagents")
def _subagent_spec_plugin(ctx: Context, spec: Any = None) -> None:
    """註冊一種子 agent。理由同 :func:`_job_plugin`——等 ``ctx.subagents`` 就緒。"""
    ctx.subagents.register(spec)


@plugin("scheduler")
def _job_plugin(ctx: Context, job: Any = None) -> None:
    """把一個 job 排進排程器。

    做成插件而不是在 :func:`compose` 裡直接呼叫，是為了讓它等 ``ctx.scheduler`` 就緒
    ——``ctx.start()`` 反覆掛載到收斂，所以 ``ctx.use`` 的順序不影響結果。
    """
    ctx.scheduler.register(job)


def _credential_env_names(ctx: Context) -> list[str]:
    """目前有哪些路由把憑證放在環境變數裡。"""
    if not ctx.has("settings"):
        return []
    return [
        route.credential.name
        for route in ctx.settings.routes()
        if route.credential.kind == "env" and route.credential.name
    ]


def _credential_values(ctx: Context) -> list[str]:
    """目前設定用到的憑證**值**，給值遮蔽用。

    只解析**已設定的參照**，不是把保管庫倒出來——:class:`SecretVault` 刻意沒有列舉
    介面。解不出來的（環境變數沒設、項目被刪）直接跳過：遮蔽是盡力而為的第二層防護，
    不該因為一個壞掉的參照就讓整個工具呼叫失敗。
    """
    if not (ctx.has("settings") and ctx.has("secrets")):
        return []
    values: list[str] = []
    for route in ctx.settings.routes():
        if route.credential.kind == "none":
            continue
        try:
            value = ctx.secrets.resolve(route.credential)
        except SecretError:
            continue
        if value:
            values.append(value)
    return values


def agent_options(ctx: Context, config: AppConfig) -> AgentOptions:
    """要用哪個路由與模型。

    **以設定裡「使用中」的路由為準**，`AppConfig` 只是還沒設定任何路由時的退路。使用者
    在介面上換了路由，下一個 agent 就會用新的——不必重啟。
    """
    active = ctx.settings.active() if ctx.has("settings") else None
    return AgentOptions(
        provider=active.name if active else config.provider,
        model=active.model if active else config.model,
        max_tokens=config.max_tokens,
        temperature=config.temperature,
    )


async def create_agent(
    ctx: Context,
    config: AppConfig,
    session_id: str = "main",
    *,
    options: AgentOptions | None = None,
):
    """在已組好的 context 上建立一個 agent。

    :param ctx: :func:`compose` 回傳的 context。
    :param config: 部署設定。
    :param session_id: 共用的 agent/session 身分。
    :param options: 明確指定路由與模型，蓋過設定裡「使用中」的那個。給程式化的呼叫端
        用（測試、之後的 subagent）——互動使用一律讓設定決定。
    :returns: 已發布的 agent。
    """
    return await ctx.agents.create(
        CreateAgentOptions(
            id=SessionId(session_id),
            options=options or agent_options(ctx, config),
            cwd=str(config.workspace),
        )
    )


async def resume_agent(ctx: Context, config: AppConfig, session_id: str):
    """把一個存過的 session 叫回記憶體，並綁上一個 agent。

    :param ctx: :func:`compose` 回傳的 context。
    :param config: 部署設定。
    :param session_id: 要復原的 session。
    :returns: 已發布的 agent；沒有持久層或找不到這個 session 時為 ``None``。
    """
    if not ctx.has("persistence"):
        return None
    store = ctx.persistence
    try:
        header, stored = await store.load(SessionId(session_id))
    except PersistenceError:
        return None

    session = ctx.sessions.restore(header, stored)

    # ⚠️ 陷阱一：``Session.__init__`` 收到種子時會補一筆 ``session/end-seed``，而那次
    # append 發生在發布器掛上**之前**——它不會發 ``session/event``，也就不會被寫進去。
    # 不在這裡補寫的話 log 就缺號，下一次復原時 ``_verify_seed`` 會拒絕整個 session。
    # 這個 bug 測試時正常，**隔一次重啟才爆**。
    extra = session.events[len(stored) :]
    if extra:
        store.append(header, extra)

    # 崩潰時停在 turn 中間的話，替它補上收尾。`interrupted` 這個原因碼就是為此存在。
    if not ends_outside_turn(session.events):
        session.append(
            "turn/end", {"turn": _last_turn(session), "reason": "interrupted"}
        )

    await store.flush(session.id)

    return await ctx.agents.create(
        CreateAgentOptions(
            id=SessionId(session_id),
            resume=True,
            options=agent_options(ctx, config),
            cwd=header.cwd or str(config.workspace),
        )
    )


def _last_turn(session: Any) -> int:
    for event in reversed(session.events):
        if event.type == "turn/start":
            return int(event.data.get("turn", 1))
    return 1


__all__ = ["agent_options", "compose", "create_agent", "resume_agent"]
