# 模組佈局

## 倉庫最外層

```
harness-design/
├── CLAUDE.md            給 Claude 的工作規則（≤100 行）
├── docs/                設計與學習文件
├── reference/           唯讀參考：dsh 原始碼、既有的開發慣例
└── develop/             ← **正在做的東西全在這裡**
    ├── harness_core/    後端
    ├── frontend/        網頁 UI
    ├── tests/           後端測試（前端的在 frontend/tests/）
    ├── scripts/         一次性工具（示範資料生成）
    ├── .venv/           指令都從 develop/ 跑
    ├── workspace/       agent 能碰的唯一地方（不進版控）
    ├── data/            資料來源的資料庫（不進版控，**不能在 workspace 裡**）
    ├── evals/           評測判準（**同樣不能在 workspace 裡**——agent 會讀到評分標準）
    └── state/           sessions.db、jobs.json、outbox/（不進版控）
```

**分界是「會不會出貨」**：`reference/` 是學習素材，`docs/` 是設計紀錄，只有 `develop/`
是產品。之後要打包或開源，範圍就是 `develop/`。

⚠️ `workspace/` 與 `state/` 是**平行的**，不是巢狀的。state 一旦落進 workspace，agent
就能把整個 session 資料庫當普通檔案讀走——provider 啟動時會檢查並拒絕。

---

## 後端：四層與依賴方向

```
app  ──→  plugins  ──→  seams  ──→  core
                                      ↑
                        （core 誰都不 import）
```

**沒有反向依賴。** 這是第一條要守住的架構不變式。

| 層 | 是什麼 | 判準 |
|---|---|---|
| `core/` | 核心 spine，不可替換 | 你不會想換掉「session log 怎麼運作」或「turn/step 迴圈長怎樣」 |
| `seams/` | 能力接縫，可替換 | 你未來真的會換掉它 |
| `plugins/` | 政策與貢獻者 | 掛在擴充點上，不屬於任何接縫 |
| `app/` | 組裝與對外介面 | 把上面全部接起來 |

---

## 目錄

