# 學習履歷

記錄學習過程的知識點與問答。未來回來查用。

**學習路徑**：① Cordis 四機制 → ② 能力接縫 → ③ Session Log 與 Surface → ④ Turn/Step 與 Inbox → ⑤ 工具管線 → ⑥ Scope → ⑦ 組裝 → ⑧ 特色功能

---

## 步驟 1：Cordis 四機制 ✅

**日期**：2026-08-15

### 知識點

| 機制 | 一句話 |
|---|---|
| **Service** | 用 `ctx.<key>` 找實作，不用 import 找實作。換實作不用改呼叫端 |
| **inject** | 宣告需要哪些服務，Cordis 等它們出現才啟動 → **啟動順序用依賴表達，沒有開機序列** |
| **Events** | 四種派發：`emit`(不等/無回傳)、`waterfall`(around middleware)、`parallel`(等全部)、`serial`(依序等) |
| **Effect** | 每個註冊回傳 disposer → HMR、per-agent 世界、rollback 全部變免費 |

### Waterfall 的兩種語意

```python
async def listener(payload, next_):
    if 我要攔截:
        return DENY          # 不呼叫 next() = 短路，我說了算
    return await next_()     # 呼叫 next() = 委派，值往上傳
```

dsh 把「必須呼叫 `next()` 才算委派」列為硬性規則。

### 為什麼 effect 這麼重要

一個事實同時驅動兩件事：**scope 可見性 + scope 生命週期**。透過 `agent.ctx` 註冊的東西，agent 死掉時自動消失 → per-agent 工具集幾乎免費。

dsh 對 disposer 的 **identity** 很講究：必須 yield 那個確切的函式，不能包 wrapper，否則 composite effect 的巢狀拆卸順序會壞掉（會變成平行 sibling，導致 agent 還在跑最後一個 turn 就被註銷）。

### 待釐清

- （無）

---

## 步驟 2：能力接縫

**日期**：2026-08-15
**狀態**：進行中

### 知識點 2-1：三個角色 ✅

```
Definition (ABC)  定義「做什麼」——擁有 ctx.<key>、詞彙型別、事件、共用邏輯
Provider          決定「怎麼做」——吸收差異
Consumer          完全不知道「誰在做」
```

**規則**：三個**角色**要齊全，不是每種角色要有很多個。1 Definition + 1 Provider + 1 Consumer 就是完整的接縫（dsh 的 `ctx.compaction`、`ctx.codeRuntime`、`ctx.jobs` 都只有一個實作）。一個套件也可以同時擁有多個角色。

**Definition 用 ABC 不用 Protocol**：因為它還要放詞彙型別、事件、以及每個 provider 都要做的共用邏輯（路徑正規化、參數驗證）。Protocol 只有型別檢查，扛不住。

#### ⚠️ 我踩過的兩個誤解

| 誤解 | 正解 |
|---|---|
| 「至少要三個」= 數量要多 | 是**角色**要齊全，各一個就夠 |
| 換 provider 時 Consumer 要改，因為實作方式不同 | **不用改**。實作方式不同**正是 provider 存在的理由**，差異被關在 provider 裡。差異若洩漏到工具層（工具要判斷現在是 local 還 docker），接縫就白做了 |

#### 判斷準則：該不該做成接縫？

> **你未來真的會換掉它嗎？**

- ✅ LLM（雲端 ↔ 本機）、檔案系統/shell（本機 ↔ Docker ↔ 遠端）、approval（網頁 ↔ CLI ↔ 自動化）、桌面操控（API ↔ 無障礙樹 ↔ 視覺）
- ❌ 資料庫——SQLAlchemy 本身已經是那層抽象，再包一層是浪費

注意 approval：它會換的原因**不是技術，是介面不同**。「同一件事、不同 UI 有不同做法」全都是接縫候選。

#### 待補（知識點 2-3）

Provider 真的做不到某件事時怎麼辦 → **capability 宣告 + 大聲拒絕**，不是讓工具去判斷。

### 知識點 2-2：接縫的兩種形態 ✅

| 形態 | 呼叫方式 | dsh 例子 |
|---|---|---|
| **單一實作** | `await ctx.fs.read(path)` — 不指定 provider | `fs` `shell` `compaction` `sandbox` `codeRuntime` `workflowEngine` |
| **註冊表** | `await ctx.llm.stream(req)` — req 帶 `provider` 名稱路由 | `llm` `subagents` `web` `skills` `storage` |

#### 判斷準則

> **呼叫端需要指定用哪一個嗎？**
> 不需要 → 單一（用哪個是**部署決定**）　需要 → 註冊表（用哪個是**使用者的業務決定**）

#### 選錯的代價

- 該註冊表卻做成單一 → 加第二個實作時，**介面 + 所有呼叫端都要改**
- 該單一卻做成註冊表 → 每個呼叫端都要傳沒意義的名字 + 處理「名字不存在」的錯誤路徑

#### 本專案的決定

`ctx.llm` = 註冊表（雲端+本機並存，使用者要能選）
`ctx.fs` / `ctx.shell` / `ctx.approval` = 單一

### 知識點 2-3：能力宣告與大聲拒絕 ✅

**問題**：接縫的前提是「provider 可互換」，但現實是能力不對等。

**兩個錯法**：
1. ❌ 讓 Consumer 用 `isinstance` 判斷 provider 是誰 → 差異洩漏，接縫白做
2. ❌ 默默降級（悄悄關掉不支援的選項）→ **最糟**。錯誤被隱藏，你會花三天以為是模型太慢

**dsh 規則**：`fail loud, no silent degradation`

#### 兩種宣告方式

| 情況 | 用哪招 |
|---|---|
| 同一個方法的**某個選項**支不支援 | 靜態 flag（`capabilities.parallel_tool_calls`） |
| **整個操作**有沒有 | optional method（`prepare_continuable is None` 就是不支援） |

數值型能力（context window）就宣告成數值欄位，不是 boolean。

#### 兩個關鍵細節

1. **flag 和 request 選項一對一** — 有一個選項就有一個對應 flag，檢查邏輯機械式不會漏
2. **檢查寫在 Definition，不是 Consumer** — Definition 是唯一守門員，否則每個 Consumer 都要重寫，遲早有人漏

#### 對本專案

LLM adapter 帶 `LlmCapabilities`，本機模型實測不穩就明確關掉 `parallel_tool_calls=False`。harness 需要它時會立刻爆明確錯誤，而不是行為怪怪的讓人猜。

### 知識點 2-4：接縫的共享世界 ✅

**問題**：接縫不是各自獨立的。fs 指 Docker、shell 指本機 →

- agent `bash("echo hi > /tmp/a")` 成功，`read("/tmp/a")` 找不到 → 模型瘋掉、燒 token
- fs 限制 `/workspace`、shell 沒限制 → 模型繞過 fs 用 bash 寫任何地方 → **沙箱形同虛設**

#### 兩個手段

**A. 層疊** — 一個接縫建在另一個之上

```
ctx.subprocess  ← 底層原語
   ├─ bash-local / terminal-bash(PTY) / lsp-stdio / subagent-acp,codex,claude-code
```
換一個 subprocess → Bash、PTY、LSP 全部跟著搬，**不需要為每個做遠端分支**。

**B. 共享政策服務** — 把共識抽成第三個服務

```
ctx.sandboxPolicy (擁有 mode + workspace root)
   ├─ bash-sandbox / fs-sandbox / terminal-bash  都讀它
```
dsh 原話：「Both enforcing families read it so bash and fs **cannot** confine to different roots」

#### 設計規則

> 當兩個接縫必須對同一個世界達成一致時，把那個共識抽成**第三個服務**，兩邊都從它讀。**不要各自設定。**

狠處不是「方便一起改」，而是**讓「不一致」變成不可表達的狀態**——它們根本沒有各自的 root 可以設定。

#### 對本專案

v0 就開一個 `ExecutionWorld`（`workspace_root` + `kind`），fs 和 shell 都從它讀，即使現在只有 local 一種值。v1 換 Docker 時只改一個地方。

`ctx.subprocess` 那層先不拆——等要加 PTY 終端機或 LSP 時再拆才划算。

---

## 步驟 3：Session Log 與 Surface

**日期**：2026-08-15
**狀態**：進行中

### 知識點 3-1：Event Sourcing — history 是推導的 ✅

**舊做法**：維護一個 `messages: list[Message]`，既是儲存也是給模型看的東西。

**壞在四處**：
1. 壓縮 → 原文永久消失
2. Fork → 不知道 turn 邊界在哪、工具呼叫配對會不會切斷
3. UI 想顯示的（工具卡片、token 用量、重試）不能進 messages → **兩份狀態要同步**
4. 稽核 → 「模型為什麼知道這件事」翻不出來

