# DeepSeek Harness 架構解說

> 對象：想自建 harness 的開發者。基於 `reference/deepseek-harness` 原始碼與文件整理。
> 版本狀態：developer preview，官方明說會有破壞性變更。

---

## 0. 一句話總結

DeepSeek Harness（`dsh`）把「agent 該有的每一件事」都拆成插件，掛在 Cordis 這個插件框架的一棵 context 樹上。**沒有特權核心**——連 agent loop 本身、模型轉接器、工具註冊表、對話紀錄，都是可以被設定檔換掉的插件。

規模參考：約 50 個套件群組、2300+ 個 TypeScript 檔、52 個模型可見工具、約 30 個能力接縫。

---

## 1. 三個必須先懂的觀念

### 1.1 Cordis：插件 + 服務 + 事件

Cordis 是底層框架，五個概念：

| 概念 | 白話 |
|---|---|
| **Plugin** | 一個有 `apply(ctx)` 的物件或 Service 子類 |
| **Context (`ctx`)** | 服務的容器。服務佔用一個固定 key，例如 `ctx.tools`、`ctx.llm` |
| **`inject`** | 宣告我需要哪些服務。Cordis 等這些服務出現才啟動我——**啟動順序用依賴表達，不用手寫開機序列** |
| **Typed Events** | 用 TypeScript declaration merging 宣告事件名稱，四種派發模式 |
| **Effect** | 所有註冊都透過 `ctx.effect()` / `ctx.on()`，回傳 disposer，插件卸載時自動反向拆掉 |

四種事件派發模式：

| 模式 | 會等？ | 有回傳值？ | 用途 |
|---|---|---|---|
| `emit` | 否 | 否 | 純通知 |
| `waterfall` | 否 | 是 | **around middleware**，可攔截/改寫/短路 |
| `parallel` | 是 | 否 | 全部並行跑完再繼續（例如持久化 flush） |
| `serial` | 是 | 是 | 依序跑，可等待 |

**Waterfall 是整個架構的靈魂。** listener 收到 `(...args, next)`：
- 呼叫 `next()` → 委派給下一個 listener，值透過 `next()` 的回傳往上傳
- 不呼叫 `next()` 直接 return → **短路**，我就是最終決定者

這讓「policy 插件」可以插在任何環節而不用改主流程。

### 1.2 一切皆插件

沒有 core 可以 patch。要擴充就在旁邊掛一個插件。連 `agent-loop`（真正的 agent 迴圈）都只是實作了 `Agent` 介面的一個插件，其他插件依賴的是抽象的 `dsh-agent`，不是 `dsh-agent-loop`——所以迴圈本身可換。

### 1.3 能力接縫（Capability Seam）

這是 dsh 最值得學的設計。一個「能力」由**三個角色**組成，缺一不成立：

```
Service Definition  →  宣告介面，擁有 ctx.<key>（抽象類別，不是 TS interface）
Service Provider    →  實作它
Consumer            →  使用它（通常是模型可見的工具）
```

範例（`packages/shell`）：

```
dsh-shell          (Definition)  ctx.shell
  ├─ dsh-bash-local     (Provider) 本機執行
  ├─ dsh-bash-sandbox   (Provider) 沙箱執行
  └─ dsh-pwsh-local     (Provider) PowerShell
dsh-tool-bash      (Consumer)   模型看到的 bash 工具
```

**為什麼重要**：換一個 provider 就換掉整個產品行為。把 `ctx.fs` 和 `ctx.subprocess` 指到遠端沙箱（E2B），bash、PTY、LSP **全部跟著搬到遠端**，因為它們都經由同一組接縫執行。不需要為每個工具做遠端分支。

---

## 2. 執行主軸：Turn 與 Step

### 名詞

- **step** = 一次模型請求 + 它呼叫的工具
- **turn** = 零到多個 step。從「認領第一筆輸入」開到「沒有任何事欠著」為止
- **round** = 外層 policy 迴圈（例如 goal round、Ralph round），不等於 turn

### 完整流程