```
develop/harness_core/
├── core/                       # ① 核心 spine
│   ├── disposable.py           ✅ Disposer / DisposerBag / once             99
│   ├── events.py               ✅ EventBus：四種派發 + scope 過濾          203
│   ├── context.py              ✅ Context / Service / provide / use        281
│   ├── ids.py                  ✅ SessionId / CallId / MessageId (NewType)  21
│   ├── json_value.py           ✅ 無損 JSON 驗證 + 快照                     93
│   ├── message.py              ✅ 訊息與區塊（中性格式）                   316
│   ├── conversation.py         ✅ ToolSchema / LlmRequest / StreamChunk
│   │                              MessageAssembler / LlmError              365
│   ├── scope.py                ✅ ScopedRegistry / shadowing / restrict     238
│   ├── session/
│   │   ├── __init__.py         ✅ Session / SessionStore / append / fork   481
│   │   ├── types.py            ✅ SessionEvent / SurfaceOp / 型別註冊表    186
│   │   └── surface.py          ✅ SurfaceManager / fold / derive           202
│   ├── tools/
│   │   ├── __init__.py         ✅ ToolRegistry + 三段管線                 500
│   │   ├── types.py            ✅ ToolDefinition / 三種 Decision          296
│   │   ├── schema.py           ✅ JSON Schema 子集 + 驗證                 244
│   │   └── presentation.py     ✅ 呈現意圖（六種卡片）                    186
│   ├── prompt.py               ✅ SystemPrompt 組裝                         289
│   ├── agent.py                ✅ Agent 介面 / Inbox / agent/* 事件         349
│   └── loop.py                 ✅ AgentLoop driver（turn / step）           337
│
├── seams/                      # ② 能力接縫：一個目錄 = 一個完整接縫
│   ├── world.py                ✅ ExecutionWorld（fs/shell 的共享世界）     85
│   ├── llm/
│   │   ├── probe.py            ✅ 註冊前試連（GET /models，不花錢不留紀錄）
│   │   ├── types.py            ✅ [Definition] LlmAdapter / LlmCapabilities   69
│   │   ├── registry.py         ✅ [Definition] LlmRegistry — 註冊表型+能力檢查 129
│   │   ├── openai_compat.py    ✅ [Provider]   雲端 API 與 vLLM/Ollama 共用   294
│   │   └── replay.py           ✅ [Provider]   讀錄好的串流，測試用            86
│   ├── fs/
│   │   ├── types.py            ✅ [Definition] FileSystem — 單一實作型        95
│   │   ├── local.py            ✅ [Provider]                                128
│   │   └── tool.py             ✅ [Consumer] read/write/edit/list/grep      430
│   ├── shell/                  ✅ types(45) / local(82) / tool(112)
│   ├── approval/               ✅ types(95) / cli(78) / web(120)
│   ├── persistence/
│   │   ├── types.py            ✅ [Definition] PersistenceProvider（**不含生命週期**）
│   │   └── sqlite.py           ✅ [Provider]   SQLAlchemy Core + to_thread + 結構遷移
│   ├── secrets/                ✅ types(CredentialRef/SecretVault) / file(Fernet 加密檔)
│   ├── settings/               ✅ types(RouteRecord / DataSourceRecord) / json_file
│   ├── notify/                 ✅ 註冊表型。無人值守 turn 的**輸出裝置**
│   │   ├── types.py            ✅ [Definition] NotifyChannel / Notification
│   │   ├── registry.py         ✅ [Definition] NotifyRegistry
│   │   ├── outbox.py           ✅ [Provider]   寫進 state/outbox/（SMTP ⬜）
│   │   └── tool.py             ✅ [Consumer]   notify（**預設不掛全域**）
│   ├── datasource/             ✅ 註冊表型。**唯讀靠連線，不靠提示詞**
│   │   ├── types.py            ✅ [Definition] DataSource / Rows / Table
│   │   ├── registry.py         ✅ [Definition] DataSourceRegistry
│   │   ├── base.py             ✅ **共用的規矩**（語句檢查、截斷、JSON 化、名字提示）
│   │   ├── sqlite.py           ✅ [Provider]   file:...?mode=ro
│   │   ├── postgres.py         ✅ [Provider]   唯讀交易；**密碼走 ctx.secrets**
│   │   ├── mysql.py            ✅ [Provider]   SET SESSION TRANSACTION READ ONLY
│   │   ├── mssql.py            ✅ [Provider]   python-tds（**不必裝 ODBC**）⚠️ 驅動層較弱
│   │   ├── influx.py           ✅ [Provider]   Flux，dialect=flux
│   │   ├── mongo.py            ✅ [Provider]   只有 find，dialect=mongo
│   │   └── tool.py             ✅ [Consumer]   data_query / influx_query / mongo_find
│   │                              **依方言分開**——一個工具只列它吃得下的來源
│   ├── scheduler/              ✅ 單一實作型。**只管時間，不管怎麼跑**
│   │   ├── types.py            ✅ [Definition] Scheduler / Job / set_runner
│   │   └── interval.py         ✅ [Provider]   行程內 asyncio（cron ⬜）
│   ├── skill/                  ✅ 註冊表型。**漸進揭露 + 預設全關**
│   │   ├── types.py            ✅ [Definition] Skill / SkillProvider
│   │   ├── registry.py         ✅ [Definition] SkillRegistry（**沒有 start()**）
│   │   ├── filesystem.py       ✅ [Provider]   SKILL.md + YAML frontmatter
│   │   └── tool.py             ✅ [Consumer]   skill 工具 + prompt 目錄
│   ├── compaction/             ✅ 單一實作型。**只在 turn 邊界切**
│   │   ├── types.py            ✅ [Definition] Compactor + plan_compaction（純函數）
│   │   └── llm.py              ✅ [Provider]   叫模型寫交接摘要
│   ├── subagent/               ✅ 註冊表型（裝的是**種類**，不是 provider）
│   │   ├── types.py            ✅ [Definition] SubagentSpec / SubagentRunner
│   │   ├── registry.py         ✅ [Definition] SubagentRegistry + set_runner
│   │   ├── in_process.py       ✅ [Provider]   同行程開一個乾淨的 agent
│   │   └── tool.py             ✅ [Consumer]   subagent 工具
│   ├── sandbox/                ✅ 單一實作型。**綁工作區，不綁使用者**
│   │   ├── types.py            ✅ [Definition] Sandbox / Confinement / **self_test**
│   │   ├── seatbelt.py         ✅ [Provider]   macOS sandbox-exec（不用裝東西）
│   │   └── bubblewrap.py       ✅ [Provider]   Linux bwrap（**沒在真機驗過**）
│   │                              Consumer 是 seams/shell/local.py，沒有自己的工具
│   └── web/                    ✅ 單一實作型 ×2（抓取要不要 key 跟搜尋不一樣）
│       ├── types.py            ✅ [Definition] WebFetcher / WebSearcher / WebPage
│       ├── guard.py            ✅ **SSRF 檢查**：解析成 IP 再判斷，每一跳轉址都重驗
│       ├── extract.py          ✅ HTML → 純文字（標準函式庫，難處在丟掉什麼）
│       ├── http.py             ✅ [Provider]   httpx，三個上限
│       ├── search.py           ✅ [Provider]   Brave API（**沒 key 就不掛**）
│       └── tool.py             ✅ [Consumer]   web_fetch / web_search（內容有邊界）
│
├── plugins/                    # ③ 政策與貢獻者
│   ├── permission.py           ✅ tools/pre-execute listener（ask/allow/read-only）
│   ├── persona.py              ✅ 註冊 prompt section
│   ├── secret_redaction.py     ✅ tools/post-execute 值遮蔽
│   ├── llm_routes.py           ✅ 設定 → ctx.llm 的同步（設定變了就重掛）
│   ├── assistant.py            ✅ 介面助手的自由問答（**沒有工具、不進 log**）
│   ├── datasources.py          ✅ 設定 → ctx.datasource，**還要把工具整組重掛**
│   │                              （工具的 source 是 enum，不重掛模型看到的是舊清單）
│   ├── auto_title.py           ✅ 第一輪後自動命名（**不走 agent 迴圈**）
│   ├── unattended.py           ✅ 無人值守 turn：預先授權 + 收窄 scope + 失敗通知
│   ├── time_context.py         ✅ 告訴模型今天幾號（**不講它會用訓練期的年份查資料**）
│   ├── workspace_context.py    ✅ 告訴模型工作區在哪（**不講它會把路徑讀成兩層**）
│   ├── todo.py                 ✅ 待辦清單（**存在 session log，不是插件變數**）
│   ├── compaction.py           ✅ 什麼時候壓縮（接縫管怎麼摘，這裡管何時摘）
│   ├── tool_result_pruning.py  ✅ turn **中間**修掉舊工具結果（壓縮碰不到的那種爆掉）
│   ├── project_instructions.py ✅ AGENTS.md → prompt（**內容不是模板**，{{x}} 要中和）
│   └── tool_timeout.py         ⬜ tools/execute wrapper
│
├── app/                        # ④ 組裝與對外介面
│   ├── compose.py              ✅ Python 直接組裝（不做 YAML）              113
│   ├── config.py               ✅ AppConfig / RouteSettings                 105
│   ├── cli.py                  ✅ 最小互動 CLI（事件流的消費者）             183
│   ├── wire.py                 ✅ 前後端協定（pydantic）                    130
│   ├── api.py                  ✅ FastAPI + SSE 事件流                      280
│   ├── server.py               ✅ uvicorn 進入點                             80
│   ├── jobs.py                 ✅ 排程 CLI：list / run / serve              175
│   └── skills.py               ✅ 技能 CLI：install / list / remove         265
│
├── skills/                     # 內建技能（跟著程式出貨的 SKILL.md）
│   ├── data-analysis/          ✅ 先看結構、用聚合、比率帶母數
│   ├── report-writing/         ✅ 結論先行、主旨能單獨讀
│   ├── root-cause-analysis/    ✅ 先確認現象、相關 ≠ 因果
│   ├── code-review/            ✅ 正確性優先於風格
│   ├── systematic-debugging/   ✅ 收錄自 obra/superpowers（MIT，已改：附錄化）
│   └── verification-before-completion/  ✅ 同上（原樣）
│
└── eval/                       # ④ 重跑（**用 harness 做的工具**，不是 harness）
    ├── transcript.py           ✅ log → 只留下輸入（減法）                  300
    ├── recorded_tools.py       ✅ 工具替身（tools/execute 短路）            145
    ├── rerun.py                ✅ 建 agent、餵輸入、收新 log                135
    ├── compare.py              ✅ 兩份 Transcript 並排（篩選，不評分）      230
    ├── repeat.py               ✅ 跑 N 次的統計（**分母是次數**，不是 turn） 260
    ├── judge.py                ✅ LLM 評審（**判準必須人寫**，剖析失敗大聲失敗） 280
    └── __main__.py             ✅ list / show / run --repeat N --live       230
```