**新做法**：只 append 事件，`derive_messages()` 推導出 history。

#### 核心不變式

> **Model-visible ⟺ logged** — 任何進到模型請求的東西必須能從 log 重建。
> dsh 有 **runtime invariant 在 assert**，不是君子協定。

**後果**：要加一種新的模型可見輸入 → **必須加一個新的 session event**。

```python
# ❌ 在組 prompt 時偷偷塞 → 不在 log、重播會消失、UI 看不到、無法稽核
messages.insert(0, Message(role="user", content=f"現在時間 {now()}"))

# ✅ 它是一個事件
session.append('user/message', {
    'role': 'user', 'content': f'現在時間 {now()}',
    'source': {'kind': 'time-context'},    # ← 標明是誰塞的
})
```

dsh 的 `user/message` 涵蓋三種來源（人類輸入 / 注入的 context / goal 續行），**投影方式完全相同，用 `source` 區分**。

#### 效能不是問題

`derive_messages()` 是**增量快取**——每個 surface 節點只投影一次，一次呼叫成本 O(新事件數)，只有 replace（壓縮）才重建。

#### 實務細節

會變動的動態 context（git branch、當前時間）**不要每個 step 都塞一次**，否則 log 被重複訊息灌爆。做法是**只在值變了才記一筆**（見知識點 3-3 與步驟 5）。

### 知識點 3-2：Surface — 哪些事件會變成訊息 ✅

**只有三種**：

```python
SURFACE_EVENT_TYPES = {'user/message', 'assistant/message', 'tool/result'}
```

其他（`turn/*` `step/*` `assistant/chunk` `request/header`）全是結構性的，不投影成訊息。`assistant/chunk` 不算是因為它已被組裝成 `assistant/message`。

#### surfaceOp：只有這三種能帶

```python
SurfaceOp = 'append' | {'op': 'replace', 'start': int, 'end': int}
```

dsh 用 TS 條件型別讓非 surface 事件帶 surfaceOp **編譯期就失敗**。Python 用 runtime 檢查 + 大聲失敗。

#### 壓縮 = 一次 replace，原文一筆不刪

```
seq 100~350   ← 原始 250 筆，全部還在
seq 400  user/message {content: "先前對話摘要..."}
         surfaceOp: {op:'replace', start:100, end:350}
         sourceEventSeqs: [100...350]
```

| 誰在看 | 讀什麼 | 看到 |
|---|---|---|
| 模型 | surface | seq 400 摘要 |
| 人（逐字稿） | log 裡 `append` 來源的事件 | seq 100~350 **完整原文** |

dsh 用字是 **shadow（遮蔽）不是 delete**。同一份 log 兩種投影 → **不用同步兩份狀態**。

#### sourceEventSeqs

記錄「這筆事件從哪些更早的事件來」。用途：(1) 壓縮時完整列出被遮蔽節點 (2) `assistant/message` 列出組裝它的 chunk seq，重播能還原打字效果。

### 知識點 3-3：完整可重建性 ✅

**送給模型的請求不只有 messages**：`system` + `tools` + `config`(model/temperature) 全都影響輸出。只記 messages = 無法重現請求。

**代價**：三個月後看 log，不知道模型當時看得到哪些工具、system prompt 說了什麼、工具 description 當時怎麼寫。而 agent 的行為 80% 由 prompt 和工具描述決定，那兩樣天天在改。

#### dsh 的 `request/header` 事件

```python
@dataclass(frozen=True)
class EpochHeader:
    config: LlmCallConfig            # provider, model, temperature, max_tokens...
    system: str | None               # 渲染後的 system prompt 全文
    tools: list[ToolSchema] | None   # 組裝好的工具 schema
```

> 「every conversation request is a **pure function of the log**」

#### 只在變了才記完整快照

| reason | 時機 |
|---|---|
| `initial` | 這個 loop instance 的第一次請求 |
| `resume` | 從持久化恢復後第一次 |
| `change` | 跟上次比對發現不一樣 |

重建 = **fold 取最新**。

⚠️ **是完整快照不是差異**。dsh 試過 delta 然後拿掉（log 裡還留著拒絕舊格式的程式碼）——delta 要正確 fold 太容易出錯。用空間換正確性，因為 header 變動頻率遠低於 step。

#### 重要界線

**「模型可見必須 logged」和「是不是 surface 事件」是兩件事。**

`request/header` 模型可見 → 必須記錄；但它不是一則訊息 → 不進 surface。

同類（記錄是為了可重建，不是為了變成訊息）：`assistant/chunk`（重播打字效果）、`request/context`（路由容量）、`todo/write`（UI 狀態）。

---

## 步驟 4：Turn / Step 與 Inbox

**日期**：2026-08-15
**狀態**：進行中

### 知識點 4-1：為什麼需要兩層迴圈 ✅

| 層 | 定義 | 邊界問題 |
|---|---|---|
| **step** | 一次模型請求 + 它呼叫的工具 | 模型還欠不欠我東西？ |
| **turn** | **零**到多個 step | 還有沒有事情要做？ |

#### 為什麼需要 turn 這層

1. **只有 turn 邊界是安全的** — fork / 壓縮 / 持久化 checkpoint / 換模型都只能在這裡。step 中間可能有 `tool/call` 還沒配對 `tool/result`，切下去會得到殘缺歷史。dsh 的 `fork()` **boundary 不在 turn 外就報錯，不靜默裁切**
2. **零 step 的 turn** — 使用者送出但被 pre-step 擋下 → turn 開了又關，log 記錄「嘗試過但被擋」。只有 step 這層的話這件事**無處可記**
3. **UI 分組單位** — 使用者按一次 Enter 跑 8 個 step，UI 顯示成一次來回
4. **取消的語意單位** — 取消整個 turn，以 `aborted` 收尾

第三層 `round`（goal round / Ralph round）是**可選的外層政策迴圈**，不是 spine，v0 不做。

⚠️ `turn/end` 必須寫在 `finally`——turn 開了就必須關，否則 log 留下永遠開著的 turn，fork 和壓縮都會被擋住。（dsh 有 crash recovery 補 `reason: 'interrupted'`）

### 知識點 4-2：Inbox — 輸入的統一入口 ✅

**問題**：agent 跑到一半，使用者送訊息。直接 `messages.append()` 會**破壞進行中的 step**（模型剛叫工具還沒拿到結果）。

**解法**：所有輸入先進 inbox，**driver 在安全邊界主動來拿**。

| 佇列 | 何時被拿走 |
|---|---|
| `next-turn` | 只在 turn 邊界 |
| `next-step` | 每個 step 邊界 |

#### 三種投遞 = 佇列 × 是否叫醒

```python
agent.followup(msg)   # next-turn, wake=True    使用者打字送出
agent.steer(msg)      # next-step, wake=True    「等等，不要改那個檔」
agent.inject(msg)     # next-step, wake=False   檔案變更通知、skill、AGENTS.md、cron
```

底層都是 `agent.send(msg, target, wakeup)`。

#### 關鍵：wakeup 是獨立的維度

`inject` 不叫醒，因為**注入 context 不構成讓 agent 工作的理由**。否則檔案監控 → 你在編輯器存個檔 → agent 自己動起來。

副作用：agent 一直 idle 的話 injected context 可能永遠不生效。**這是刻意的**。真要立刻生效就用 `steer`。

#### Claim

claim = 從 inbox **移除**。拿走**所有** `next-step`，turn 邊界時**額外拿一則** `next-turn`。

只拿一則是因為每則使用者提問應該是**自己的一個 turn**。

被 pre-step reject 的訊息：**不丟回 inbox、不變成 user/message、就停在這裡**。但 turn 還是開了又關，log 記得。

### 知識點 4-3：讓資料決定，不讓順序決定 ✅

**問題**：turn 要結束時，插件想延長（goal 續行、檢查政策、Stop hook）。

**❌ 投票制**：listener 回傳「要不要停」→ **結果取決於註冊順序** → 而註冊順序取決於 config 檔兩行的先後。糟糕的架構。

**✅ dsh 的資料制**：`agent/turn-stopping` **沒有回傳值**。想繼續的 listener 就 `agent.steer(...)`，機器再**重讀 inbox**：

```python
await ctx.serial('agent/turn-stopping', agent, turn)
if not inbox.is_empty():   # 看資料，不看誰說了什麼
    continue
else:
    break
```

> 「**Data decides, so listener order cannot change the outcome.**」

**額外好處**：異議的表達方式本身就是給模型的輸入——「別停，因為測試還沒跑」這句話直接進 context。一個機制同時解決「要不要繼續」和「為什麼」。

#### 反方向也是資料

工具結果帶 `concludes_turn: bool` 可提早結束。但它的意思是「**別再開新的了**」，不是立刻中止——已在 inbox 的工作仍會跑完。**與 cancel 不同**。