```
turn/start
  claim  ← 從 inbox 認領 next-step 輸入 + 一則排隊訊息
  組裝 prompt sections + tool schemas
  → agent/pre-step  (waterfall)   ── reject | enter(messages)
     被拒 or 改寫成空 → 開了 turn 但不花 step，仍寫入 log
     step/start
     把 entered messages 寫成 user/message
     從 log 推導模型 history（deriveMessages）
     agent/request (waterfall) → llm/stream (waterfall)
       → assistant/chunk*  → assistant/message
     tool/call*
       → tools/pre-execute → tools/execute → tools/post-execute → tool/result*
     step/end
     還欠工具結果，或又有新輸入 → 再 claim → 下一個 step
  → agent/turn-stopping (serial)
turn/end
```

### 兩種事件域

| 域 | 例子 | 特性 |
|---|---|---|
| **Session events**（持久） | `turn/*`, `step/*`, `user/message`, `assistant/*`, `tool/*` | 寫進 append-only log，重載後還在 |
| **Agent events**（活的） | `agent/pre-step`, `agent/request`, `agent/status`, `agent/turn-stopping` | 只在執行期存在，是攔截點 |
| **Capability events** | `fs/*`, `tools/*`, `telemetry/*` | 掛政策到接縫上，不需要 import loop |

### Inbox：輸入的統一入口

Agent 有**一個 inbox、兩條佇列**：

```ts
type InboxTarget = 'next-turn' | 'next-step'
```

四個投遞方法：

| 方法 | 目標 | 會叫醒 driver？ | 用途 |
|---|---|---|---|
| `followup(msg)` | next-turn | ✅ | 一般使用者提問 |
| `steer(msg)` | next-step | ✅ | 中途轉向，最近的 step 就吃掉 |
| `inject(msg)` | next-step | ❌ | 注入 context（檔案變更通知、skill 內容、AGENTS.md），等別人叫醒才生效 |
| `send(msg, target, wakeup)` | 自選 | 自選 | 上面三個的底層 |

**設計要點**：`inject` 不叫醒 driver，避免注入 context 本身變成觸發 agent 工作的原因。

### 主要攔截點

| 事件 | 模式 | 你能做什麼 |
|---|---|---|
| `agent/pre-step` | waterfall | 決定模型看到什麼。可 reject（不開 step）或改寫整批訊息。壓縮、hooks、plan mode、重複工具提醒都掛這裡 |
| `agent/request` | waterfall | 換掉呼叫設定（provider/model/取樣參數）。**不能改訊息**——模型可見內容必須走 log |
| `agent/request-error` | waterfall | 請求失敗時接手。回 `{ kind: 'retry' }` 表示我處理了；`undefined` 表示失敗定案 |
| `agent/turn-stopping` | serial | turn 要收尾了。想繼續就呼叫 `agent.steer(...)`——**用資料決定，不用 listener 順序決定** |

最後這條是很漂亮的設計：listener 不直接回傳「要不要繼續」，而是丟一則 steering 進 inbox，機器再重讀 inbox。有東西就再跑一個 step，沒有就收工。因此**listener 註冊順序不影響結果**。

---

## 3. Session Log：唯一真相

### 核心不變式

> **Model-visible ⟺ logged**
> 任何進到模型請求的東西，都必須能從 session log 重建。runtime invariant 會 assert 這件事。

所以：**要加一種新的模型可見輸入，就必須加一個新的 session event。**

### 資料模型

`Session` = 一條 append-only 的 `SessionEvent` 陣列。模型的 message history **不儲存**，是用 `deriveMessages()` 從 log 推導出來的。

```ts
type SessionEvent = {
  type: K                 // 判別標籤
  seq: number             // 單調遞增，seq === log.length（連續，不可跳號）
  time: number
  data: SessionEventMap[K]
  ignorable?: true        // 讀不懂這個 type 時可否安全跳過
} & (K extends SurfaceEventType ? {
  sourceEventSeqs?: number[]   // 這個事件引用了哪些更早的事件
  surfaceOp?: SurfaceOp        // 怎麼加入 surface
} : {})
```

核心事件（12 種，可被插件擴充）：

```
turn/start  turn/end  step/start  step/end
user/message  assistant/chunk  assistant/message
tool/call  tool/result
todo/write  request/header  request/context  session/end-seed
```

### Surface：只有三種事件會變成訊息

```ts
type SurfaceEventType = 'user/message' | 'assistant/message' | 'tool/result'
```

