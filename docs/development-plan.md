# 開發計劃書

專案：自建 agent harness
路線：**Python 實作 + 參考 dsh 設計觀念**（不使用 Cordis 本身）
建立日期：2026-08-15

---

## 1. 目標與優先序

| # | 目標 | 期別 | 說明 |
|---|---|---|---|
| 1 | 學通用 harness 設計 | 全程 | 主要動機。痛點：過去的 agent 太客製化 |
| 2 | 自己的介面與彈性功能 | v1 | **先網頁**，再包桌面。CLI 排後面 |
| 3 | 接自部署開源 LLM | v1 | 功能先開出來，初期測試用雲端 API |
| 4 | 桌面 GUI 操控 | v2+ | **只預留接縫，v1 不實作** |
| 5 | 多介面 | v1 網頁 → v1.5 桌面 → v2 CLI | |

## 2. 技術路線

| 層 | 選型 | 理由 |
|---|---|---|
| 核心 | Python 3.11 + asyncio | 熟悉；桌面操控與本機 LLM 生態較好 |
| API | FastAPI + SSE/WebSocket | 已有 reference 慣例 |
| 儲存 | SQLAlchemy Core（SQLite 起步） | 已有 reference 慣例 |
| 前端 | React 18 + Vite + Tailwind + zustand | 已有 reference starter 與三種風格 |
| 桌面 | Tauri（包 web UI） | 體積小；v1.5 再做 |
| LLM | OpenAI-compatible 協定為主 | 雲端 API 與 vLLM/Ollama 共用一套 |

**不採用**：LangGraph 當核心迴圈。它是 workflow 引擎，和 harness 的 turn/step + 事件攔截模型衝突。可保留在業務層做特定流程。

---

## 3. 分期規劃

### v0：核心驗證 — ✅ 完成（2026-08-15）

| # | 項目 | 狀態 |
|---|---|---|
| 1 | Python 最小 Cordis（見 §5） | ✅ `core/context.py` `events.py` `disposable.py` |
| 2 | 六個接縫 | ✅ 見 §4（現在共十六個） |
| 3 | Event-sourced session log + surface | ✅ `core/session/` |
| 4 | turn/step 迴圈跑通 | ✅ 已接 OpenAI 實跑，修好 fixture 的三個 bug |
| 5 | 本機 vLLM 驗證 tool calling | ⬜ **還沒做**。接口已備妥（介面上填端點即可），量尺也備妥（`eval/` 重跑） |
| 6 | 網頁 UI | ✅ `develop/frontend/`（glass-wave） |

**713 個後端測試**。實測記錄見 `develop/tests/fixtures/buggy_cart/README.md`。

### v1：可用產品

| 項目 | 狀態 |
|---|---|
| 工具集 read / write / edit / list / bash | ✅ |
| 權限政策（ask / allow / read-only） | ✅ `plugins/permission.py` |
| 憑證防護（環境過濾 + 值遮蔽） | ✅ |
| 正式網頁 UI | ✅ |
| **持久化** | ✅ `seams/persistence/`（SQLite + 匯出 + 結構遷移） |
| **LLM 路由在介面上註冊 + 憑證保管** | ✅ `seams/settings/` `seams/secrets/`，見 `llm-routes-design.md` |
| **對話自動命名** | ✅ `plugins/auto_title.py` |
| **重跑**（取 log 的使用者輸入重跑，評測用） | ✅ `eval/`：`--repeat N` 統計、`--live` 真跑、`--rubric` LLM 評審（**判準人寫**） |
| **排程 + 無人值守 turn** | ✅ `seams/scheduler/` `plugins/unattended.py`，見 `scheduled-report-design.md` |
| **通知（寫檔管道）** | ✅ `seams/notify/`；SMTP ⬜ |
| **結構化資料來源** | ✅ SQLite／PostgreSQL＋Timescale／MySQL／SQL Server／InfluxDB／MongoDB |
| **技能（SKILL.md，漸進揭露、預設全關）** | ✅ `seams/skill/` + 六個內建 + 從 GitHub 一鍵安裝 |
| **Compaction** | ✅ `seams/compaction/`，見 `context-design.md` |
| **工具結果修剪**（turn 中間） | ✅ `plugins/tool_result_pruning.py` |
| **Subagent** | ✅ `seams/subagent/`（行程內、單輪、深度上限 1） |
| **AGENTS.md 載入** | ✅ `plugins/project_instructions.py`（**使用者自己建檔**） |
| **抓網頁** | ✅ `seams/web/`（含 SSRF 檢查），見 `web-design.md` |
| **網路搜尋** | 🔒 **刻意鎖住**（`web_search=False`）——本地／內網優先 |
| **沙箱 Level 1**（OS 層，不用裝 Docker） | ✅ `seams/sandbox/`，見 `sandbox-design.md` |
| 沙箱 Level 2（容器） | ⬜ 伺服器部署與第三方 skill 才需要 |
| 設定分層（profile / patch） | ⬜ `app/compose.py` 演化成 loader |
| **grep 工具** | ✅ `ctx.fs.search` + `grep`（跳過 node_modules 那類、截長行） |
| **todo 工具** | ✅ `plugins/todo.py`（清單存在 session log） |