#### 這是反覆出現的原則

| 機制 | 怎麼消除順序依賴 |
|---|---|
| Tool guard | 只能拒絕不能放行 → 後者無法推翻前者的拒絕 |
| turn-stopping | 不投票，產生資料 → 機器看資料 |

> **設計擴充點的檢查題：兩個插件註冊順序對調，結果會不會變？會變就有問題。**

---

## 步驟 5：工具管線

**日期**：2026-08-15
**狀態**：進行中

### 知識點 5-1：三段 waterfall 的分工 ✅

> 🔑 **咖啡店比喻**（這個比喻幫我理解的）

| 段 | 咖啡店 | 拿得到 | 回傳 |
|---|---|---|---|
| `pre-execute` | 櫃檯 | 呼叫（名稱、參數） | `Allow` / `Deny` / `Ask` |
| guards | 最後關卡 | 同上 | 只能拒絕（`str` 或 `None`） |
| `execute` | **咖啡師** | 呼叫 + **`next()` 就是執行本身** | `ToolExecutionResult` |
| `post-execute` | 出杯前 | 呼叫 + **結果** | `Accept` / `Block` |

**分三段是因為手上的東西不同**：櫃檯還沒有咖啡（只能決定要不要做）；咖啡師手上有製作過程（能控制怎麼做）；出杯前已經有咖啡（能檢查調整）。

#### around dispatch 是什麼

`next_()` **不是「下一個 listener」，是「真的去執行工具」這個動作本身**——系統把它打包成函式交給你。

```python
async def 計時(next_):
    t0 = time.monotonic()
    result = await next_()          # ← 這裡才真的執行
    record(time.monotonic() - t0)
    return result

async def 重試(next_):
    for i in range(3):
        result = await next_()      # ← 每次都真的執行一遍
        if not result.is_error: return result
    return result
```

執行時是**一層包一層**（俄羅斯套娃）：`計時( 重試( 工具本體 ) )`

> **前後兩個點 = 只能「看」。around = 能「控制」（跑不跑、跑幾次、等多久）。**
> timeout / retry / metrics 在「前一個點 + 後一個點」的設計下**做不到**。

#### 限制 1：參數不可改寫

`PreToolDecision` 只有 allow / deny / ask，**沒有 rewrite**。

模型說「刪除 `/important/data`」，你偷改成 `/tmp/data` 的話：

| | 記錄的是 |
|---|---|
| log | 刪除 `/important/data` ❌ |
| UI 卡片 | 「正在刪除 /important/data」 ❌ |
| 實際 | 刪除 `/tmp/data` ✅ |
| 模型收到 | 「成功」→ 以為重要資料沒了 ❌ |

> **log 在說謊，比沒有 log 更糟。**

正解：`Deny("不允許刪 /important，請改用 /tmp")` → 模型自己重叫一次 → log 有兩筆，完整真相。

（`tool/call` 在**執行前**就寫進 log，所以事後不能改——木已成舟。）

#### 限制 2：Guard 只能拒絕（見 4-3 同一原則）

#### fail closed：不確定就往安全的方向倒

`is_concurrency_safe` **只有明確回傳 `True` 才並行**。沒寫、丟例外、回傳 `"true"` 字串 → 一律獨佔。

因為代價不對等：誤判成並行 → 兩個 write 同檔案 → **檔案損毀**；誤判成獨佔 → **慢 1 秒**。

dsh 到處都是這招：沒 approval provider → 拒絕；讀到不認識的 session 事件 → **拒絕載入**（不是跳過）。

### 知識點 5-2：呈現意圖——一個工具餵三套 UI ✅

#### 三種做法

| 做法 | 問題 |
|---|---|
| ❌ 工具回傳 HTML | 綁死一種 UI，CLI 只能印出 `<div>` |
| ❌ UI 寫 `if tool_name === 'bash'` | **UI 必須認識每個工具**。加一個工具要改三套 UI；別人的插件工具你的 UI 不認識 |
| ✅ 工具回「**中性呈現意圖**」 | 判斷邏輯從 UI 搬到工具身上 |

#### 意圖長什麼樣

```python
{
    "card": "terminal",       # ← 我是哪一類
    "title": "pytest -v",     # ← 我的資料
    "output": "test_bar FAILED",
    "exit_code": 1,
}
```

**裡面沒有 HTML、顏色、字體、圓角。** 只有「類型 + 資料」。三套 UI 各自畫。

新工具用既有的 card 類型 → **三套 UI 一行不用改**。UI 只要認識**六種卡片**（固定的），不用認識 N 個工具。

| 卡片 | 用在 |
|---|---|
| `terminal` `diff` `read` `search` `web` `generic` | 跑指令 / 改檔 / 讀檔 / grep / 網頁 / 其他 |

沒寫 `present_result` 自動用 `generic` → **可以先不寫，之後再補**。

#### 兩個時機

```python
present_call(args)            # 執行中的卡片（只有參數）
present_result(args, result)  # 完成的卡片（參數 + 結果）
```

#### 必須是純函數

> **只准用手上有的東西算，不准去外面查。**

**失敗故事**：1/5 agent 把 `debug=False` 改成 `True`，UI 畫 diff。3/20 使用者重開對話，`present_result` 又跑一次——如果它現場去讀 `config.py`，讀到的是**今天的**內容（這三個月改過十幾次），畫出來的 diff **從來沒發生過**，而使用者不會知道畫面是錯的。

**正解**：執行當下就把 `before` / `after` 都存進 `result.meta`，畫圖只用存的。

`meta` 欄位就是專門放「**畫圖需要、但模型不用看**」的資料。

> 這跟 3-1「history 是推導的」同一個道理：**畫面也是 log 的純函數。**

#### dsh 的規範

> 「A tool's UI render intent is **part of its design, decided up front**」

事後才想 UI，會發現執行時該存的 `meta` 沒存 → 只能不純，或重跑一次。

---

## 步驟 6：Scope（每個 Agent 自己的世界）

**日期**：2026-08-15
**狀態**：進行中

### 知識點 6-1：兩層扁平與 shadowing ✅

#### scope 到底存在哪裡（我卡住的地方）

**它不是語言的變數作用域，就是兩個字典。**

```python
_global = { 'persona': "通用助理", 'read': ..., 'write': ..., ... }   # ← 只有這一份

_scoped = {
    <審查agent>: { 'persona': "程式碼審查員" },      # ← 只存差異
    <孫agent>:   { },
}
```

- **「蓋掉」= `resolve()` 裡的一個 `if`**（不是語言行為）
- **「生命週期」= 自己 `del` 那個 key**（不是語言行為）

```python
def resolve(self, name, scope_key=None):
    if scope_key is not None:
        scoped = self._scoped.get(scope_key, {})
        if name in scoped:
            return scoped[name]        # ← 「蓋掉」就是這一行
    return self._global.get(name)
```

實作用 `weakref.WeakKeyDictionary` 防漏，但**仍要顯式 dispose**（要在 agent 死的那一刻立刻清，不能等 GC）。

#### 跟 Python 變數作用域的差別：形狀

| Python 變數作用域 | dsh scope |
|---|---|
| **堆疊**（一層包一層），B 在 A 裡面所以看得到 A | **平行**（互不包含），agent2 不在 agent1 裡面 |

> 「兩層扁平」不是「只有兩層深」，是**「永遠只查兩個地方」**：自己那個 dict，然後 global。

### 知識點 6-2：Restrict 與四種操作 ✅

#### scope 的四種操作

| 操作 | 怎麼做 | 結果 |
|---|---|---|
| ① 什麼都不做 | — | 用 global 的 |
| ② 覆寫 | scope 註冊**同名**的 | 蓋掉 global |
| ③ **移除** | `restrict(deny=[...])` | 讓 global 的**消失** |
| ④ 新增 | scope 註冊**新名字** | 只有這個 agent 有 |

restrict 是對「②繼承來的」動手，不碰「④我自己的」——不然「特地給子 agent 加的工具被自己的限制濾掉」就荒謬了。

#### restrict 的三條規則

1. **只過濾 global**，scope 自己註冊的豁免
2. **多個 restriction 取交集**（不是後者覆蓋）→ 順序不影響結果（第 4 次看到這原則）
3. **被過濾掉 = 完全等同於不存在**

#### 規則 3 為什麼兩件事都要做

| 只做一半 | 後果 |
|---|---|
| prompt 移除、執行放行 | 模型從**對話歷史**照抄以前的呼叫 → **意外執行**，白名單形同虛設 |
| prompt 還在、執行拒絕 | 模型以為自己參數寫錯 → 換格式再叫 → 換路徑再叫 → **無限重試燒 token 卡死** |