只有這三種能帶 `surfaceOp`：

```ts
type SurfaceOp =
  | 'append'                                    // 一般追加
  | { op: 'replace'; start: number; end: number }  // 取代一段範圍（壓縮用）
```

**壓縮就是一次 `replace`**：新的摘要 `user/message` 宣告取代 seq 100~350 的所有 surface 節點，`sourceEventSeqs` 列出被遮蔽的節點。原始事件**沒有被刪除**，只是不再出現在推導出的 history 裡。所以：

- 人看的逐字稿 → 讀 log 裡 append 來源的事件（看得到完整原文）
- 模型看的 history → 讀 surface（看到的是摘要）

同一份 log，兩種投影。這比「另存一份壓縮後的 history」乾淨太多。

### 其他關鍵設計

- **`request/header`**：每次請求的完整信封（call config + system prompt + tool schemas）都寫進 log，所以「每個請求都是 log 的純函數」，可完整重現。
- **`assistant/chunk` 必須逐一保存**：token 級重播與 UI 保真。seq 必須連續，backend 不可過濾掉 chunk。
- **`session/end-seed`**：標記 seed（resume/fork/replay）的結尾。因為 seed 歷史和本次執行的寫入在位元組層級一模一樣，沒有這個標記就無法分辨「上次崩在壓縮中途」和「現在正在壓縮」。
- **`append()` 會 runtime 驗證 JSON 可序列化**，壞事件在寫入點就爆，不會拖到 backend flush 才爆。
- **Fork**：`ctx.sessions.fork(source, boundary?, childId?)`。boundary 必須落在 turn 外，不會靜默裁切。

---

## 4. 工具執行管線

```
模型輸出 tool-call block
  ↓
tool/call 事件（執行前就寫 log）
  ↓
tools/pre-execute (waterfall)    ── allow | deny | ask     ← hooks、權限、沙箱政策
  ↓
ctx.approval 一次性詢問（ask 時）  ── 沒有 approval 服務 = 直接拒絕（fail closed）
  ↓
註冊的 monotonic guards          ── 只能拒絕或棄權，不能放行
  ↓
tools/execute (waterfall)        ── around dispatch：timeout、retry、metrics
  ↓
tool 的 execute() 本體
   └─ 檔案類工具會經 fs/write-intent、fs/edit-intent
  ↓
tools/post-execute (waterfall)   ── accept | 改寫 | block（把錯誤回饋當結果）
  ↓
registry 正規化（丟出的例外 → isError）
  ↓
ToolDefinition.finalizeContent   ── 最後的 content-only 修飾，必須同步且不可 throw
  ↓
tools/result (emit)              ── 凍結的權威結果，只能觀察
  ↓
tool/result 事件（寫 log）
```

### 三個 Decision 型別

```ts
type PreToolDecision  = { kind: 'allow' } | { kind: 'deny'; reason } | { kind: 'ask'; reason? }
type PostToolDecision = { kind: 'accept'; content?|value? ; additionalContexts? }
                      | { kind: 'block'; feedback; additionalContexts? }
type ToolGuard = (exec) => string | undefined   // 回字串 = 拒絕；undefined = 不表態
```

### 關鍵設計取捨

**Guard 沒有 allow**。這是刻意的：guard 只能減少權限，不能增加。因此**listener 順序不可能把拒絕變成放行**——安全性不依賴註冊順序。

**參數不可改寫**。`PreToolDecision` 沒有 rewrite 選項，因為 log、稽核、UI、實際執行必須看到同一份參數。要改就 deny 並說明。

**post-execute 可改 content 或 value，不能兩者都改**。改 content = 展示層政策；要藏值就用 block。

### 並行執行

```ts
type ToolExecutionMode = { kind: 'parallel' } | { kind: 'exclusive' }
```

工具用 `isConcurrencySafe(args)` 自我宣告。**只有明確回傳 `true` 才並行**——未宣告、丟例外、回傳非 `true` 一律視為 exclusive（fail closed）。loop 用這個分類做 barrier + 有界 rolling pool。

### 工具定義

