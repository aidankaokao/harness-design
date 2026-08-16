# 持久化設計

`seams/persistence/` 的設計。實作前先定案，因為**匯出格式定錯之後改的代價很高**——
它是之後評測管線（`product-architecture.md` §6）的地基。

**狀態：§2–§11 已實作**（`seams/persistence/`、`core` 的 `SessionStore.restore` 與
`CreateAgentOptions.resume`、`app/compose.resume_agent`）。**重跑還沒做**（§7）。
兩個陷阱各有一個釘住它的測試，見 `develop/tests/seams/test_persistence.py`。

---

## 1. 三種持久化，三條相反的規則

| | Session log | 帳號記憶 | 角色權限 |
|---|---|---|---|
| 形狀 | **append-only 事件** | 可變的小狀態 | 設定 |
| 屬於 | 一個對話 | 一個帳號 | 一個角色（多帳號共用） |
| 改動頻率 | 每一步 | 偶爾 | 很少 |
| **resume 時** | 原樣重建 | **回放當時的值** | **一律用現在的** |

**記憶要回放當時的**：記憶會進 prompt，而不變式 #1 是「Model-visible ⟺ logged」。只存
「現在的記憶」的話，重播三個月前的對話會注入**今天的**記憶，那份 log 就不再能解釋模型
當時看到什麼。所以記憶**儲存**與記憶**注入**是兩件事——注入必須物化進 log
（`_materialize_contexts` 已經在對動態 context 做這件事）。

**權限要永遠用現在的**：它是安全控制。角色被拿掉 `shell` 之後，resume 舊對話不能把權限
拿回來。讓權限時光旅行等於權限提升。

**兩條規則的交界已經是對的**：`approval/always` 是 session 事件，會跟著 log 復原——但它
只能跳過「問」，不能跳過「拒絕」。`permission.py` 的 `read-only` 在詢問**之前**就 Deny，
`always_allowed` 只在政策回傳 `Ask` 之後才被查。session 層的授權永遠不會超過當下的角色
權限。

**本次範圍：只做 Session log。** 記憶與權限等有帳號機制再說，這裡只保證不擋路（§9）。

---

## 2. 接縫形狀

`ctx.persistence`，**單一實作**（用 SQLite 還是 Postgres 是部署決定）。

| 角色 | 檔案 |
|---|---|
| Definition | `seams/persistence/types.py` — ABC、`StoredSession`、錯誤型別 |
| Provider | `seams/persistence/sqlite.py` — SQLAlchemy Core + SQLite |
| Consumer | 同一個插件訂 `session/event` 與 `session/flush`；`app/api.py` 呼叫讀取面 |

寫入是**訂閱者**，讀取是**服務呼叫**——兩者並存不衝突，插件同時做這兩件事。

---

## 3. Schema

```sql
sessions(
  id            TEXT PRIMARY KEY,
  version       INTEGER NOT NULL,   -- SESSION_FORMAT_VERSION，restore 時要比對
  created_at    INTEGER NOT NULL,
  cwd           TEXT,
  parent_session TEXT,
  seed_length   INTEGER NOT NULL DEFAULT 0,
  delegation_depth INTEGER NOT NULL DEFAULT 0,
  owner         TEXT NOT NULL DEFAULT 'guest',
  event_count   INTEGER NOT NULL DEFAULT 0,   -- 列表用，免得 COUNT(*)
  updated_at    INTEGER NOT NULL
)

events(
  session_id        TEXT NOT NULL,
  seq               INTEGER NOT NULL,
  type              TEXT NOT NULL,
  time              INTEGER NOT NULL,
  data              TEXT NOT NULL,   -- JSON
  ignorable         INTEGER NOT NULL DEFAULT 0,
  source_event_seqs TEXT,            -- JSON array 或 NULL
  surface_op        TEXT,            -- "append" 或 {"start":n,"end":m}，非 surface 為 NULL
  PRIMARY KEY (session_id, seq)
)
```

`SessionHeader` 對到 `sessions` 是 1:1——它的 docstring 早就寫著「刻意不放進事件 log，
它是儲存層的事」。

**主鍵 `(session_id, seq)` 讓資料庫自己守住「不可跳號、不可重複」**，不必信任應用層。

### ⚠️ 陷阱三：`create_all` 不會補欄位