### v1.5：桌面

| 項目 | 狀態 |
|---|---|
| **Tauri v2 外殼**（動態埠、起後端、Cmd+R、devtools） | ✅ `develop/desktop/` |
| **後端自己出前端**（`/` 給 dist） | ✅ `app/api.py` |
| **PyInstaller sidecar**（單一執行檔，含技能與前端） | ✅ 26 MB |
| **macOS 打包**（.app / .dmg，實測獨立跑得起來） | ✅ 31 MB |
| 簽章與公證 | ⬜ 沒有的話別人下載打不開 |
| Windows / Linux 版 | ⬜ **在各自平台上做、各自平台上測** |
| 自動更新 | ⬜ |
| 系統匣、全域快捷鍵、通知 | ⬜ |

### v2：探索

- `ctx.desktop` 接縫的實作
- CLI
- Workflow / Ralph 類的外層政策

---

## 4. 接縫清單（v0 六個 + 預留）

| 接縫 | 形態 | 現有 Provider | 之後可加 |
|---|---|---|---|
| `ctx.llm` | 註冊表 | ✅ openai-compatible、replay | anthropic 原生 |
| `ctx.world` | 單一 | ✅ local（fs 與 shell **共享**的執行世界） | docker、remote |
| `ctx.fs` | 單一 | ✅ local | sandbox、e2b |
| `ctx.shell` | 單一 | ✅ local | sandbox、遠端 |
| `ctx.approval` | 單一 | ✅ **cli + web**（同介面兩個實作） | 自動化政策 |
| `ctx.persistence` | 單一 | ✅ sqlite（匯出 JSONL、可重跑） | postgres |
| `ctx.notify` | 註冊表 | ✅ 寫檔收件匣 | SMTP、Teams、LINE |
| `ctx.datasource` | 註冊表 | ✅ SQLite／PG／MySQL／MSSQL／Influx／Mongo | 自有 HTTP API |
| `ctx.scheduler` | 單一 | ✅ 行程內 asyncio | cron、Celery |
| `ctx.compaction` | 單一 | ✅ LLM 摘要（＋插件層的工具結果修剪） | 規則式 |
| `ctx.subagents` | 註冊表 | ✅ in-process | 外部 agent、ACP |
| `ctx.sandbox` | 單一 | ✅ seatbelt（macOS）／bwrap（Linux） | 容器、遠端 |
| `ctx.skills` | 註冊表 | ✅ 檔案系統（SKILL.md） | 遠端 skill hub |
| `ctx.web` | 單一 | ✅ httpx（SSRF 檢查） | 公司 proxy、無頭瀏覽器 |
| `ctx.websearch` | 單一 | 🔒 Brave（**預設鎖住**） | Tavily、內部搜尋 |
| `ctx.settings` `ctx.secrets` | 單一 | ✅ JSON 檔／Fernet 加密檔 | 企業 KMS |
| `ctx.desktop` | 待定 | ⬜ v2 | a11y / vision / input |

`ctx.tools` / `ctx.sessions` / `ctx.agents` / `ctx.system_prompt` / `ctx.agent_loop` 是 **core，不是接縫**——你不會想換掉它們。

---

## 5. Python 最小 Cordis 設計

> ✅ **已實作**——這一節是當初的設計，實際程式碼在 `develop/harness_core/core/`
> （`context.py` 290 行、`events.py` 203 行、`disposable.py` 99 行）。保留原文供對照。

目標：**幾百行**，只保留四個機制。不做 dsh 的 loader、HMR、isolate realm。

### 5.1 四個機制對應