```ts
interface ToolDefinition extends ToolSchema {
  output: {                        // 強制的正規輸出宣告
    schema: JsonSchemaNode
    render(args, value): ContentBlock[]        // 純投影 → 模型看到的內容
    presentationMeta?(args, value): JsonValue  // 純投影 → UI 用
  }
  execute(args: unknown, exec: ToolRunContext): Promise<unknown>
  finalizeContent?(exec, result): ContentBlock[] | undefined
  timeoutMs?: number
  isConcurrencySafe?(args): boolean
  presentCall?(args): ToolCallView | undefined          // UI：進行中的卡片
  presentResult?(args, result): ToolResultView | undefined  // UI：完成的卡片
}
```

`presentCall` / `presentResult` **必須是 args 的純函數**，因為 UI 在即時串流和 log 重播時都會呼叫它們。卡片種類：`generic` / `terminal` / `diff` / `search` / `read` / `web`。

**「工具的 UI 呈現意圖是設計的一部分，要一開始就決定」**——這是 repo 的明文規範。

---

## 5. System Prompt 組裝

`ctx.systemPrompt` 是註冊表，每個 step 前組裝一次。四種註冊：

| 註冊 | 內容 |
|---|---|
| `section(...)` | 一段 prompt。有 `order`（`-100` 是 harness 身分、`0` 是 persona、`100-199` 是工具指引） |
| `context(...)` | 動態 context。會物化成持久的 user-role 快照（因為 model-visible ⟺ logged） |
| `tools(provider)` | 貢獻本次組裝可見的 tool schemas |
| `variable(name, provider)` | `{{變數}}` 插值 |

`complete: true` 的 section 表示「我就是完整的 system prompt」——組裝照樣跑完 waterfall（工具、context、變數仍要解析），最後再把這段還原成唯一的 section。兩個 complete 就報錯。

**section 是靜態的、context 是動態的**：section 進 system prompt，context 進對話 log（因為它會變，必須被記錄）。

---

## 6. Scope：每個 Agent 自己的世界

註冊分兩層，**扁平的兩層，不繼承**：

- **global**：所有 agent 看得到
- **scoped**：只屬於一個 scope key（慣例：活的 `Agent` 物件就是自己的 key）

```ts
type ScopeKey = object   // 用物件identity 比較，framework 不看內容
```

三個機制：

| 機制 | 行為 |
|---|---|
| **shadowing** | 最specific 者勝。scoped 的同名工具/section/變數，在該 scope 內取代 global 版本 → 這就是「每個 agent 不同 persona / 不同工具變體」的實作 |
| **restriction** | `tools.restrict({ allow?, deny? })` 過濾 **global** 工具集；多個 restriction 取交集；scope 自己註冊的工具豁免。被過濾掉的工具**在 prompt 裡消失且拒絕執行**，和不存在完全一樣 |
| **setup window** | `CreateAgentOptions.setup`——scope 和 agent 物件已存在，但 agent/session 尚未發布、`agent/session-start` 尚未觸發、第一個 prompt 尚未組裝。**只註冊，不驅動** |

**lineage 是資料，不是 scope 結構**：parent/child 關係用 `parentSession`、`delegationDepth` 這些欄位表達，永遠不影響可見性。子 agent 不會繼承父 agent 的 scoped 註冊。

`agent.ctx` 一個事實驅動兩件事：**scope 可見性 + scope 生命週期**。透過它註冊的東西，agent 消失時自動拆掉。

---

## 7. 能力接縫全圖

約 30 個接縫。挑重點：

