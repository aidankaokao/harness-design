"""部署設定。

用純 dataclass 而不是 pydantic-settings，因為設定在 v0 是**組裝的一部分**（見
:mod:`harness_core.app.compose`）。等需要「使用者可以自己改組合」時，這裡會演化成
YAML loader。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
}
"""常見雲端路由的預設端點。本機服務（vLLM / Ollama）自己填 base_url。"""

DEFAULT_KEY_ENVS = {
    "openai": "OPENAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}


@dataclass(frozen=True, slots=True)
class RouteSettings:
    """一個 LLM 路由的設定。"""

    base_url: str
    api_key_env: str | None = None
    """憑證的**參照**，不是值——每次請求才解析，換掉的 key 下一次請求就生效。"""
    parallel_tool_calls: bool = False
    structured_output: bool = False
    reasoning_effort: bool = False
    vision: bool = False
    context_window: int | None = None


@dataclass(frozen=True, slots=True)
class DataSourceSettings:
    """一個結構化資料來源的設定。

    ⚠️ **路徑要在工作區外面**——放進去 agent 用 `read` 就把整個資料庫讀走了，
    `ctx.datasource` 這層受控查詢就白做。掛載時會檢查並拒絕。
    """

    path: Path
    description: str = ""
    notes: dict[str, str] = field(default_factory=dict)
    """``{表名 或 表.欄位: 業務註解}``。之後這份會搬進 skills 包的語意層。"""


def _default_subagents() -> tuple[Any, ...]:
    """預設只有一種：通用的「翻資料找答案」。

    種類**刻意只給一個**。多種類的價值要等 skills 包能自己貢獻種類時才出得來，
    現在憑空定義三種只是在猜使用者的工作長什麼樣。
    """
    from ..seams.subagent.types import SubagentSpec

    return (
        SubagentSpec(
            name="explore",
            description=(
                "翻檔案或資料找出某件事，只回結論。適合「這個字在哪裡用到」"
                "「這批檔案裡有沒有 X」這種——過程很吵、答案很短的任務。"
            ),
            instructions=(
                "你被派來做一件明確的事。用工具查清楚，然後**只回結論**：\n"
                "- 直接講答案，不要複述過程\n"
                "- 附上證據（檔名、行號、數字）\n"
                "- 查不到就說查不到，並說你找過哪裡\n"
                "不要問問題——沒有人會回答你。"
            ),
            allow=("read", "list", "grep", "data_describe", "data_query"),
        ),
    )


@dataclass(frozen=True, slots=True)
class AppConfig:
    """跑一個 agent 需要的一切。"""

    workspace: Path
    provider: str = "openai"
    model: str = "gpt-4o"
    """**請依你實際能用的模型覆寫**（環境變數 ``HARNESS_MODEL``）。"""
    routes: dict[str, RouteSettings] = field(default_factory=dict)
    max_tokens: int | None = None
    temperature: float | None = None
    permission_mode: str = "ask"
    """``ask`` / ``allow`` / ``read-only``。"""
    auto_approve: bool = False
    """非互動模式用。**不要當成部署預設**。"""
    approval: str = "cli"
    """核可的問法：``cli``（終端機 y/n/a）或 ``web``（瀏覽器 dialog）。"""
    persona: str | None = None
    auto_title: bool = True
    """第一輪結束後自動替對話命名。關掉就一直是 `web-1` 那種 id。"""
    persistence: bool = True
    """關掉就是「跑完即忘」——測試與一次性任務用。"""
    state_dir: Path | None = None
    """狀態目錄；省略用 ``~/.harness/state``。

    ⚠️ **不能指到工作區裡面**——agent 讀得到工作區的任何檔案，包含 session 資料庫。
    provider 啟動時會檢查並拒絕。
    """
    database_url: str | None = None
    """直接指定 SQLAlchemy URL（例如之後換 Postgres）；有值時蓋過 ``state_dir``。"""
    jobs: tuple[Any, ...] = ()
    """排定的 job（``seams.scheduler.types.Job``）。

    型別寫成 ``Any`` 是為了不讓 ``app/config.py`` 依賴接縫的資料型別——這一層是
    **部署設定**，job 的形狀由排程接縫定義。空的話排程器不會被掛起來。
    """
    datasources: dict[str, DataSourceSettings] = field(default_factory=dict)
    """結構化資料來源。空的話 `data_query` / `data_describe` 兩個工具根本不會註冊。"""
    subagents: tuple[Any, ...] = field(default_factory=_default_subagents)
    """可用的子 agent 種類（``seams.subagent.types.SubagentSpec``）。

    空的話 `subagent` 工具根本不會註冊——沒有種類可派的工具只會讓模型每次呼叫都失敗。
    """
    compaction: bool = True
    """context 快滿時自動壓縮舊的對話。

    ⚠️ **要路由宣告了脈絡長度才會動作**（設定頁 → LLM → 進階能力）。沒宣告的話它會在
    log 裡喊一次然後閉嘴——安靜地不作用是最糟的失敗模式，但每個 step 都喊也會淹掉 log。
    """
    compaction_ratio: float = 0.7
    """用掉脈絡長度幾成就開始壓縮。留三成給「摘要那一次請求」自己用。"""
    outbox: bool = True
    """掛一條寫檔的通知管道（`state/outbox/`）。

    預設開著是因為它沒有外部依賴、不會真的寄出任何東西，而且沒有它排程就沒有輸出裝置。
    真的要寄信是另外註冊一條 SMTP 管道。
    """
    sandbox: str = "auto"
    """`bash` 要不要關進沙箱：``off`` / ``auto`` / ``required``。

    * ``auto``（預設）—— 這個平台有支援就用，沒有就**大聲警告一次**然後照跑
    * ``required`` —— 沒有沙箱就**啟動失敗**。給「一定要有」的部署用，因為
      「以為有沙箱其實沒有」比「知道沒有」危險得多
    * ``off`` —— 完全不掛

    ⚠️ 它只管**子行程**（`bash`）。`web_fetch` 與 LLM 請求是主行程發的，不在沙箱裡；
    網路那條出口由 `seams/web/guard.py` 治理。見 `docs/sandbox-design.md`。
    """
    sandbox_network: bool = False
    """沙箱裡的子行程能不能連網。預設不行——`pip install` 會失敗，那是刻意的。"""
    sandbox_writable: tuple[Path, ...] = ()
    """工作區以外**額外可寫**的目錄。使用者明確開的門，不是預設。"""
    web: bool = True
    """掛 `web_fetch`（有 key 的話還有 `web_search`）。

    預設開著，但**在 `ask` 模式下每次抓取都會先問**——網址會離開這台機器，而網址是
    可以夾帶東西的（見 `plugins/permission.py` 的 ``EGRESS_TOOLS``）。
    """
    web_search: bool = False
    """網路搜尋。**預設鎖住。**

    ⚠️ 這是唯一一個「非得把資料交給外部服務不可」的能力：查詢字串會離開這台機器，
    而且要跟第三方換一把 key。做本地／內網部署的系統，這件事應該是**明確打開的**，
    不是「剛好環境變數有值就自動開了」。

    打開之後還要 :attr:`web_search_key_env` 那個變數有值才會掛。兩個條件都成立，
    ``ctx.websearch`` 才會存在，`web_search` 這個工具才會出現在模型眼前。
    """
    web_search_key_env: str = "BRAVE_API_KEY"
    """搜尋憑證的**環境變數名稱**（只存參照，值不進應用）。"""
    project_instructions: bool = True
    """把工作區裡的 `AGENTS.md`（找不到就 `CLAUDE.md`）讀進 system prompt。

    預設開著：那個檔案是**使用者自己放進自己工作區**的，跟第三方 skill 不一樣。
    但它仍然被框成「專案的內容」而不是系統指示——見 `plugins/project_instructions.py`。
    """
    notify_tool: bool = False
    """把 `notify` 掛成**全域**工具，讓互動對話也能用。

    ⚠️ **預設關閉。** notify 會把東西送出系統之外，而工具只要在手邊模型就會用——實測時
    它為了回報一個自己搞出來的路徑錯誤，主動發了兩封通知。排程 job 在 `allow` 裡寫了
    `notify` 就會拿到它（註冊在那個 agent 自己的 scope），不需要開這個。
    """

    @staticmethod
    def from_env(
        workspace: Path | str | None = None,
        *,
        provider: str | None = None,
        model: str | None = None,
        auto_approve: bool | None = None,
    ) -> "AppConfig":
        """從環境變數與預設值組出設定。

        覆寫要在這裡傳進來，不要事後改欄位——換 provider 會連帶換掉路由設定，
        事後 replace 只改名字會留下對不上的路由。

        :param workspace: 工作區；省略則用 ``HARNESS_WORKSPACE`` 或當前目錄。
        :param provider: 覆寫路由名稱。
        :param model: 覆寫模型。
        :param auto_approve: 覆寫自動核可。
        :returns: 組好的設定。
        :raises ValueError: 路由沒有預設端點又沒設 ``HARNESS_BASE_URL``。
        """
        root = Path(
            workspace or os.environ.get("HARNESS_WORKSPACE") or Path.cwd()
        ).resolve()
        provider = provider or os.environ.get("HARNESS_PROVIDER", "openai")
        model = model or os.environ.get("HARNESS_MODEL", "gpt-4o")

        # ⚠️ **路由不再從環境變數組出來。** 它們由使用者在設定頁註冊，存在
        # ``ctx.settings``；憑證只存參照，值在 ``ctx.secrets``（env 模式則不存）。
        # 這裡的 provider / model 只是「一條路由都還沒設定」時的顯示用退路。
        return AppConfig(
            workspace=root,
            provider=provider,
            model=model,
            routes={},
            permission_mode=os.environ.get("HARNESS_PERMISSION", "ask"),
            state_dir=(
                Path(os.environ["HARNESS_STATE_DIR"])
                if os.environ.get("HARNESS_STATE_DIR")
                else None
            ),
            persistence=os.environ.get("HARNESS_PERSISTENCE") != "0",
            # 網路能力用環境變數控制，因為它是**部署層**的決定（這台機器准不准上網），
            # 不是使用者在介面上的偏好。搜尋要 `=1` 明確打開，抓網頁要 `=0` 明確關掉
            # ——兩個預設值的方向不一樣，是因為它們的風險不一樣（見 web-design.md §7）。
            web=os.environ.get("HARNESS_WEB") != "0",
            sandbox=os.environ.get("HARNESS_SANDBOX", "auto"),
            web_search=os.environ.get("HARNESS_WEB_SEARCH") == "1",
            datasources=_datasources_from_env(os.environ.get("HARNESS_DATASOURCE")),
            auto_approve=(
                auto_approve
                if auto_approve is not None
                else os.environ.get("HARNESS_AUTO_APPROVE") == "1"
            ),
        )


def _datasources_from_env(raw: str | None) -> dict[str, DataSourceSettings]:
    """讀 ``HARNESS_DATASOURCE``：``名稱=路徑`` 用逗號分隔。

    例：``HARNESS_DATASOURCE="production=data/production.db"``

    格式錯就**大聲失敗**——靜默忽略的話，agent 會在跑到一半才發現沒有資料可查，
    而那時候它已經花了一輪去想怎麼查。

    :param raw: 環境變數的值。
    :returns: 名稱到設定的對應。
    :raises ValueError: 有一段不是 ``名稱=路徑``。
    """
    if not raw:
        return {}
    out: dict[str, DataSourceSettings] = {}
    for piece in raw.split(","):
        piece = piece.strip()
        if not piece:
            continue
        name, separator, path = piece.partition("=")
        if not separator or not name.strip() or not path.strip():
            raise ValueError(f"HARNESS_DATASOURCE 的 '{piece}' 不是「名稱=路徑」的格式")
        out[name.strip()] = DataSourceSettings(path=Path(path.strip()).resolve())
    return out


__all__ = [
    "DEFAULT_BASE_URLS",
    "DEFAULT_KEY_ENVS",
    "AppConfig",
    "DataSourceSettings",
    "RouteSettings",
]