`eval/` 跟 `app/` **同層**，不是第五層：它依賴 core、接縫與 `app/compose`，而 core
不知道它存在。第 2 節那張表講的是 harness 內部怎麼分層，`eval/` 是站在外面用它的人。
設計見 `rerun-design.md`。

---

## 桌面：`develop/desktop/`（macOS 先做）

```
develop/desktop/
├── src/main.rs        Tauri 外殼：挑空埠 → 確保前端新的 → 起後端 → 開視窗
├── backend.spec       PyInstaller：把後端打成單一執行檔（含技能與前端 dist）
├── backend_entry.py   打包版進入點（告訴後端資料檔解壓到哪了）
├── dev.env            開發時要帶給後端的環境變數（**不放金鑰**）
├── tauri.conf.json    bundle 設定；externalBin 指到 sidecar
└── bin/               PyInstaller 產物（不進版控）
```

⚠️ **殼裡不放業務邏輯。** 之後要換 Electron 或加 Windows / Linux，換的都只有這一層。
五個實跑踩到的坑（`current_dir` 影響程式路徑、setup 裡的 `?` 變 abort、`data:` URL
parse 失敗、PyInstaller 資料檔遮掉同名套件、one-file 的 bootloader 讓 `getppid()` 失效）
記在 `desktop/README.md`。