| `ctx` key | 角色 | 實作 | 說明 |
|---|---|---|---|
| `ctx.llm` | seam | deepseek / pi-ai / replay | 模型轉接器註冊表 |
| `ctx.sessions` | core | — | append-only log + in-memory store |
| `ctx.systemPrompt` | core | — | prompt 組裝 |
| `ctx.tools` | core | — | 工具註冊表 + 執行管線 + Code Mode 傳輸 |
| `ctx.agents` | core | — | 活的 agent handle、create/resume factory |
| `ctx.agentLoop` | bundle | — | **唯一**的具體 loop 實作 |
| `ctx.fs` | seam | local / sandbox / e2b | 檔案系統 |
| `ctx.subprocess` | seam | local / e2b | 行程。bash、PTY、LSP、外部 subagent 都經它 spawn |
| `ctx.shell` | seam | bash-local / bash-sandbox / pwsh | shell 執行器 |
| `ctx.sandbox` | seam | sandbox-local | 呼叫者交出要 spawn 的 argv，backend 包起來 |
| `ctx.terminals` | seam | terminal-bash | 常駐 PTY |
| `ctx.approval` | seam | acp | 一次性權限決定。**沒有 provider = fail closed** |
| `ctx.subagents` | seam | spawn / fork / acp / codex / claude-code / dsh-sdk | **多 provider 並存**，按名稱註冊 |
| `ctx.compaction` | seam | basic | 壓縮 |
| `ctx.sessionPersistence` | seam | jsonl / sqlite | 持久化 |
| `ctx.codeRuntime` | seam | worker-thread | 跑模型寫的程式 |
| `ctx.workflowEngine` | seam | worker-thread | workflow 腳本引擎 |
| `ctx.web` | seam | exa / perplexity / deepseek / http-fetch | 搜尋與抓取 |
| `ctx.spillStore` | seam | local | 過大的工具輸出存檔，回傳定位器 |
| `ctx.jobs` | seam | local | 背景工作註冊表 |
| `ctx.skills` | seam | filesystem / badge | skill 目錄 |
| `ctx.lsp` | seam | local | 語言伺服器，**只開放四種正規操作**，沒有協定逃生口 |
| `ctx.commands` | core | — | 人類 slash 指令（不經過模型） |

**注意 `ctx.subagents` 是少數允許多 provider 並存的接縫**（和 `ctx.llm`、`ctx.web` 一樣是註冊表模式），而 `ctx.shell`、`ctx.compaction` 是單一實作模式。這個區別要在設計介面時就決定。

---

## 8. 怎麼組裝起來：Profile / Bundle / Patch

一個跑起來的 `dsh` 是一棵**在開機時按層疊出來的插件樹**。

```
Profile（存在 Harness home 的具名組合）
  ├─ 列出要疊哪些 bundle
  ├─ 放它自己安裝的 out-of-tree 插件
  └─ 有自己的 cordis.patch.yml
```

**疊加順序**（從空的 entry list 開始）：

```
1. profile 列出的每個 bundle，照順序
2. profile 的 cordis.patch.yml
3. home 層級的 cordis.patch.yml
4. --patch 命令列 overlay
```

Patch 用 **id 定位一列，整份取代它的 config**（不是 merge），或插入新列。

出貨的 bundle：

| Bundle | 內容 |
|---|---|
| `dsh-base` | 每個 profile 的第一層：模型轉接器、工具、持久化、沙箱與核可政策、設定、憑證、遙測 |
| `dsh-web-app` | 瀏覽器應用 |
| `dsh-headless` | 一次性執行器，完全沒有 server |

看實際開出來的樹：

```sh
dsh --profile web --dump-config
```

印出來的任何一列，都能被你自己的 patch 換掉。

設定檔片段長這樣（`packages/bundle/base/cordis.patch.yml`）：

```yaml
- insert:
    - id: llm
      name: '@deepseek-ai/dsh-llm'

    - id: agent-default-model
      name: '@deepseek-ai/dsh-agent-default-model'
      config:
        provider: deepseek-official
        model: deepseek-v4-flash

    - id: session-persistence-jsonl
      name: '@deepseek-ai/dsh-session-persistence-jsonl'
      config:
        root: !!js dshHomePath('sessions')
```

`!!js`（不是 `!js`）可在 plugin `config` 和 `disabled` 欄位寫運算式。其他 metadata 保持字面值。

**`agent-presets`** 更進一步：每個 session 可以掛一份 preset `cordis.yml`，在 agent 建立時 mount 到該 agent 的 scope 底下。子 agent 用 `composeFrom(childCtx, parentCtx)` **綁到父 agent 完全相同的那個 composition 實例**——不是用 id 重新解析，因為檔案可能已被改過，重新解析會給子 agent 一個和父 agent 歷史不同世代的組合。

---

## 9. 特色功能（可借鏡的點子）

### Code Mode（`run_code`）

模型不逐一呼叫工具，而是**寫一段 TypeScript 程式**，程式裡 `await tools.name(args)`。