它只建**缺少的表**。加一個欄位而沒有遷移的話，既有使用者的資料庫會在下一次查詢時
`no such column` ——而**測試抓不到，因為每個測試都從空目錄開始，永遠不會遇到既有資料庫**。

用 SQLite 內建的 `PRAGMA user_version` 做最小遷移：

| 情況 | 做的事 |
|---|---|
| 全新資料庫 | `create_all` 建出最新結構 → 版本直接標成最新，**不跑遷移** |
| 既有資料庫 | 表已存在 → 從目前版本逐步跑遷移補欄位 |

分辨方法是**先看表在不在**，不能只看 `user_version`——第一版沒寫版本號，兩種情況都是 0。

**改 schema 就要 `SCHEMA_VERSION += 1` 並加一條遷移。** 遷移用檢查達成冪等
（`PRAGMA table_info` 比對），不是吞例外——吞例外會連真正的錯誤一起吞掉。

欄位一律存 JSON 文字，不用 SQLite 的 JSON1——我們不需要查進去，而且之後換 Postgres
不用改編碼。

---

## 4. 寫入路徑

### 緩衝，在 turn 邊界同步刷

不能每個事件同步落盤：一次真實任務的 751 個事件裡 **644 個是 `assistant/chunk`**，
每個 token 一次 fsync 會把串流延遲搞爛。

```
session/event  →  緩衝
turn/end       →  flush（同步，等寫完）
```

turn 邊界是唯一安全的檢查點——這條在 fork / compaction 已經成立，寫入也沿用。

中途崩潰會掉尾巴，**那沒關係**：那個 turn 本來就沒跑完，復原時補一筆
`turn/end reason="interrupted"`。這個原因碼早就存在，docstring 寫著「崩潰復原時，替一個
永遠沒關上的 turn 補上的收尾」。

### chunk 必須存，不能為了省空間丟

推導出來的，不是偏好：

1. `assistant/message` 用 `source_event_seqs` 指向組成它的 chunk → 丟掉就是**懸空引用**，
   違反「絕不靜默跳過缺失的引用」
2. `seq == len(log)` → 丟掉任何一筆就跳號，下次 `_verify_seed` 直接拒絕整個 session

量大是 compaction / 封存要解的問題，不是持久層可以偷的懶。

---

## 5. 讀取路徑

### 懶載入

開機只讀 `sessions` 的 metadata。**第一次打開某個對話才把它的事件灌進記憶體**，否則
100 個對話 × 1 萬事件會在啟動時全進 RAM。

### ⚠️ 陷阱一：restore 之後 log 會比 DB 多一筆

`Session.__init__` 在收到 `seed` 時會補一筆 `session/end-seed` 標記，**而那次 append 發生在
`SessionStore._enter()` 掛上 publisher 之前**——所以它不會發 `session/event`，也就不會被
寫進 DB。

後果是：DB 有 `0..N`，記憶體有 `0..N+1`，下一筆新事件是 `N+2` → **DB 缺 `N+1`**。主鍵擋不
住缺號，但**下一次重啟時 `_verify_seed` 會拒絕整個 session**。這是最糟的那種 bug：測試時
正常，隔一天才爆。

**解法**：hydrate 之後立刻對帳——

```python
loaded = store.load_events(session_id)
session = sessions.restore(header, loaded)
# log 比 DB 長就把差額補寫回去。這一行不能省。
persist(session.events[len(loaded):])
```

### ⚠️ 陷阱二：`create()` 會把 `created_at` 與 `version` 重新產生

`SessionStore.create()` 內部是 `created_at=_now_ms()`、`version=SESSION_FORMAT_VERSION`。
restore 走 `create()` 的話，**每次重啟舊對話的建立時間都會變成現在**，而且格式版本會被
悄悄「升級」成當前值——那正好讓 `version` 這個欄位失去意義。

**解法**：core 加一個 `SessionStore.restore(header, events)`，跟 `create` 分開。理由跟
`AgentRegistry.create` / `dispose` 一樣——建立與復原是兩件事，硬塞成一堆可選參數只會讓
兩邊都不清楚。

restore 時若 `stored.version != SESSION_FORMAT_VERSION` → **大聲失敗**，不要猜。

### 中斷的 turn

hydrate 完用既有的 `ends_outside_turn(events)` 檢查；結束在 turn 裡面就補一筆
`turn/end reason="interrupted"`（那筆會正常發布，所以會被寫進 DB）。