---

## 前端：`develop/frontend/`

獨立目錄，Vite dev server + `/api` proxy 到 :8000。風格 **glass-wave**（見
`reference/frontend/frontend-style-glass-wave.md`）。

```
develop/frontend/
├── tests/conversation.test.mjs 摺疊與分組的斷言（**不裝框架**，用 vite 帶的 esbuild）
├── tests/assistant.test.mjs    助手該說什麼——**這批測試就是「不用模型」的證據**
├── vite.config.ts              @ 別名、dev proxy、SSE 不緩衝
├── tailwind.config.ts          把 index.css 的 HSL 變數對應成色票
├── nginx.conf                  正式期反代（沿用 reference 的，已含 SSE 設定）
└── src/
    ├── index.css               設計 token（6 色盤 × 深/淺）+ 玻璃/光暈/動畫 utilities
    ├── types/wire.ts           跟 app/wire.py 對應的型別
    ├── lib/api.ts              薄 client（只打同源 /api）
    ├── lib/conversation.ts     事件流 → 畫面節點的**純函數摺疊** + 過程分組
    ├── lib/readiness.ts        現在能不能問？擋不擋輸入框、擋的理由與出路
    ├── lib/assistant.ts        助手的腦：提醒／它正在做什麼／說明搜尋（**純函數，無模型**）
    ├── components/Assistant.tsx     右下角的助手（關掉之後就不再自己跳）
    ├── stores/ui.ts            設定開在哪一頁（助手要能把人直接帶過去）
    ├── components/SessionPicker.tsx  開機選對話（不自動接續上次那個）
    ├── stores/session.ts       SSE 訂閱 + 狀態（zustand）
    ├── stores/theme.ts         淺/深/跟隨系統 + 六個色盤（兩個獨立的軸）
    ├── stores/profile.ts       訪客顯示名稱（只在本機，不送後端）
    ├── stores/dev.ts           開發者模式（**一道門不是一道牆**，密碼在 localStorage）
    ├── components/dev/DevMenu.tsx    右上角橢圓 + 逐顆延遲長出來的泡泡
    ├── components/dev/DevPanel.tsx   接近滿版但留一圈邊的懸浮面板
    ├── components/dev/UnlockDialog.tsx  雙擊側邊欄標題之後問密碼
    ├── components/dev/progress-data.ts  ⚠️ 跟 development-plan.md §3 一起改
    ├── components/dev/pages/          開發進度／執行期資訊／開發者設定
    ├── components/settings/LlmSettings.tsx  路由註冊／測試連線／金鑰（**值只往內走**）
    ├── components/settings/SkillSettings.tsx 技能開關（**預設全關**是安全屬性）
    ├── components/settings/DataSourceSettings.tsx 六種資料來源（欄位由 KINDS 資料驅動）
    ├── components/ScatterText.tsx           標題逐字散入（只在掛載後改變時才播）
    └── components/
        ├── WaveBackground / Sidebar / Header / Composer / Conversation
        ├── SettingsDialog.tsx  左大項右內容；瀏覽器裡的偏好可改、部署決定的唯讀
        ├── ConfirmDialog.tsx   不可逆的事之前擋一下（Esc / 點外面**不能**關）
        ├── ApprovalDialog.tsx  ctx.approval 接縫的網頁那一半
        └── cards/ToolCard.tsx  **依 view.card 分派，不依工具名稱**
```