```
mode: 'native'  → 一般工具呼叫
mode: 'code'    → run_code 是註冊表唯一的 wire 貢獻，其他工具以 SDK 宣告出現在 system prompt
mode: 'both'    → 兩者並存
```

關鍵：**子呼叫仍然完整走過守衛管線**。每個子呼叫帶父 token、記 `tool/code-dispatch` 事件、拒絕會變成 binding rejection。而且子呼叫不帶 `additionalContexts`，保持 call/result 相鄰。

「只有你 print 或 return 的東西會回來——請自行篩選」——這句話本身就是 context 管理策略。

### Spill

工具輸出太大時，`tools/post-execute` 的 spill-policy 把全文存到檔案，回給模型一個定位器 + 取回提示。模型可見的只有預覽，完整內容在磁碟上。

### Compaction

`dsh-compaction-basic` 掛兩個點：
- `agent/pre-step` → 推導請求前偵測壓力
- `agent/request-error` → 只處理明確的 context overflow

觸發後：先選擇性剪裁 tool result，再做摘要選擇。壓縮用 log-recorded lock（`compaction/start` … `compaction/end`）包住整個操作，**最後才釋放鎖**——中途崩潰會留下孤兒鎖（可偵測），而不是一個謊稱「壓縮完成了」的 end。

### Subagent

六種 provider 並存：in-process spawn、in-process fork、ACP、Codex、Claude Code、dsh SDK。同一個 `subagent` 工具介面，背後可以是「新開一個子 agent」到「委派一個 turn 給另一個產品」。

能力用兩種方式發現：
- **start-time 能力** → 靜態 descriptor，服務在 `start()` 前檢查，不支援就**大聲拒絕**（`UNSUPPORTED_CAPABILITY`），絕不「接受了然後忽略」
- **continuable 能力** → 用 optional method 的存在與否表達，TypeScript narrowing 就是發現機制

### Ralph Loop

一個模型可見的工具政策：對著不可變的目標，反覆開**全新的子 session**。每一輪不繼承任何對話，跨輪狀態靠兩樣東西傳遞：
1. 共享的 workspace（權威來源）
2. 一份有界的結構化 **handoff**（status / summary / evidence / next steps / blocker）

### Hooks 橋接

`dsh-hooks-claude-code` 和 `dsh-hooks-codex` 把 Claude Code / Codex 的 hook 協定橋接進來，掛在 `agent/pre-step`、`agent/session-start`、`agent/turn-stopping`、`tools/pre-execute`、`tools/post-execute` 上。**別人的 harness 生態可以直接接進來。**

### Goal / Plan mode

- **Goal**：附在既有 session 上的持久完成目標，有 `active`/`paused`/`blocked`/`complete` 相位和輪數上限。**它是狀態，不是排程器**，session log 仍是唯一真相。goal activation 刻意**不進持久重播**——resume 或 fork 後必須有人類重新授權才會自動繼續工作。
- **Plan mode**：把「計畫」變成 logged state，`exit_plan_mode` 工具送出計畫等待核可。

---

## 10. 值得抄的工程規範

這些是 `AGENTS.md` 裡的明文規則，很多是踩過坑才會寫下來的：

| 規則 | 為什麼 |
|---|---|
| **註冊即 effect** | 每個貢獻都經 `ctx.effect()` / `ctx.on()`，`register()` 回傳 disposer。HMR、重載、拆卸才能可預測地反捲 |
| **Model-visible ⟺ logged** | 有 runtime invariant 在 assert |
| **Waterfall listener 必須呼叫 `next()`** | 不呼叫就是短路，是明確的語意而非疏忽 |
| **判別標籤要 switch** | 封閉聯集結尾用 `assertNever`；可合併擴充的聯集要有文件化的 default 分支 |
| **錯誤設定要大聲失敗** | 能自足檢查的在載入時爆，否則在最早可解析的點爆。**絕不靜默跳過缺失的引用** |
| **跨界 ID 要 branded** | `Branded<B>`，不用裸 `string`。`SessionId` 不能傳到要 `CallId` 的地方 |
| **同行程 typed 邊界要信任 TypeScript** | 只在 parser/config、佇列、模型/工具 JSON、持久化/檔案、worker、行程、wire 這些真邊界做 runtime 驗證。其他地方加防禦是浪費 |
| **插件裡不准有寫死的可調參數** | 隨部署變動的選擇必須是可從 cordis.yml 改的 `Config` 欄位。`DEFAULT_*` 常數不算可設定 |
| **邊界上明確 > 隱含** | 預設值是實作裡明確的 `resolve(request): Spec` 步驟，不是 `run()` 裡藏一個 `?? default` |
| **空的 catch 必須說明它吞了什麼** | 而且 `try` 只放一個 statement |
| **測試描述行為，不描述正確性** | 行為過時了就連測試一起改，在 PR 裡解釋為什麼 |
| **非瑣碎變更必須附 Agent Note** | `.agents/notes/`。已歸檔的 note 是凍結的，不可編輯也不可當作現行權威 |