> **可見性與可執行性必須永遠一致。中間狀態會讓模型發瘋。**

實作：`schemas()`（組 prompt）、`resolve()`（查工具）、`execute()`（分派）**共用同一個可見性函數** → 一個真相來源，不可能不一致。

#### ⚠️ 我的類比修正：scope vs class

我一開始想成 class 繼承。**在「覆寫」維度上對，但 class 做不到「移除」**：

```python
class 審查Agent(通用Agent):
    def write(self, *a): raise NotImplementedError   # 只能覆寫成拋錯

hasattr(審查agent, 'write')   # → True  ❌ 它還在！
```

方法還在，只是叫了會爆 → 正是上面那個「無限重試」災難。
`restrict` 做的是**真的查不到**（`resolve()` 回 `None`、`schemas()` 清單裡沒有）。

| | class 繼承 | dsh scope |
|---|---|---|
| 繼承預設 / 覆寫同名 / 新增自己的 | ✅ | ✅ |
| **移除繼承來的** | ❌ 只能覆寫成拋錯 | ✅ **真的消失** |
| 底層資料 | 各實例一份 | **共用一份** |
| 查找層數 | 鏈式往上 | **只有兩層** |
| 何時決定 | 寫程式時 | **執行期隨時** |

**更貼切的比喻是「設定檔分層」**：`_global` = 預設設定，`_scoped[agent]` = 環境覆寫，`restrict` = 刪掉某些 key。改預設值，所有環境立刻跟著變。

#### lineage 是資料，不是結構

子 agent 想繼承父 agent？**不要把 scope 做成巢狀**（一旦巢狀就要處理「往上追幾層」「中間層被拆掉」「三層覆寫規則」）。

父子關係放在 session 中繼資料裡當**資料**：`parent_session`、`delegation_depth`、`seed_length`。

> 「lineage — parent/child facts carried as **data**; **never affects visibility**」

想限制委派深度？讀 `delegation_depth` 判斷一下就好。

真要讓子 agent 拿到父 agent 的能力：**綁到父 agent 已經組好的那一份實例**，不是拿 id 重新組——設定檔可能被改過，重新組會讓子 agent 拿到跟父親歷史不同世代的組合。（v1 做 subagent 時再回來看）

---

---

## 步驟 7：System Prompt 組裝

**日期**：2026-08-15

> 📌 **路徑調整**：原步驟 7（dsh 的 YAML profile/bundle/patch 組裝）延後到步驟 9，因為 v0 決定用 Python 直接組裝。改成 7=System Prompt、8=LLM 串流。

### 知識點 7-1：Section vs Context ✅

**場景**：想讓模型知道「現在幾點」「當前 git branch」。直覺是塞進 system prompt——**會出三個問題**。

#### 問題 1：prompt caching 全毀 💸（最重要）

prompt caching 快取的是**前綴**。請求前面是：

```
[system prompt  2000 token]  ← 時間戳藏在這
[工具 schema    3000 token]
[對話歷史 ...]
```

時間戳一變，**從它的位置往後全部作廢**（含後面 3000 token 的工具 schema）。

| 一天 1000 次請求 | 沒時間戳 | 有時間戳 |
|---|---|---|
| 前 5000 token | cache hit，1/10 價 → **50 萬** | cache miss，全價 → **500 萬** |

⚠️ **我一開始答錯的地方**：以為成本是「時間戳重複很多次」。錯——時間戳本身 20 token × 1000 次 = 2 萬，可忽略。

> **真正的成本是「它害得 5000 token 拿不到快取折扣」**——一個 20 token 的東西造成 450 萬 token 的損失。

#### 問題 2：log 爆炸

`request/header` 要記完整 system prompt（只在變了才記）。每秒都變 → **每個 step 記一份 5KB 快照**。

#### 問題 3：時間污染整段歷史

system prompt 每次都重送，模型只看得到**最新那份**。跑兩小時後回顧歷史，會以為整段對話都發生在最後那個時間。

#### dsh 的答案：兩種註冊

| | `section` | `context` |
|---|---|---|
| 去哪 | system prompt | **對話 log（`user/message`）** |
| 適合 | 靜態不常變 | **動態會變** |
| 例子 | 人格、工具指引、輸出格式 | 時間、git branch、檔案變更通知、skill 內容 |
| prompt cache | 是快取的一部分 | **不影響快取** |

> `PromptContext` 是 `PromptSection` 的「**cache-safe counterpart**」——存在的唯一理由就是不要弄壞快取。**不是為了整齊，是為了錢。**

動態 context 變成帶 `source` 的 `user/message`，**時間戳釘在它實際發生的位置**，重播時看到的是當時的值。而且**只在變了才記**（跟 `request/header` 同一招）。

#### 判斷準則

> **這段文字，兩次請求之間會不會不一樣？** 會 → `context`；不會 → `section`。
> 看的是「會不會變」，**不是「重不重要」**。

灰色地帶：工作目錄路徑。通常整個 session 不變 → `section`；若產品允許中途切換工作區 → `context`。

#### 更廣的應用

> **越穩定的越前面，越常變的越後面。**

這也是 dsh prompt section 有 `order` 的原因：`-100` harness 身分、`0` 人格、`100~199` 工具指引——**穩定的排前面**。

### 知識點 7-2：組裝流程 ✅

#### 關鍵事實：組裝是**每個 step 跑一次**

不是 session 開始時跑一次存起來。

**好處**：熱裝工具、restrict 生效、進出 plan mode，**下一個 step 自動反映**。不需要寫任何「通知 prompt 更新」的程式碼——註冊 / dispose 就是全部。

**代價**：`assemble()` **不能做 IO**（讀檔、打網路）。需要外部資料就在別處讀好快取，這裡只讀記憶體。

#### 四種註冊物

```python
ctx.system_prompt.section(name, order, text)   # system prompt 的一段
ctx.system_prompt.context(name, order, text)   # 進對話 log（見 7-1）
ctx.system_prompt.tools(provider)              # 可見的工具 schema
ctx.system_prompt.variable(name, provider)     # {{變數}} 插值
```

`text` 可以是字串或函數（每次組裝呼叫，拿得到 scope）。

**變數的好處**：一個插件註冊 section、另一個提供變數值，兩者不用互相認識。
⚠️ 變數 provider 回 `None` 但有 section 引用它 → **組裝失敗**（大聲失敗，不靜默塞空字串）。

#### 產出

section 照 `order` 升冪串接，中間空一行 → `PromptAssembly(system, tools, contexts)`。

**四種東西都適用 shadowing**（section / context / variable / tools）。所以「換人格」= scope 註冊同名 `persona`。

#### `complete=True`

「我就是完整的 system prompt，其他 section 都別出現」。用在完整複製既有產品的 prompt（dsh 的 Claude Code / Codex 相容模式）。組裝**照跑**（工具、context、變數仍要解析），只是最後把 system 換掉。兩個 complete → 報錯。

⚠️ **組 prompt 用的可見性函數必須跟執行時是同一個**，否則就是 6-2 那個「看得到但叫不動」的災難。

---

## 步驟 8：LLM 接縫與串流

**日期**：2026-08-15

### 知識點 8-1：自己的中性訊息格式 ✅

#### 三家格式差多少

| | OpenAI | Anthropic |
|---|---|---|
| system | messages 裡的一則 | **獨立的 `system=` 參數** |
| 工具呼叫 | assistant 的 `tool_calls` 欄位 | content 陣列裡的 `tool_use` **區塊** |
| 工具結果 | 獨立的 `{"role": "tool"}` 訊息 | **user message 裡**的 `tool_result` 區塊 |
| 思考 | `reasoning_content` | `thinking` 區塊 |

**結構完全不同**——tool result 在一家是獨立訊息，在另一家是別人的子區塊。

#### 如果 log 存 provider 格式

log 綁死一個 provider，而 log 是你最不想動的東西（是歷史、是資產）。而且轉換**有損**（Anthropic 的 `thinking` 在 OpenAI 格式沒有對應物）。

#### dsh 的做法

```python
@dataclass(frozen=True)
class Message:
    role: Literal['user', 'assistant']
    content: list[ContentBlock]     # ← 永遠是區塊列表，不是字串

ContentBlock = TextBlock | ToolUseBlock | ToolResultBlock | ImageBlock | ThinkingBlock
```

**log 只存中性格式，adapter 負責雙向翻譯** → 同一段歷史可以送給任何 provider。這就是能力接縫套用在 LLM 上。

#### 為什麼 content 是區塊列表

一則 assistant 訊息可以**同時**有：思考 + 文字 + 多個工具呼叫。用字串表達不出來，會被迫另開欄位——**那正是 OpenAI 格式的樣子，也正是它跟 Anthropic 對不上的原因**。

#### 可擴充 → 不能窮舉