### 開發者模式

雙擊側邊欄最上方的「harness」→ 輸入密碼（預設 `admin`）→ 主畫面右上角浮出橢圓，點開
往下長出泡泡，每顆泡泡是一個隱藏頁面。旁邊的鎖圖示關閉。

⚠️ **它是一道門，不是一道牆。** 密碼存在 localStorage、由前端自己比對，開 devtools 就
看得到。它擋的是誤觸與「不小心讓客戶看到開發中的東西」，不是未授權存取——而且設定頁
第一段就這樣寫給使用者看。真正的存取控制要等後端有身分驗證。

密碼**不做雜湊**：雜湊會讓它看起來像個安全機制。

### 過程收進一張卡片

一次執行的過程（中間敘述、每一次工具、每一次技能載入）包在一張大折疊卡裡：**跑的時候
展開**讓人看得到進度，**跑完自動收起**只留下答案。

- 判準是**最後一次工具呼叫**：在那之後的 assistant 訊息是答案，之前的全是過程
- 沒有工具呼叫的 turn **不產生卡片**——把一句話包進折疊卡只是多一次點擊
- ⚠️ **使用者碰過就不再自動收起**。沒有這個判斷的話，人在中途點開來看，turn 一結束
  畫面就在他眼前闔上——那比一直開著更煩

分組是 `groupNodes()`，純函數，有測試（`frontend/tests/`）。

### 前端測試：不裝框架

`npm test` = 用 vite already 帶的 esbuild 轉譯 `lib/conversation.ts`，再用 node 跑斷言。
測的是**摺疊**（純函數），不是 React 畫面——畫面要測得靠瀏覽器，那是另一種成本。

多一個 devDependency 換不到東西：這個檔案只需要「跑起來、對答案」。

### 三條前端規則