還有一整套自動化閘門：`gen-doc-graphs`（架構圖從原始碼產生）、`verify-cordis-catalog`（API 文件必須和原始碼同步）、`verify-export-jsdoc`、`verify-type-equiv`（文件裡的型別區塊必須和原始碼一致）、100% per-file coverage、跨檔案複製偵測。**文件本身是被 CI 驗證的產物。**

---

## 11. 需要留意的取捨

老實說幾個代價：

1. **複雜度很高**。50 個套件群組、30 個接縫，一個小功能要碰 Definition/Provider/Consumer 三個套件。對小專案是過度設計。
2. **綁定 Cordis**。整套設計的表達力來自 Cordis 的 context/service/waterfall/effect。抄設計可以，但要嘛 vendored Cordis（他們自己就是這樣做的，`vendor/` 底下鎖 SHA），要嘛自己實作一個等價的核心。
3. **Waterfall 的順序敏感度**。他們用「guard 沒有 allow」「turn-stopping 用資料決定」等技巧把順序敏感性壓到最低，但 `pre-execute` 這類仍然有順序影響。
4. **明說會破壞相容**。`SESSION_FORMAT_VERSION` 目前是 `0`，沒有相容承諾，backend 直接拒絕舊格式。
5. **文件量巨大**。9000+ 行 docs，且是雙語的（en/zh 成對 + i18n yaml）。維護成本不低，但可讀性極好。

---

## 12. 對照：dsh vs Claude Code / Codex

| 面向 | dsh | Claude Code / Codex |
|---|---|---|
| 擴充模型 | 插件掛進 context 樹 | hooks + MCP + skills + subagents |
| 對話狀態 | event-sourced append-only log，history 是推導出來的 | transcript 檔 |
| 工具政策 | 三段 waterfall + monotonic guard | permission modes + hooks |
| 換執行環境 | 換 `ctx.fs` / `ctx.subprocess` provider，全部工具跟著搬 | sandbox 設定 |
| 子 agent | 六種 provider 的接縫 | Task tool + agent 定義檔 |
| 組裝 | profile / bundle / patch 分層 | settings.json 分層 |

dsh 明確橋接了 Claude Code 和 Codex 的 hook 協定，也把它們當作 subagent provider——它把自己定位成**可以吃掉別人生態的底層框架**。

---

## 附錄：關鍵檔案位置

```
docs/architecture.md              主架構（先讀這份）
docs/cordis-primer.md             Cordis 五個概念
docs/glossary.md                  名詞的唯一定義
docs/agent-lifecycle.md           turn/step 時序圖（自動產生）
docs/tool-execution-pipeline.md   工具管線流程圖（自動產生）
docs/capability-seams.md          全部接縫的圖與表（自動產生）
docs/event-producer-consumer.md   每個事件的生產者/消費者矩陣（自動產生）
docs/subsystems/*.md              每個子系統的詳細型別與 API
docs/cookbook/*.md               「怎麼加一個 X」的步驟指南
AGENTS.md                         工程規範（= CLAUDE.md 的 symlink 目標）

packages/core/session/            log 與 surface
packages/core/tools/              工具註冊表與管線（1946 行）
packages/core/agent/              Agent 介面與 agent/* 事件
packages/core/agent-loop/         唯一的具體 driver（agent.ts 496 行）
packages/core/system-prompt/      prompt 組裝
packages/core/scope/              scope 原語（無服務的純函式庫）
packages/bundle/base/cordis.patch.yml   實際的組裝設定
```