| dsh (TS) | 我們 (Python) |
|---|---|
| `ctx.<key>` service | `Context.__getattr__` 查註冊表 |
| `inject = [...]` | plugin 的 `inject` 屬性，未滿足就不啟動 |
| declaration merging 事件 | 明確的事件名常數 + dataclass payload |
| `ctx.effect()` disposer | 每個註冊回傳 `Disposer`（callable） |

### 5.2 核心型別

```python
Disposer = Callable[[], Awaitable[None] | None]

class Context:
    def __getattr__(self, key: str) -> Any: ...        # 服務查找，找不到丟 ServiceNotFound
    def provide(self, key: str, service: Any) -> Disposer: ...
    def use(self, plugin: Plugin, config: Any = None) -> Disposer: ...
    def scope(self, key: object) -> "Scope": ...       # 開一個 scoped 子 context

    # 事件
    def on(self, event: str, fn: Callable, *, prepend=False) -> Disposer: ...
    def emit(self, event: str, *args) -> None                       # 不等、無回傳
    async def waterfall(self, event, *args, default) -> Any         # around middleware
    async def parallel(self, event: str, *args) -> None             # 全部並行、等完
    async def serial(self, event: str, *args) -> Any                # 依序、等完
```

### 5.3 Waterfall 實作（最關鍵的一段）

```python
async def waterfall(self, event, *args, default):
    listeners = self._listeners(event)

    async def build(i):
        if i >= len(listeners):
            return await default()          # 沒人攔截時的預設值
        async def next_():
            return await build(i + 1)
        return await listeners[i](*args, next_)

    return await build(0)
```

listener 簽名：`async def fn(*args, next_)`。
- `return await next_()` → 委派
- `return X` → 短路

### 5.4 Plugin 協定

```python
class Plugin(Protocol):
    inject: list[str]                       # 需要的服務 key
    async def apply(self, ctx: Context, config: Any) -> Disposer | None: ...
```

Context 維護一個 pending plugin 列表；每當有服務註冊進來，重新檢查誰的 `inject` 被滿足了就啟動。服務消失時，依賴它的 plugin 反向卸載。

### 5.5 Scope（per-agent 世界）

```python
class Scope:
    ctx: Context                    # 透過它註冊 = scope 可見 + scope 生命週期
    async def dispose(self) -> None # 拆掉所有 scope 內的註冊
```

- **兩層，扁平，不繼承**：global + scoped
- **shadowing**：scoped 同名者覆蓋 global（per-agent persona / 工具變體）
- **restrict**：過濾 global 工具集，多個取交集，scope 自己註冊的豁免

### 5.6 刻意不做的東西

| 不做 | 理由 |
|---|---|
| YAML loader / profile / bundle | v1 再說，先用 Python 直接組裝 |
| HMR | 開發期用重啟就好 |
| isolate realm | 用不到 |
| Typert 型別圖 | 用 Pydantic 手寫 API 契約 |
| declaration merging | Python 沒有；用事件常數 + dataclass |

---

## 6. 已知風險

| 風險 | 應對 |
|---|---|
| **開源 LLM tool calling 不穩** | v0 第 5 步就驗證。LLM 接縫要有 capability 宣告（`supports_parallel_tool_calls` 等），不支援就**大聲拒絕**而非默默忽略 |
| **過度抽象壓死自己** | v0 只做 6 個接縫。真的需要換實作時才抽第七個 |
| **三套 UI 狀態同步** | 工具自帶 `present_call` / `present_result` **純函數**，回傳中性呈現意圖（`generic`/`terminal`/`diff`/`search`/`read`），不回 HTML |
| **前後端協定沒設計對** | 後端只吐 `session/event` 事件流，UI 是消費者。協定用 Pydantic 定義 |
| **桌面操控拖垮進度** | v1 完全不碰，只留接縫定義 |

---

## 7. 核心不變式（從第一行程式就要守）

1. **Model-visible ⟺ logged** — 進到模型請求的東西必須能從 session log 重建
2. **註冊即 effect** — 每個註冊回傳 disposer
3. **Waterfall listener 必須呼叫 `next()`** 才算委派
4. **Guard 只能拒絕，不能放行** — 安全性不依賴註冊順序
5. **錯誤設定大聲失敗** — 絕不靜默跳過缺失的引用
6. **呈現函數必須純** — 即時串流與 log 重播都會呼叫它