1. **只打同源 `/api/...`** — dev 靠 Vite proxy、prod 靠 nginx 反代，程式不分環境，不用 CORS
2. **UI 只認識六種卡片，不認識工具** — 後端加一個用既有卡片的新工具，前端一行不用改
3. **`conversation.ts` 是 `derive_messages()` 的前端對應物** — 同一份事件的另一種投影；純函數，所以重連補送走完全一樣的路徑
4. **狀態要講在使用者動手的地方** — 角落一顆「一切正常」的燈是裝飾；能不能問講在輸入框上，不能問就鎖起來並說出「壞了什麼、為什麼、怎麼修」

### 懸浮版面（`.glass-float`）

側邊欄與輸入框是浮在背景漸層上的卡片，不是貼齊邊緣的方框。三件事互相依賴，改一個
就要一起看：

| 位置 | 做了什麼 | 拿掉會怎樣 |
|---|---|---|
| `App.tsx` | 外層 `p-3 gap-3` | 卡片周圍沒空隙，陰影無處可落，退回方框 |
| `Composer.tsx` | `absolute` + `pointer-events-none` 外框 | 外框會擋住底下對話區的捲動與點選 |
| `Composer.tsx` | 位移用 `top` 百分比 + `translateY`（空對話置中 ⇄ 有內容靠底） | 用 `bottom-0` ⇄ `top-1/2` 是換定位基準，不會補間，會直接跳 |
| `Composer.tsx` | 置中與否看**session 摘要的事件數**，不只看 `nodes.length` | 開啟既有對話時 SSE 還沒補送完，輸入框會先彈到中間再滑下來 |
| `Conversation.tsx` | 底部 sentinel `h-28` | 捲到底時最後一則訊息躲在輸入框底下（`scrollIntoView` 對齊的是 sentinel 下緣，不是容器的 padding） |

Header 刻意沒有底色與底線——一條橫貫的實心橫槓會把版面切回方框。

### 深色模式與色盤

**兩個獨立的軸**：`data-theme` 決定明暗、`data-palette` 決定色相，相乘。六個色盤
（`wave` `ember` `forest` `ocean` `rose` `slate`）各有淺色與深色版本，`:root` 就是
`wave`，所以它不需要任何規則。

- 色盤**只覆寫真的會變的**——`--success` / `--warning` / `--destructive` 是語意色，跨色盤不變，否則「紅色代表危險」這個共識會被色盤打壞
- 色票圓形的顏色**只寫在 CSS**（`.palette-swatch[data-palette=…]`）。讓 TS 再抄一份色碼就會有兩個真相
- 換色盤是**待選 + 按儲存**（換深淺色是即時的）——整個畫面的顏色都動，按一下就全變會讓「我只是想看看」變成一次不小心的決定

**深淺色只差 `index.css` 裡的一組變數**，沒有用 Tailwind 的 `dark:` 變體。所以：

- **元件裡不准出現 `bg-white`** — 深色下會變刺眼亮斑。要「浮在玻璃上的一層」就用 `bg-surface/xx`
- 例外都有註解：錯誤吐司的 `text-white`（底色是飽和紅）、對話框遮罩的 `bg-black/30`（遮罩兩邊都該是黑的）、終端機輸出的深色底（終端機本來就長這樣）
- **圖示可以用固定色階（`text-sky-500`），文字不行** — 六種卡片的色相是裝飾性的；badge 上的字必須用 `--warning` 這類 token，深淺才各有夠用的對比
- `--blob-blend` 深色要 `screen`，`multiply` 會把光暈壓成全黑
- `color-scheme` 要跟著設，否則原生捲軸在深色下是亮灰色的

| 陷阱 | 做法 |
|---|---|
| 載入時閃一下白畫面／預設色 | `index.html` 的 **inline script** 在 React 掛載前寫好 `data-theme` 與 `data-palette`（鍵名與色盤清單和 `stores/theme.ts` 共用，改一邊要改兩邊） |
| 使用者晚上把系統切深色，網頁不跟 | 只有**按過切換鈕**才寫 localStorage；沒選過時掛 `matchMedia` listener 即時跟 |

### ⚠️ SSE 最容易壞的兩處