```python
match block:
    case TextBlock():    ...
    case ToolUseBlock(): ...
    case _:              ...    # ← 必須有 default，不能 assert_never
```

dsh 明文規定：**封閉聯集才用 `assertNever`，可擴充聯集必須有 default 分支。**

#### ⚠️ 對本專案

v0 用 OpenAI-compatible 協定是對的（少寫一個 adapter），但**不要因此把 log 也存成 OpenAI 格式**。要中性格式存 log + 一個 `OpenAICompatAdapter` 翻譯。

### 知識點 8-2：串流的兩種事件 ✅

```
[串流中]
  text-delta '我'    → append assistant/chunk  (seq 10)
  text-delta '先'    → append assistant/chunk  (seq 11)
  tool-call-delta    → append assistant/chunk  (seq 13)
  usage {1203, 45}   → append assistant/chunk  (seq 14)
  finish             → append assistant/chunk  (seq 15)
[結束，組裝]
  append assistant/message (seq 16), sourceEventSeqs=[10..15]
```

`derive_messages()` 只看 seq 16，跳過 chunk（chunk **不是 surface 事件**）。

#### 為什麼兩個都要存

| 只存 | 失去什麼 |
|---|---|
| 只存 message | 重播時無法還原打字效果（整段「啪」一下出現）；`usage` 也在 chunk 裡 |
| 只存 chunk | **歷史會變**——組裝邏輯是程式碼、程式碼會改。5 月修了組裝的 bug，重播 1 月的對話就跟當時不一樣了 |

> **已經發生的事，要存成「結果」，不能存成「待計算的原料」。**
> （跟 5-2「呈現函數必須純」同一個道理）

`assistant/message` 是**權威版本**，chunk 只是重播素材。

#### 空內容也要記

max_tokens 截斷、一個字都沒吐 → **仍要 append `assistant/message`**，保存 `usage`、`provider`/`model`、`sourceEventSeqs: []`。
但 **derive 時跳過**——沒有內容的 assistant 訊息送給模型無意義，有些 provider 會拒絕。

> **記錄它（為了帳務稽核）≠ 送給模型（沒意義）。**

#### chunk 太多會不會讓 log 爆

1. **`seq` 連續是硬性契約** — 不准為了省空間過濾 chunk
2. **backend 可自選儲存編碼**（dsh 的 JSONL 用 packed chunk rows）
3. **`load(save(events)) == events`** — 壓縮是儲存層的事

v0 先不做壓縮，之後加不影響任何上層程式碼。

---

## 實作中學到的

### 呈現器的「純函數」不夠——**輸入也必須是持久的**

**日期**：2026-08-15（第一次接 OpenAI 跑起來時炸的）

知識點 5-2 學到「`present_result` 必須是純函數，不能去外面查」。我照做了，但還是炸了：

```python
def present_result(args, result):
    output = result.value["stdout"]      # 純函數 ✅
```

`TypeError: 'NoneType' object is not subscriptable`

**因為 `tool/result` 事件刻意不儲存 `value`**（正規值是執行期的）。所以：

| 時機 | value | 結果 |
|---|---|---|
| 即時 | 還在記憶體 | ✅ 正常 |
| 從 log 重播 | **不存在** | 💥 炸掉 |

> **函數純不純，跟它的輸入在重播時存不存在，是兩件事。**

#### 修法：讓錯誤寫不出來

改成呈現器只收 `ToolResultProjection`——**只含持久的三樣**：

```python
@dataclass(frozen=True, slots=True)
class ToolResultProjection:
    content: tuple[ContentBlock, ...]
    is_error: bool
    meta: JsonValue = None
    # 沒有 value。型別擋掉，所以「即時正常、重播壞掉」根本寫不出來。
```

要用的東西一律放進 `presentation_meta`（那會進 log）。四個 fs 工具 + bash 全部改過。

#### 這也解釋了 dsh 為什麼要有 `meta` 這個欄位

> `meta` 是「**呈現需要、模型不用看、而且必須進 log**」的那一格。
> 少了它，呈現器只能去外面查（不純）或讀 value（重播壞掉）——兩條路都是錯的。

#### 回歸測試的寫法

不要測「呈現器回傳對的東西」，要測**只從持久事件重建**：

```python
def replay_view(ctx, session, call_id):
    call = <從 log 找 tool/call>
    result = <從 log 找 tool/result>
    return ctx.tools.present_result(
        call.data["name"],
        json.loads(call.data["arguments"]),
        ToolResultProjection(content=(), is_error=..., meta=result.data.get("meta")),
    )
```

四個工具各一個。**這條路徑跟三個月後重開對話走的完全一樣。**

### SSE 這種「永不結束的串流」測不動的兩個坑

**日期**：2026-08-15（做 HTTP 層時）

#### 坑 1：httpx 的 `ASGITransport` 會把 response body 緩衝完才回傳

測試整個掛住，而且**不是產品 bug**。對永不結束的 SSE，緩衝 = 死鎖。

**修法**：把 `event_stream()` 的參數從 `Request` 改成 `is_disconnected` callable，讓邏輯不用跑 HTTP 就能測。**為了可測性調整介面，而不是為了測試去 mock 掉真實路徑。**

#### 坑 2：只測邏輯會漏掉「線路是不是真的逐格送」

所以一定要有**一個起真的 uvicorn 的測試**：

```python
server = uvicorn.Server(uvicorn.Config(app, port=free_port(), log_level="error"))
task = asyncio.create_task(server.serve())
# 連線開著時才送訊息，斷言事件在 turn 進行中就到
```

> **缺了這層，上面那些測試可能全過而產品是壞的**（例如整包緩衝，串流變成等 turn 結束才一次吐出來）。

#### 同一個坑在部署時還會出現兩次

| 位置 | 設定 |
|---|---|
| Vite dev proxy | `cache-control: no-transform` |
| nginx（正式） | `proxy_buffering off` + 長 `proxy_read_timeout` |

### 測試 helper 一定要有硬性期限

我第一版的 SSE 讀取 helper 寫成「讀到第 N 格為止」——**沒有硬性期限**。事件少於 N 格就永遠等下去。

```python
with contextlib.suppress(asyncio.TimeoutError):
    await asyncio.wait_for(read(), deadline)
return out    # 到期就回傳已收到的
```

> 測不會結束的東西時，**條件與期限都要有**。

### 「一律放行」讓我發現：共享的 provider 不能持有 per-session 狀態

實跑一輪修 bug 的任務用掉 **20 次工具呼叫**，其中 16 次要核可。點到第五次就會想去開 `allow` 模式——**核可疲勞本身就是安全問題**。CLI 早就有 `a`（本 session 都放行這個工具），網頁版沒有，所以來補。

照抄 CLI 的 `self._always: set[str]` 是錯的。差別在**部署形狀**：

| | session 數 | provider 數 |
|---|---|---|
| CLI | 1 | 1 |
| 網頁 | N | **1** |

一個 `WebApproval` 服務所有 session。存在 provider 上的話，在 A 對話按一次「一律放行 bash」，B 對話也不問了——而使用者以為自己授權的範圍是「這個對話」。**存錯地方 = 悄悄放大授權範圍。**

那要存哪？答案是**不要存**：

```python
def always_allowed(agent, tool) -> bool:
    return any(e.type == ALWAYS_EVENT and e.data.get("tool") == tool
               for e in agent.session.events)
```

從 session log 推導，跟 `derive_messages()` 同一個路子。一次寫法拿到四件事：

1. **範圍天生正確** —— log 屬於 session，授權就屬於 session
2. **可稽核** —— 一次點擊改變了後面每一次呼叫的處理方式，log 裡看得到
3. **持久化免費** —— session 存得起來，授權就跟著存得起來
4. **fork 自動帶著走** —— 分岔出去的對話繼承同一份授權

順手抓到同一塊的第二個範圍 bug：`approval/request` 廣播給**所有**訂閱者，沒依 session 過濾——A 對話的分頁會跳出 B 對話的 dialog，使用者在看不到上下文的情況下按放行。

> 一個東西該存在哪裡，看的不是「誰在用它」，是**「它的生命週期屬於誰」**。

順帶一提，協定用 `decision: "once" | "always" | "deny"` 而不是 `granted` + `always` 兩個布林——後者拼得出「永遠拒絕」這個沒實作的組合。跟 `ExecutionWorld` 同一條原則：**讓非法狀態無法被表達**。

### 測試從空目錄開始 = 看不見「既有資料」那一整類問題

加了一個 `sessions.title` 欄位，測試全綠，使用者一開就爆：

```
sqlite3.OperationalError: no such column: sessions.title
```

`create_all` 只建**缺少的表**，不會補**缺少的欄位**。而 381 個測試沒有一個抓到，因為
**每個測試都用 tmp_path，永遠不會遇到既有資料庫**。