---

## 6. ⚠️ 資料庫不能放在 workspace 裡

這條比上面所有細節都重要。

`ctx.world` 允許 agent 讀寫 workspace 內任何檔案。**session.db 放在 workspace 裡，agent 就
能把它當普通檔案讀走——包含其他對話的完整內容。** 憑證遮蔽只擋 `tool/result` 裡的值，
擋不住「整個資料庫被當檔案讀出去」。

預設 `~/.harness/state/sessions.db`，可用 `--state-dir` / `HARNESS_STATE_DIR` 覆寫。
**啟動時檢查它不在 `world.workspace_root` 底下（含 symlink 解析），在裡面就拒絕啟動。**

---

## 7. 匯出

**匯出是傾印，不是翻譯。** 格式一旦要轉換，去識別化與重跑就會各自長出自己的解析器。

JSONL，第一行 header、其後每行一個事件，欄位就是 §3 的欄位：

```jsonl
{"kind":"header","id":"web-1","version":0,"created_at":1786772841126,"cwd":"/Users/x/scratch",...}
{"kind":"event","seq":0,"type":"turn/start","time":1786772841126,"data":{"turn":1}}
{"kind":"event","seq":1,"type":"step/start","time":1786772841126,"data":{"turn":1,"step":1}}
```

- **本次做匯出，不做重跑**——但格式現在就要定，它是評測管線的地基
- 去識別化是**這個格式上的一個轉換**，不是匯出的一個選項。分開才能各自演進
- 匯入（給重跑用）晚一步，但格式保證是同一份

---

## 8. 刪除：硬刪，刪除前可匯出

決定：**硬刪**。`DELETE FROM events WHERE session_id=?` + `DELETE FROM sessions`，外鍵
`ON DELETE CASCADE`。

不做軟刪，因為資料庫裡養一堆「其實已經刪了」的資料，之後每個查詢都要記得排除它們，漏一
次就是資料外洩。**封存走匯出那條路。**

UI：確認框加一顆「先匯出」——按了先下載 JSONL 再刪。目前的文案「目前沒有復原機制」在有
匯出之後要改。

---

## 9. 為記憶與權限預留了什麼（本次不實作）

- `sessions.owner` 現在填 `'guest'`。之後接帳號不必對著有資料的表做遷移
- 記憶的注入路徑已經存在（`_materialize_contexts` → `user/message` 帶 `source`），所以
  記憶 store 之後可以是**完全獨立的一張表**，不必碰事件 log
- 權限**不寫進任何持久化的 session 狀態**。它在 agent 建立時從角色設定讀，每次都重讀

---

## 10. 對現有行為的影響

| 位置 | 現在 | 之後 |
|---|---|---|
| `GET /api/sessions` | 從 `ctx.agents.list()`（只有活著的） | 從儲存層列 metadata，帶 `active` 標記 |
| `require_agent` | 不在註冊表就 404 | **先嘗試 hydrate**，喚不到才 404 |
| 開機 | 沒有 session 就開新的 | **列出舊的讓使用者選**（不自動接續） |
| 前端側邊欄 | 只有活著的 session | 要能顯示未載入的舊對話（點了才 hydrate） |
| `DELETE /api/sessions/{id}` | 只拆記憶體 | 同時刪 DB |

---

## 11. 已經賺到的

`approval/always` 是 session 事件 → **重啟後「本對話都放行」自動還在**。這是當初決定
「從 log 推導，而不是存在 provider 上」的回報，不用另外做。

---

## 12. 還沒決定

- **降版**：新版寫過的資料庫用舊版程式打開會怎樣？目前沒有防護
- **保留策略**：事件無上限成長。10 萬個事件的對話 hydrate 要多久？可能需要「只載入最後
  N 個 turn + 其餘按需」——但那要等真的痛了再說，不要現在猜
- **並行寫入**：目前一個行程一個 DB。多行程（CLI 與網頁同時開）會不會撞？SQLite WAL 應該
  夠，但沒驗證過
- **`session/flush` 失敗怎麼辦**：磁碟滿了、DB 鎖住。安靜重試？還是讓 turn 失敗？傾向後者
  （不變式 #1：進了模型請求的東西必須能重建），但要確認不會讓一次暫時性錯誤打斷長任務