| 位置 | 症狀 | 設定 |
|---|---|---|
| Vite dev proxy | 逐字輸出被緩衝到 turn 結束才一次吐 | `vite.config.ts` 的 `cache-control: no-transform` |
| nginx（正式） | 同上 | `proxy_buffering off` + 長 `proxy_read_timeout` |

---

## ⚠️ 一個層級決定：對話詞彙住在 `core/`

`Message` / `ContentBlock` / `TokenUsage` 放在 **`core/message.py`**，不是 `seams/llm/`。

因為 `core/session` 需要它們（`user/message` 事件的 data 就是一則 Message），而
**core 不能往下游 import**。

分界是：

| 住在 | 是什麼 |
|---|---|
| `core/message.py` | **訊息詞彙** —— Message / ContentBlock / TokenUsage |
| `core/conversation.py` | **對話詞彙** —— ToolSchema / LlmRequest / StreamChunk / 組裝器 / LlmError |
| `seams/llm/` | **接縫** —— LlmAdapter / LlmCapabilities / LlmRegistry / providers |

關鍵：迴圈需要**型別**，但它拿服務是靠 `ctx.llm` 這個 **key**，不需要 import 註冊表的類別。所以型別在 core、接縫在 seams，依賴方向沒有反過來。

dsh 也有同樣的依賴（`dsh-session` 依賴 `dsh-llm` 的型別），它把兩者放同一個套件；
我們按層拆開。

---

## 接縫目錄的內部規則

三個角色放在同一個目錄，因為規則是**三角色齊全才算接縫**——放在一起，少一個一眼看得出來。

```
tool.py (Consumer) ──→ types.py (Definition) ←── local.py (Provider)
```

**Provider 和 Consumer 互不 import。** 這是「換 provider 不用改工具」的結構保證。

`approval/` 沒有 Consumer 是允許的——它的消費者是 `core/tools` 的管線本身（一個套件可以擁有多個角色）。

---

## `plugins/` 存在的意義

**它是架構正確性的試紙。** 如果某個政策必須改 `core` 才寫得出來，代表擴充點設計漏了。

---

## 還沒做的

| 不做 | 之後放哪 |
|---|---|
| **持久化**（現在關掉就沒了） | `seams/persistence/` |
| YAML 組裝 / profile / bundle | `app/compose.py` 演化成 loader |
| Compaction | `seams/compaction/` |
| Subagent | `seams/subagent/` |
| Sandbox（Docker / 遠端） | 換 `ExecutionWorld` + `seams/fs`、`seams/shell` 的新 provider |
| 桌面操控 | `seams/desktop/` |

**每一個都是「加一個目錄」，不是「改 core」。**

---

## 測試

```
develop/tests/
├── core/       每個 core 模組一個檔
├── seams/      Definition 契約測試 + Provider 測試
├── eval/       重跑：抽輸入的減法、工具替身、匯出↔匯入 round-trip
│            （技能在 seams/test_skill.py：漸進揭露、預設全關）
└── e2e/        ✅ 垂直切片：一個完整 turn、持久化跨重啟、LLM 路由、**無人值守授權**
（共 713 個測試）
```

e2e 用 `seams/llm/replay.py` 讀事先錄好的串流——不用 API key、跑得快、結果穩定。

`develop/tests/fixtures/buggy_cart/` 是給**真實模型**用的手動測試 fixture（三個 bug，見它的 README）。

## ⚠️ SSE 的測試分兩層

httpx 的 `ASGITransport` **會把 response body 緩衝完才回傳**——對永不結束的 SSE 就是死鎖。所以：

1. **邏輯**：直接驅動 `event_stream()`（它收 `is_disconnected` callable 而不是整個 `Request`，就是為了這個）
2. **線路**：起一個真的 uvicorn，證明串流在真實傳輸上是逐格送的

**缺了第 2 層，第 1 層可能全過而產品是壞的**（例如整包緩衝，變成等 turn 結束才一次吐出來）。