這不是漏寫一個 case，是一整類問題的**結構性盲點**：任何「從舊狀態升上來」的路徑，
在「每次都從乾淨狀態開始」的測試裡都是隱形的。

所以補的測試是**手工造一個舊版資料庫**（用原始 sqlite3 建出沒有 title 的表、塞一筆
資料），再用新程式打開它。

> 問自己：**這個測試有沒有走過使用者真正會走的那條路？** 全新安裝與升級是兩條路。

修法用 SQLite 內建的 `PRAGMA user_version`。一個判斷很容易寫錯：**分辨新舊要看「表在
不在」，不能只看版本號**——第一版沒寫版本號，所以既有與全新的都是 0，只看版本號會把
既有的當成全新的、跳過遷移。

### 「加密」很容易做成安全劇場

使用者問「api key 能不能加密」。誠實的答案是：**能，但金鑰檔就在旁邊，任何讀得到這兩個
檔的人都能解出來**。這無法避免——harness 必須自己拿到明文去呼叫 LLM。

| 擋得住 | 擋不住 |
|---|---|
| 誤貼設定檔、螢幕分享、log 印出來 | 拿到整台機器的人 |

所以真正的解法不是加密，是**讓值根本不進這個應用**：只存環境變數名稱，每次請求才解析。
UI 預設就選它，並在選項旁邊寫出取捨。

> 安全功能要先講清楚**它不防什麼**。只講防什麼的東西會讓人高估自己的處境。

### 用型別擋外洩，不要靠記得過濾

金鑰的進出用兩個型別：`CredentialIn`（可能帶值，只往伺服器送）與 `CredentialOut`
（**裝不下值**，只有來源、名字、「解析得出來嗎」）。

想不小心把金鑰送回瀏覽器都做不到。這比「記得在序列化時過濾掉」可靠——後者只要有人加一
個新端點忘了過濾就破功。

而且它推出兩個 UI 行為，那些**不是設計選擇，是唯一可能的做法**：編輯時金鑰框永遠是空的
（沒東西可回填）、留白＝沿用已存的。

### 同一份資料，兩種形狀

自動命名的標題存成 `session/title` **事件**而不是欄位，跟 `approval/always` 同一個理由：
log 是真相，所以持久化、fork、匯出全部免費附帶。

但**列清單不能為了拿名字就 hydrate 整份 log**——那樣懶載入就白做了。所以 DB 另外有一個
去正規化的 `title` 欄位當快取，寫入時順手更新。

> 兩份不是重複，是**兩種用途**：log 是真相，欄位是索引。重點是註解裡要寫清楚誰是真相。

### 不變式的回報會出現在當初沒想到的地方

`Model-visible ⟺ logged` 當初是為了「重播畫面」定的。做重跑（評測）的時候才發現：因為
這條守住了，**每一場真實對話本身就是一筆評測資料**——不必另外建評測集，不必問使用者
「你當時怎麼操作的」。

一般作法是等到要做評測時才開始收集資料，那時候才發現該記的沒記。

> 教訓：不變式值不值得，不能只用「它現在幫我解決了什麼」來算。

### 要比較兩次執行，得先把世界凍住

重跑如果讓工具真的執行，差異就有**兩個變因**：模型變了、世界也變了（第一次跑的時候檔案
被改過）。兩個變因混在一起，比對結果不能歸因給任何一個。

所以重跑用**錄下來的工具結果當替身**，把世界凍在當初那一刻，剩下的差異全部歸給模型。

代價要說清楚：這樣評的是**模型的決策品質**，不是端到端正確性。想驗端到端要另一種模式
（複製乾淨工作區真跑）。**兩種模式回答不同的問題，不是一個比較好。**

### 從 log 抽輸入是減法，而且抽多了比抽少了危險

不是每一則 `user/message` 都是使用者說的話——動態 context 物化、工具的後續補充走的是
同一個事件型別。把它們一起當輸入重跑，等於自己編了一段現實中沒發生過的對話，而且那些
context 這次還會被重新產生一份，同樣的東西進去兩次。

同一類的還有三個：被壓縮遮蔽的事件、同一個 turn 裡的 steering、被 `blocked` 的空 turn。

> 一個事件型別可以有很多來源。**看型別不夠，要看 `source`。**

### 比對工具的價值不在評分，在篩選

文字相似度回答不了「新版本比較好嗎」：同一件事換個說法相似度就掉，胡說八道的版本可能
字面上跟原文很像。誠實一點的問法是——**這 20 個 turn 裡，哪 3 個值得我親自看？**

所以判定分強度：客觀事實（結束原因變了、工具序列變了）排在主觀提示（回覆不像）前面。
之後接 LLM 評審也只掛在主觀那一條上，前面兩條永遠不需要模型。

> 承認一個指標只是篩選器，比假裝它是分數有用。

### 差異要雙向數

比對兩次執行時，直覺只會數「新出現的東西」（沒錄到的呼叫）。但**「消失的東西」通常更
嚴重**——新版本偷偷少查了一次資料，比多查一次危險得多。

所以工具替身同時回報 `misses`（新叫了但沒錄到）與 `unused`（錄了但這次沒叫）。

### 短路的 listener 會讓「排在它後面」變成「不存在」

無人值守的預先授權寫好了、測試也寫好了，跑起來卻還是跳出核可對話框。

原因：權限政策收到要核可的工具時直接回 `Ask` 而**不呼叫 `next_()`**——那是刻意的短路
（不變式 #3）。於是排在它後面註冊的 listener 根本沒被執行到。修法是 `prepend=True`。

真正的教訓不是「記得 prepend」，是：

> **在一條可以短路的鏈上，「有沒有註冊」跟「會不會被執行」是兩件事。**

而且這種錯的症狀是**卡住**，不是報錯。凌晨的排程卡在一個沒有人會回答的核可上，跟
排程根本沒跑，早上看起來完全一樣。

### 「沒有人在」不是把防護關掉的理由，是換一個授權來源

排程 turn 沒有人可以按核可。最省事的作法是開 `allow`——那等於為了跑排程，在系統上開了
一個繞過所有權限政策的後門。

正解是**預先授權**：job 事前宣告白名單。授權的**來源**變了（不是當場問人，是寫在設定
裡），但守衛照跑、拒絕照樣是拒絕。白名單只能跳過「問人」這一步。

> 一般化：**當一個安全機制的前提消失時，要找的是那個前提的替代品，不是機制的開關。**

### 靜默的失敗要主動說出來，而且說的管道要跟成功的不一樣

互動使用時失敗是自曝的——使用者盯著畫面。無人值守不是：**「報告沒寄來」跟「今天沒異常」
在收件匣裡長得一模一樣**，而且會一直長得一樣，直到有人月底對帳。

所以 job 有一個 `notify_on_error`，而且失敗通知的主旨帶 `[排程失敗]` 前綴——跟正常報告
用同一個管道但長得不一樣，才不會被當成又一封日報略過。

### 限制要放在做不到的那一層，不是請求的那一層

資料來源要唯讀。可以在 system prompt 寫「請不要 DROP TABLE」，也可以用
`file:...?mode=ro` 開連線。

前者是一個**請求**——模型有一天會照著自己的推理決定那個請求不適用。後者是**做不到**。

關鍵字檢查（擋 `ATTACH` 那種）留著，但它的定位跟憑證遮蔽一樣是**第二層保險**：擋掉一部
分明顯的東西，主線永遠是「那件事在這條連線上做不到」。

> 同一條線也解釋了為什麼資料庫不能放在 workspace 裡：放進去，`read` 就把整份讀走了，
> 受控查詢那一層等於不存在。

### 提示詞是建議，不是保證

真實模型第一次跑報表 job 時，跳過 `data_describe` 直接猜表名，撞牆才回頭查結構——工具
描述裡明明寫著「查詢之前先看這個」。

它一輪就自己修正了，所以**不是 bug**：`data_describe` 存在的意義就是給它一條修正的路。
但這說明真要保證，得讓那件事在**介面上做不到**，而不是在文字裡拜託它。

那個成本這次不值得付。重點是知道自己買的是哪一種：**建議便宜但機率性，保證貴但確定。**

### 模型不知道今天幾號，而且那個錯會偽裝成資料問題

問 gpt-4o「L3 這條線 8 月的不良率怎麼樣」，它產生了：

```sql
WHERE line = 'L3' AND date LIKE '2023-08%'
```

——訓練時期的年份。查無資料，然後它回報「這段期間沒有生產紀錄」。

**這個錯的症狀是「資料有問題」，不是「模型不知道日期」**，所以查起來特別花時間。
互動使用時通常不會發現，因為使用者常常順口帶了日期進去。

