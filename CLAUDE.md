# harness-design

自建 agent harness。**Python 實作 + 參考 DeepSeek Harness (dsh) 的設計觀念**，不使用 Cordis 本身。

## 現況

核心 spine 已完成（學習步驟 1-8，見 `docs/learning-log.md`）。CLI 與網頁都可用、已接 OpenAI 實跑。**對話會存下來**、**會自動命名**、**LLM 路由在介面上註冊**、**可以重跑比對**、**排程能自己查資料寫報告寄出去**、**技能（SKILL.md）可裝可開關**。**AGENTS.md 會載入**、**agent 能抓網頁**（搜尋預設鎖住）、**`bash` 關在沙箱裡**、**桌面版打得出 .app**（macOS 優先）。互動工具集 12 個（**notify 不在裡面**）、**脈絡會自動壓縮＋修剪**、**介面有助手**。713 個後端測試 + 39 個前端測試。

| 層 | 檔案 |
|---|---|
| 最小 Cordis | `core/disposable.py` `events.py` `context.py` |
| 對話詞彙 | `core/ids.py` `json_value.py` `message.py` `conversation.py` |
| Session + Surface | `core/session/` |
| Scope / Prompt / Agent / 迴圈 | `core/scope.py` `prompt.py` `agent.py` `loop.py` |
| 工具管線（三段 waterfall + 守衛 + 呈現意圖） | `core/tools/` |
| 接縫 | `seams/llm/` `world.py` `fs/` `shell/` `approval/` `persistence/` `secrets/` `settings/` `notify/` `datasource/` `scheduler/` `skill/` `compaction/` `subagent/` `web/` `sandbox/` |
| 政策 | `plugins/permission.py` `persona.py` `secret_redaction.py` `llm_routes.py` `datasources.py` `assistant.py` `auto_title.py` `unattended.py` `time_context.py` `workspace_context.py` `todo.py` `compaction.py` `tool_result_pruning.py` `project_instructions.py` |
| 組裝與介面 | `app/compose.py` `config.py` `cli.py` `api.py` `wire.py` `server.py` `jobs.py` `skills.py` |
| 重跑（評測，跟 `app/` 同層） | `eval/transcript.py` `recorded_tools.py` `rerun.py` `compare.py` `repeat.py` `judge.py` |
| 網頁 UI | `develop/frontend/`（glass-wave；右下角**助手**：狀態提示與說明不用模型，答不出來才問你設的那條路由；雙擊側邊欄開開發者模式） |
| 桌面外殼 | `develop/desktop/`（Tauri v2 + PyInstaller sidecar；**macOS 打得出 .app／.dmg**，未簽章） |

（上表除網頁 UI 外都在 `develop/harness_core/` 底下。）

**方向**：不做通用 coding agent，做**專業領域的 agent 開發板**（領域能力全部插件化）。見 `docs/product-architecture.md`。桌面版三平台各出一個安裝檔（CI 三台 runner），見 `develop/desktop/README.md`。

**下一步**：持久 shell（`cd` 與環境變數留不住）→ 附件（PDF/圖片）→ 容器沙箱（Level 2）。SMTP 擱置（沒有 server）。

## 開發環境

程式、測試、venv、執行期產物全在 `develop/`；根目錄只留 `CLAUDE.md`、`docs/`、`reference/`。**所有指令都從 `develop/` 跑**：

```sh
cd develop
.venv/bin/python -m pytest                                          # 679 個測試
HARNESS_DATASOURCE="production=data/production.db" .venv/bin/python -m harness_core.app.server workspace --state-dir state  # 後端 :8000
npm --prefix frontend run dev｜build｜test                           # 前端 :5173｜dist｜測試
cd desktop && cargo run                                             # **桌面版（開發都用這個測）**
.venv/bin/python -m harness_core.app.cli workspace                  # 或用 CLI
.venv/bin/python -m harness_core.eval --workspace workspace --state-dir state run <id> --repeat 5 --live --rubric evals/x.json  # 評測
.venv/bin/python -m harness_core.app.jobs --state-dir state list|run <id>|serve  # 排程
.venv/bin/python -m harness_core.app.skills --state-dir state install <repo> <名稱>  # 裝技能
```

`workspace/` 是 agent 能碰的唯一地方；`state/` 放 `sessions.db`、憑證保管庫、`skills/`、`jobs.json`、`outbox/`；`evals/` 放評測判準（**不能放工作區**，不然 agent 讀得到自己的評分標準）。兩者**平行不巢狀**——state 落進 workspace，agent 就能把資料庫當檔案讀走，啟動時會拒絕。都不進版控。**LLM 路由與資料來源都在設定頁註冊**（SQLite／PostgreSQL／MySQL／SQL Server／InfluxDB／MongoDB，加完不必重啟；密碼進保管庫不進設定檔）。 憑證預設用 `env` 模式（只存變數名，值不進應用）；選「存在這裡」則加密存本機——⚠️ 金鑰檔就在旁邊，它防的是檔案外流不是整台機器被入侵，見 `docs/llm-routes-design.md`。

環境變數：`HARNESS_PERMISSION`（ask/allow/read-only）、`HARNESS_STATE_DIR`、`HARNESS_PERSISTENCE=0`、`HARNESS_DATASOURCE`（CLI／排程用；介面請用設定頁）、`HARNESS_SANDBOX`（off/auto/required）、`HARNESS_WEB=0`、`HARNESS_WEB_SEARCH=1`。