修法是一個三十行的插件。真正的教訓是：**模型缺的常識，缺的時候不會說「我不知道」，
它會用一個看起來合理的值把洞補起來。**

### 漸進揭露是「省 context」，不是「省 IO」

skill 的正文不進 system prompt，要模型自己呼叫工具載入。第一直覺會把它想成延遲載入
（省磁碟）——但 skill 檔案只有幾 KB，磁碟根本不是問題。

省的是**模型的 context**：三十份正文全塞進 prompt，等於每一次請求都付一次全部領域知識
的錢，而且真正相關的那一份會被淹沒。

想通這點之後實作反而變簡單了：provider 可以一次把正文全讀進記憶體，**要控制的只是
「什麼東西進得了請求」**。

### 「預設關閉」有時候是安全屬性，不是偏好

skill 的正文會進 system prompt。所以「誰能寫 SKILL.md，誰就能對模型下指令」。

預設全關之後，這件事就需要一個人按下去才會發生——一個看起來像 UX 偏好的預設值，
實際上是防線。配套是「關著的連 `get()` 都拿不到」，不然「關掉」只是不列在目錄裡，
模型照樣叫得動。

> 反過來也成立：**看到一個「預設開啟」，要問它關掉的時候擋住了什麼。**

### 掛載順序：「A 在 B 之後才存在」的錯不會報錯

`SkillRegistry` 一開始在 `start()` 裡掃描 skill 目錄，結果一份都掃不到。

原因：provider 是插件註冊的，而那些插件宣告 `inject` 了 `skills`，所以一定在
`SkillRegistry` 掛好**之後**才掛上。`start()` 執行時註冊表是空的。

跟 prepend 那個問題同一類——**症狀是東西就是沒出現，不是報錯**。收斂式掛載讓「順序不
影響結果」，但它保證的是「依賴一定先於被依賴者」，不是「所有人都在你的 start() 之前」。

### 收別人的內容進產品，第一個門檻是授權不是品質

去找「有名的 skill」時，最有用的四個（`xlsx`/`pdf`/`docx`/`pptx`——正是產報表要的）
**授權上不能用**：它們綁定「使用 Anthropic 服務的協議」，而我們路由到 OpenAI 與本機模型。

而且同一個倉庫裡授權是**逐個資料夾**的：GitHub API 回報倉庫層級 license 是 `null`，
真正的答案在每個 skill 目錄自己的 `LICENSE.txt`。

> 教訓：**「這個很好用」是第二個問題。第一個問題是「我能不能散布它」**，而那個答案
> 常常不在倉庫根目錄。

### 給模型一份它照做不了的指引，比不給更糟

`writing-plans` 是很成熟的一份 skill，但它寫著
`REQUIRED SUB-SKILL: superpowers:subagent-driven-development`——我們沒有子 agent。

收進來的話，模型會照著讀到一半，然後卡在一個不存在的前置條件上。同理，
`systematic-debugging` 原版用相對路徑引用同目錄的三份技術文件，而我們的 agent 讀不到
skill 目錄裡的檔案——所以那三份被併成附錄，引用文字一併改寫。

> **移植第三方指引時，要檢查它假設的執行環境**，不只是內容品質。

### 驗證要用正式的載入器，不要另寫一套

安裝指令需要在裝進去之前確認 SKILL.md 是好的。最快的寫法是在安裝指令裡自己 parse 一次
frontmatter。

那樣會有兩套判斷，而它們遲早會分岔——「安裝說沒問題、設定頁說讀不進來」，那時候誰對誰
錯沒有人說得清。所以安裝改成把下載結果解到一個暫存目錄，**用同一個 `FileSkillProvider`
掃一次**，過了才 rename 進去。

> 一般化：**驗證器與消費者要是同一個**，不然驗過的東西還是可能被拒絕。

### 解壓縮網路上下載的東西是攻擊面

tar 可以夾帶 `../` 或絕對路徑，解壓縮時直接寫到目錄外面；symlink 可以指到
`/etc/passwd`，之後任何讀取都跟著走出去。

`tarfile` 預設**不會**幫你擋（Python 3.12 才有 `filter=` 預設值的改變）。所以每一個
member 都要逐一 resolve 後確認還在目標目錄底下，而且非一般檔案／目錄的項目一律不解。

### 搜尋屬於接縫，不是工具自己 walk

寫 `grep` 時最直覺的作法是在工具裡 `os.walk`。那樣會**把「檔案在哪裡」這件事洩漏到
Consumer 層**——換成容器或遠端 fs 時，工具就得知道自己現在在哪一種環境，接縫就白做了。

所以 `search` 加在 `FileSystem` 的 Definition 上。附帶好處：容器裡的 provider 可以
直接跑 ripgrep，快好幾個數量級，而工具一行都不用改。

> 判準跟一開始那條一樣：**換部署環境會換的做法 → 接縫。**

### 搜尋工具的價值是縮小範圍，不是搬運內容

`grep` 回的是 `檔案:行號: 該行`，不是命中的檔案內容。回整個檔案的話，模型還是得自己
找，而且 context 已經被吃掉了。

同一條線推出三個限制，每一個都有具體的災難場景：

- **跳過 `node_modules` / `.git` 那類目錄** —— 不只是慢，是那裡面的東西不是使用者寫的，
  搜到了只會把真正的命中淹掉
- **單行截到 400 字** —— 壓縮過的 JS 是一行三百萬字元，一筆命中就能把 context 吃光
- **預設上限比 provider 的硬上限小** —— 一次回兩百筆等於沒縮小，而那兩百行會**留在
  session log 裡，之後每一次請求都重送一遍**

最後那點是搜尋工具特有的：一般工具的輸出過大只是這一次貴，**進了 log 的輸出是每一次都貴**。

### 待辦清單要擋掉「看起來很有效率」的狀態

`todo_write` 拒絕同時有兩項 `in_progress`。這不是格式潔癖——三件事同時做在清單上很漂亮，
實際上就是失焦的樣子。擋掉它，模型就必須決定現在到底在做哪一件。

> **驗證規則可以拿來塑形行為，不只是防止壞資料。**

另外它用「整份取代」而不是「加一筆 / 改一筆」：增量 API 需要 id，而模型很會把 id 弄錯。
整份送的話狀態永遠自洽，代價只是多幾十個 token。

### 型別註冊表回的是宣告物件，不是名字

`TODO_WRITE = register_event_type("todo/write")` 回的是 `EventTypeSpec`。直接
`session.append(TODO_WRITE, ...)` 會爆——而且錯誤訊息一眼看得懂：

```
事件型別 "EventTypeSpec(name='todo/write', ...)" 未註冊
```

這是不變式 #5（錯誤設定大聲失敗）在自己身上生效。如果 append 對未知型別是寬容的，
這個錯會變成「事件寫進去了但沒有人認得它」，而那要到重播時才會發現。

### 一個「順序」不是天生就唯一的

壓縮第二次時炸掉：`SurfaceError: source_event_seqs 沒有列出被遮蔽的節點：[254]`。

原因是我拿 **seq 大小**判斷「哪些節點算舊的」。而 replace 過的 surface 上，seq 順序跟
**位置**順序不一致——上一次的摘要 seq 很高（它是後來才寫的），位置卻在最前面（它站在
被它取代的那段歷史的位置上）。

`ReplaceOp` 的註解早就寫了這件事（「比的是它們在 surface 上的位置」）。我讀過那段註解，
還是照 seq 排序寫下去了。

> 教訓：一個資料結構裡同時存在**兩種順序**時，每次排序都要問「我要的是哪一種」。
> 而且這種錯不會在第一次出現——要等到那兩種順序真的分岔（第二次壓縮）。

補充一句：這個錯是**在寫入點**被擋下來的，不是在模型收到壞歷史之後。append-only + 寫入
時驗證的設計，讓一整類「歷史被寫壞」的 bug 不可能落地。

### 有損壓縮的損失會複利

實測（門檻調到極小、逼它每輪都壓）：連續講四件事，第二次壓縮是在**摘要上再摘要**，
其中一件事就這樣掉了。

這不是 bug，是有損壓縮的本質。重點是三種緩解手段各有代價，**沒有免費的那一個**：
提高保留輪數 → 壓縮效益變小；提高門檻 → 更逼近爆掉的邊緣；舊摘要原樣保留 → 摘要
無限長大。

> 做有損的東西時，要能講出「損失長什麼樣、什麼時候會痛」。講不出來就是還沒想清楚。

### 委派的價值不是平行，是不要讓吵的東西進來

第一直覺會把子 agent 想成「同時做很多事」。實際上它解決的是另一個問題：一個「翻三十
個檔案找 X」的任務，會在主對話裡留下三十份檔案內容，而那些內容**之後每一次請求都要
重送**，價值卻在拿到答案那一刻就結束了。