venv 是 uv 建的 Python 3.11.12（系統只有 anaconda 3.12）。重建：`uv venv --python 3.11 .venv && uv pip install --python .venv/bin/python -r requirements.txt`——⚠️ **一定要加 `--python .venv/bin/python`**，否則會裝進 anaconda base；⚠️ venv **不能用 `mv` 搬**（`pyvenv.cfg` 與 console script 裡寫死絕對路徑，要重建）。

## 文件

| 檔案 | 內容 |
|---|---|
| `docs/product-architecture.md` | **每項功能該住哪一層**。接縫對應、資料來源選型、**介面助手不內建模型**的理由 |
| `docs/llm-routes-design.md` | LLM 路由註冊與憑證：存在哪、**加密防得住什麼**、值只往一個方向走 |
| `docs/persistence-design.md` | 持久化設計：schema、寫入/讀取路徑、匯出格式、三個陷阱 |
| `docs/dsh-gap.md` | **跟 dsh 差多少**：有了什麼、該補什麼、刻意不做什麼 |
| `docs/context-design.md` | 壓縮／修剪／子 agent：**只在 turn 邊界切**、seq 順序 ≠ 位置順序、委派的三條邊界 |
| `docs/web-design.md` | 上網：**內網等於掃內網**（SSRF）、外部內容是資料不是指示、**搜尋預設鎖住** |
| `docs/sandbox-design.md` | 沙箱：**綁工作區不綁使用者**、寫入白名單／讀取黑名單、自我測試是保險絲 |
| `docs/skill-design.md` | 技能：格式、漸進揭露、**為什麼預設全關**、收第三方內容的授權規則 |
| `docs/rerun-design.md` | 重跑：**哪些不算使用者輸入**、替身的極限、`--repeat`／`--live`／LLM 評審 |
| `docs/scheduled-report-design.md` | 第一個真實場景：三個接縫的最小版本、**無人值守 turn 怎麼授權** |
| `docs/module-layout.md`｜`docs/development-plan.md` | 檔案結構與四層依賴｜分期進度、技術選型、風險 |
| `docs/learning-log.md` | 學習履歷：知識點與問答記錄 |
| `docs/deepseek-harness-architecture.md`｜`reference/` | dsh 架構解說與原始碼｜使用者既有的開發慣例（前端風格 glass-wave） |

## 技術路線

Python 3.11 + asyncio｜FastAPI + SSE｜React 18 + Vite + Tailwind + zustand｜Tauri v2（桌面殼）｜LLM 走 OpenAI-compatible 協定（雲端與 vLLM/Ollama 共用）｜儲存 SQLAlchemy Core（SQLite 起步）。**不採用** LangGraph 當核心迴圈——它是 workflow 引擎，和 harness 的 turn/step + 事件攔截模型衝突。

## 憑證防護（三層）

1. **子行程環境拿掉憑證**（`seams/shell/local.py`）— 名字含 KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL/AUTH 的變數不進子行程。擋住模型跑 `env`
2. **值遮蔽**（`plugins/secret_redaction.py`）— `tools/post-execute` 把憑證的值換成佔位符。擋住 agent 讀專案裡的 `.env`。⚠️ 遮蔽是保險不是主線（base64 或切段的值比對不到）
3. **沙箱**（`seams/sandbox/`，見 `sandbox-design.md`）— `bash` 的子行程只有工作區可寫、預設斷網、`state/` 與 `~/.ssh` 讀不到。**唯一不必猜指令會做什麼的一層**；主線仍是不要讓憑證出現在 agent 拿得到的地方

## 核心不變式（從第一行程式就要守）

1. **Model-visible ⟺ logged** — 進到模型請求的東西必須能從 session log 重建
2. **註冊即 effect** — 每個註冊回傳 disposer
3. **Waterfall listener 必須呼叫 `next()`** 才算委派；不呼叫 = 刻意短路
4. **Guard 只能拒絕，不能放行** — 安全性不依賴註冊順序
5. **錯誤設定大聲失敗** — 絕不靜默跳過缺失的引用
6. **呈現函數必須純，而且輸入必須是持久的** — 只收 `ToolResultProjection`（content / is_error / meta），**沒有 `value`**。value 不進 `tool/result` 事件，讀它會「即時正常、重播炸掉」
7. **共享的 provider 不准持有 per-session 狀態** — 一個 `WebApproval` 服務所有 session。「本對話都放行」存在 provider 上就會變成「每個對話都放行」。存進 session log，讓它跟 `derive_messages()` 一樣是推導出來的

## 慣例

- 後端遵循 `reference/backend/backend-conventions.md`；前端遵循 `reference/frontend/`（風格：glass-wave）
- 能力接縫必須三角色齊全（Definition / Provider / Consumer），缺一不算接縫
- 前端只打同源 `/api/...`；UI 依 `view.card` 分派，**不認識工具名稱**

## 給 Claude 的工作規則

- **每次修改程式後，自動更新此檔**（現況、文件表、慣例）
- **此檔不得超過 100 行**。需要詳細說明就另開 md 檔並在上表登記
- 教學時**一次一個知識點**，等使用者確認理解才前進；簡潔，不要預設需要大量說明
- 學習過程的知識點與問答記錄到 `docs/learning-log.md`