所以判準是「**過程很吵、結論很短**」。反過來（過程短、結論要細節）委派只是多繞一圈。

推論出一條硬規則：**子 agent 看不到父的歷史**。看得到就等於把省下來的 context 又貼
回去。代價是任務描述必須自足——而那正好逼呼叫端把任務想清楚。

### 工具參數的格式是模型猜的，不是它讀來的

`grep` 的 `glob` 參數，我只拿**檔名**比對。真實模型很自然地傳了 `**/*.py`——那是別家
搜尋工具的慣例——於是永遠不中。而它的反應不是報錯，是**再試一次**：實跑時連續三次
空結果。

描述裡寫「例如 `*.py`」沒有用。模型是照它學過的慣例猜，不是照你的描述填。

> **猜得合理的寫法就該接受。** 這比把描述寫得更精確可靠得多，因為前者是程式碼，
> 後者是請求。

### 模型撞到錯誤時，第一個懷疑的不是自己

使用者說「檢查 workspace/cart.py」，而 `workspace/` 本身就是工作區的根——正確的路徑是
`cart.py`。system prompt 從來沒講過工作區在哪。

模型照字面去讀，拿到「檔案不存在：workspace/cart.py」。**它的結論是「這個檔案不見了」，
不是「我的路徑寫錯了」**——然後連續猜錯四次，中間還發了兩封通知說檔案遺失，最後對一個
不存在的檔案下了 edit。

錯誤訊息裡明明有那個相對路徑，但那句話幫不上忙：**它看不出那個路徑是相對於誰**。

補上一段 prompt section 講清楚根在哪之後，同一個問題它一步就自我修正了。

> **位置資訊要先講，不能等它撞牆再從錯誤訊息裡推。** 更一般地：模型缺的環境常識
> （今天幾號、我在哪、能碰什麼），缺的時候不會說「我不知道」，它會用一個看起來合理
> 的假設把洞補起來，然後**把後續所有證據都解釋成別的問題**。

同一類的還有 `time_context`——兩個 bug 的形狀一模一樣，都是「常識沒講，模型自己編一個」。

### 工具只要在手邊，模型就會用

實測時模型為了回報一個**自己搞出來的**路徑錯誤，主動發了兩封通知。沒有人叫它通知任何
人；`notify` 只是剛好掛在工具集裡。

本機收件匣無害，但同一份程式接上真的 SMTP，那就是兩封自作主張的信寄了出去。

修法不是把描述寫得更嚴格（那是請求，不是保證），是**把它從預設工具集拿掉**：排程 job
在白名單裡寫了 `notify` 才會拿到，而且是註冊進那個 agent 自己的 scope。

> 一般化：**有外部副作用的工具，預設不該在環境裡。** 判準是「這個動作出了系統嗎」——
> 寄信、發推、呼叫外部 API 都算。工具集不是能力清單，是**環境**，而模型會用完環境裡
> 的每一樣東西。

配套的一句話：無人值守的 turn 需要輸出裝置，**互動的 turn 有使用者**——使用者要寄信，
自己按送出就好。

### 「啟動完成」印在綁埠之前，就等於在說謊

使用者連續兩次以為後端起來了。畫面上是：

```
API   http://127.0.0.1:8000/api/info
INFO:     Application startup complete.
ERROR:    [Errno 48] address already in use
INFO:     Application shutdown complete.
```

uvicorn 先跑 lifespan（印「啟動完成」）才去綁埠。所以順序是「成功 → 錯誤 → 關閉」，
而真正的原因夾在中間一行英文裡。**看起來像起來了然後掛掉**，不像「根本沒起來」。

修法是在印任何橫幅之前**自己試綁一次**，佔用就直接離開（離開碼 2），並且用 `lsof`
說出是哪個行程。

> 一般化：**任何「我準備好了」的訊息，都要排在真正會失敗的那個動作之後。**
> 順序錯了，訊息就從資訊變成誤導——而且是最貴的那一種，因為它讓人往錯的方向查。

**然後這個修法自己出了 bug。** 探測器沒設 `SO_REUSEADDR`，而 uvicorn 有設——所以剛
關掉的伺服器留下的 TIME_WAIT socket 會讓探測器綁失敗，但 uvicorn 其實綁得上。使用者
下一次啟動就這樣被擋掉，而且因為 `lsof` 查不到任何 listener，訊息裡連 PID 都印不出來
（那本來就是「這裡怪怪的」的線索）。

> **探測器要跟被探測的東西用同一組條件。** 我當時還特地寫註解說明為什麼不設
> `SO_REUSEADDR`——理由聽起來合理（「要測真的綁不綁得上」），但問的是錯的問題：
> 要問的不是「這個埠乾不乾淨」，是「**uvicorn 綁不綁得上**」。

### 技能沒觸發時，先懷疑 description 不是模型

`data-analysis` 的 description 原本寫「用 data_query **分析**結構化資料時使用」。
使用者問「L3 八月的不良率是多少？」——那在模型眼裡是**查詢**不是分析，所以沒載入。
連「幫我寫一份分析報告」那種任務裡也沒載入（那一場只載了 report-writing）。

改成從**觸發語**開頭（「包括『X 是多少』『查一下 Y』這種看起來只是查數字的問題」）
之後，同一題第一個動作就變成 `skill(data-analysis)`。

> **description 是路由訊號，不是摘要。** 寫「這個技能在做什麼」會漏掉一半該觸發的
> 場合；要寫「**使用者會怎麼開口**」。

### 技能改變過程的形狀，不保證答案正確

同一題、同一個模型、只差技能開關的 A/B：

- **關**：猜表名撞牆 → describe → 「約 4.62%」（一個數字，沒有母數、沒有基準）
- **開**：先載技能 → 直接 describe（不猜）→ 用技能正文裡的 `WITH baseline` 範例 →
  帶基準（3.61%）、指出異常、有高低區間

差別很清楚。**但開的那次把異常日期講錯了**（說 8/15，實際是 8/8 與 8/10）。

> skills 包能賣的是**分析的方法論**，不是**答案的正確性**。這條界線要先講清楚，
> 不然客戶會拿一份講錯日期的報告來問「你們的 AI 不是很厲害嗎」。
> 要保證正確性得靠別的東西：交叉驗算、把關鍵數字附上查詢、或人工複核那一步。

### log 存了 system prompt，所以「當時到底看到什麼」是可以回溯的

要判斷一次測試是實驗組還是對照組，不必問使用者——`request/header` 事件裡有那次請求
的完整 system prompt，直接讀出當時目錄裡有哪些技能：

```
web-1：當時開著的技能 = ['data-analysis', 'report-writing']
web-2：當時開著的技能 = ['report-writing']
```

這是 `Model-visible ⟺ logged` 在**除錯**上的紅利。第一天定這條不變式時想的是重播與
評測，沒想到它會在「這次實驗的條件到底是什麼」這種問題上省下最多時間。

### 一次跑不能下結論——同一題四次，兩對兩錯

D4「L1 8/3 的不良率是多少？跟平常比呢？」跑四次：兩次答對，兩次把日期講成別天
（8/16、8/15）。**每一次的 SQL 都是對的**——錯在讀自己工具結果那一步。

如果只跑一次，結論會是「這個功能好了」或「這個功能壞了」，而兩個都不對。

> 這正是 `eval/` 重跑存在的理由，而我到現在才真正體會到：**評測不是為了知道「行不行」，
> 是為了知道「多常行」。** 一次跑產生的是軼事，不是資料。

順帶：同一題 D3 跑兩次，一次載入技能、一次沒有。**漸進揭露本身也是機率性的。**

### 示範資料自相矛盾，任何拿它做的分析都是廢的

我在生成器裡埋了「L1 8/3 停機 310 分鐘」當異常，但**沒有讓產量跟著掉**——結果那天
停了五個多小時卻做出高於平均的產量。

拿這份資料問「停機對產量的影響」，得到的答案不管是什麼都沒有意義。而測試通不過測試
不出這件事：資料在語法上完全合法。

> **示範資料要能被追問。** 埋異常的時候，要連它的**下游效果**一起埋——不然它只是一個
> 對不上任何東西的數字。

### 技能裡的程式碼範例不是說明，是模板

`data-analysis` 的範例 SQL 用了 `:target` 佔位符，而且回傳所有產線。模型逐字照抄，
把佔位符填成今天，或是拿到三列之後挑錯一條。

> **模型會照抄範例，包括你以為它會替換掉的部分。** 範例裡留佔位符，等於留一個它一定
> 會填錯的洞。寫死具體值反而更安全——它照抄的時候至少抄到的是對的形狀。

---

## 問題記錄

> 格式：`### Q: 問題` + 日期 + 答案摘要

（尚無）
