# Skill：一份寫給模型看的作業指引

實作在 `develop/harness_core/seams/skill/`，內建的在 `develop/harness_core/skills/`。

---

## 1. 格式：跟公開慣例一致

一個目錄、一份 `SKILL.md`：

```markdown
---
name: data-analysis
description: 用 data_query 分析結構化資料時使用——先看結構再查、用聚合不撈明細
when-to-use: 任何要從資料庫得出結論的任務
---

# 分析結構化資料
（正文，可以很長）
```

**刻意不發明自己的格式。** 這是 Claude Code 與 dsh 都在用的 Agent Skills 慣例，所以
網路上現成的 skill 直接放進來就能用，不必轉檔。目錄名不必等於 `name`——以 frontmatter
為準。

`allowed-tools`、`license`、`version` 這些額外欄位**保留但不解讀**。丟掉的話，之後要
支援就得叫使用者重裝一次。

---

## 2. 漸進揭露：只有 name 與 description 進 prompt

```
system prompt  ←  <available_skills> 只有名稱與一句話（便宜）
                       ↓ 模型判斷用得上
skill 工具     ←  完整正文（貴，而且只在需要時）
```

**這不是省磁碟。** skill 檔案很小，討論磁碟沒有意義。省的是**模型的 context**：
三十個 skill 的正文全塞進 system prompt，等於每一次請求都付一次全部領域知識的錢，
而且真正相關的那一份會被淹沒在裡面。

所以 provider 一次把正文讀進記憶體是可以的；控制的是**什麼東西進得了請求**。

`description` 有長度上限（1024 字）。把整篇說明塞進 description 會把漸進揭露整個抵銷
掉，而且是**安靜地**抵銷——功能看起來完全正常。

---

## 3. ⚠️ 預設全部關閉，而且那是一道防線

新掃到的 skill 一律是關的，要使用者明確打開。

理由不是偏好，是：**skill 的正文會進 system prompt，等於「誰能寫 SKILL.md，誰就能對
模型下指令」。** 預設關閉的話，就算有人（或 agent 自己）在被掃描的目錄裡放了一份，
也要有人按下去才會生效。

配套的兩件事：

- **關著的 skill 連 `get()` 都拿不到。** 不然「關掉」只是不列在目錄裡，模型照樣叫得動
- **不掃工作區。** 工作區是 agent 寫得到的地方。預設關閉擋得住自動生效，但少一條路
  本來就比多一條好

---

## 4. 來源與優先序

| 來源 | 位置 | rank | 說明 |
|---|---|---|---|
| `builtin` | `harness_core/skills/` | 600 | 跟著程式出貨 |
| `user` | `<state-dir>/skills/` | 400 | 使用者安裝的 |

**數字小的贏**，所以使用者裝的同名 skill 蓋過內建的——不然裝了自己的版本卻沒生效，
而且沒有任何提示。衝突會記一筆 log。

裝在 `state/` 而不是 `workspace/`，理由同 §3：`state/` agent 寫不到。

---

## 5. ⚠️ 掃描的時機

`SkillRegistry` **沒有 `start()`**。provider 是插件註冊的，而那些插件宣告 `inject`
了 `skills`，所以一定在這個 Service 掛好**之後**才掛上——在 `start()` 裡掃只會掃到
空的。掃描由 `compose()` 在 `ctx.start()` 之後呼叫一次。

這類「A 在 B 之後才存在」的錯，症狀都是**東西就是沒出現**，不會報錯。

---

## 6. 壞掉的 skill：不致命，但要看得見

被掃描的目錄裡有第三方檔案，**一份壞掉就開不了機是更糟的行為**。所以讀不進來的會被
跳過。

但也**不能靜默跳過**——那樣使用者的體驗是「我放進去了，它就是沒出現」，最難查。所以
問題被收集起來，設定頁列出路徑與原因（`GET /api/skills/problems`）。

---

## 7. 內建的六個

**自己寫的四個**（領域偏向製造業分析）：

| 名稱 | 管什麼 |
|---|---|
| `data-analysis` | 先看結構再查、用聚合、比率帶母數、異常跟自己的基準比 |
| `report-writing` | 結論先行、數字帶母數、主旨能單獨讀 |
| `root-cause-analysis` | 先確認現象再找原因、時間線、相關 ≠ 因果 |
| `code-review` | 正確性與生命週期優先於風格、一個有憑據的問題勝過十個 nit |

**收進來的兩個**（[obra/superpowers](https://github.com/obra/superpowers)，MIT）：

| 名稱 | 管什麼 | 收錄狀態 |
|---|---|---|
| `systematic-debugging` | 找到根因才准動手，症狀修復是失敗 | **已修改**（見下） |
| `verification-before-completion` | 宣稱完成之前先跑驗證、先拿證據 | 原樣 |

`verification-before-completion` 對**無人值守排程**特別有價值：沒有人會抓 agent 說謊，
所以「宣稱成功前先有證據」這條規則的價值比互動場景高得多。

### 收錄第三方內容的三條規則

1. **授權要允許散布**，而且 MIT/Apache 要求的著作權聲明要跟著放進去
   （每份技能目錄裡有 `LICENSE` 與 `NOTICE.md`）
2. **改了要註明**。`systematic-debugging` 原版把三份技術文件放在同目錄用相對路徑引用，
   而我們的 agent 讀不到那些檔案（§9）——留著等於叫模型去讀一份它拿不到的東西，
   所以併成了附錄 A/B/C
3. **不能靠自己的框架**。`writing-plans` 沒有收，因為它寫著
   `REQUIRED SUB-SKILL: superpowers:subagent-driven-development`——我們沒有子 agent，
   也沒有那份技能。**給模型一份它照做不了的指引，比不給更糟**

### ⚠️ 最有用的那幾個剛好不能收

`anthropics/skills` 的 `xlsx` / `pdf` / `docx` / `pptx` 正是「產報表」要的東西，
但它們是**專有授權**（「使用受你與 Anthropic 之間關於使用 Anthropic 服務的協議規範」）
——我們路由到 OpenAI 與本機模型，不能跟著產品出貨。同一個倉庫的
`skill-creator` / `internal-comms` / `mcp-builder` 等則是 Apache 2.0，**逐個資料夾的
`LICENSE.txt` 才是準的**，倉庫層級沒有單一授權。

---

## 8. 實跑觀察：漸進揭露會啟動，但不是每次

真實模型（gpt-4o）的兩次觀察：

- 「幫我寫一份 L3 產線 8 月的分析報告給主管」→ **第一個呼叫就是 `skill(report-writing)`** ✅
- 「L3 這條線 8 月的不良率怎麼樣？」→ 沒有載入任何 skill，直接查了就答

第二個例子裡 `data-analysis` 其實適用（它的規則會要求「比率帶母數」，而模型正好給了
一個沒有母數的 4.61%）。

> **目錄裡的指示是建議，不是保證。** 這跟 `data_describe` 那個觀察同一類
> （`scheduled-report-design.md` §8）。要保證，得讓那件事在**介面上做不到**——例如
> 第一個 step 強制先檢查技能。那個成本目前不值得付，但要知道自己買的是哪一種。

### ⚠️ 不觸發時，先懷疑 description 而不是模型

`data-analysis` 原本的 description 是「用 data_query **分析**結構化資料時使用」。
使用者問「L3 八月的不良率是多少？」——那在模型眼裡是**查詢**不是分析，所以技能沒載入，
連在「寫一份分析報告」那種明顯的任務裡也沒載入（那一場它只載了 report-writing）。

改成從**觸發語**開頭之後，同一題第一個動作就變成 `skill(data-analysis)`：

```
description: 任何要碰 data_query 的時候都用——包括「X 是多少」「查一下 Y」這種
             看起來只是查數字的問題。規則：先看結構再查、比率一定帶母數、…
```

> **description 是路由訊號，不是摘要。** 寫「這個技能在做什麼」會漏掉一半該觸發的
> 場合；要寫「**使用者會怎麼開口**」。這是調教 skills 包時第一個該調的東西。

### 實測 A/B：同一題、同一個模型、只差開關

| | 技能關 | 技能開 |
|---|---|---|
| 第一個動作 | 猜表名 `production_data` → 撞牆 | **`skill(data-analysis)`** |
| 有沒有先看結構 | 撞牆之後才 describe | 直接 describe，沒有猜 |
| SQL | `SUM(defect)/SUM(output)` | `WITH baseline AS …`（技能正文裡的範例） |
| 回答 | 「約 4.62%」 | 帶基準（3.61%）、指出異常日、有高低區間 |

⚠️ **但它把異常日期講錯了**（說 8/15，實際是 8/8 與 8/10）。

> 技能改變的是**過程的形狀**——問對問題、用對比法、不猜名字。**它不保證算對。**
> 這條界線要講清楚：skills 包能賣的是「分析的方法論」，不是「答案的正確性」。

### ⚠️ 載入 ≠ 照做，而且載不載入本身也不穩定

同一題跑四次的實測（D4：「L1 8/3 的不良率是多少？跟平常比呢？」）：

| 次 | 有沒有載入技能 | SQL | 回答 |
|---|---|---|---|
| 1 | 有 | 對 | ❌ 說成 8/16「沒有記錄」 |
| 2 | 有 | 對 | ✅ 正確 |
| 3 | 有 | 對 | ❌ 說成 8/15 |
| 4 | 有 | 對 | ✅ 正確 |

**SQL 每次都對，錯的是讀自己工具結果那一步。** 而且四次裡沒有一次提到那天產量只有
平常的四成——那正是技能裡「比率要帶母數」「小樣本不下結論」明文寫著的規則。

另一題（D3）跑兩次，一次載入技能、一次沒有——**同樣的問題、同樣的設定**。

三個層次都是機率性的，要分開看：

1. **會不會載入** —— 靠 description 的觸發語（可調，效果明顯）
2. **載入後照不照做** —— 靠正文寫得多具體（可調，但沒有保證）
3. **照做之後算不算對** —— **技能管不到**

> 對 skills 包的商業模式來說這很重要：**能賣的是第 1、2 層。** 第 3 層要靠交叉驗算、
> 關鍵數字附查詢、或保留人工複核——那是產品設計的事，不是技能內容的事。

### 範例查詢會被照抄，所以範例本身要是對的

原本 `data-analysis` 的範例 SQL 用了 `:target` 佔位符，而且回傳**所有產線**：

```sql
WHERE p.date = :target        -- 模型會把它填成今天
-- 而且回三列，模型要自己挑對的那一條 → 挑錯
```

改成把日期與產線都寫死、並且把母數一起撈出來之後，範例就不再是陷阱。

> **技能裡的程式碼範例不是說明，是模板。** 模型會逐字照抄，包括你以為它會替換掉的
> 部分。範例裡留佔位符，等於留一個它一定會填錯的洞。

---

## 9. ⚠️ 帶腳本的 skill 還不能用

有些現成的 skill 隨附腳本（`scripts/*.py`）。**agent 目前拿不到那些檔案**——skill 目錄
在工作區外面，而 `read` / `bash` 只看得到工作區。

設定頁會把這種 skill 標成「有隨附檔案」，不會假裝它完全可用。

要解決得先做一個決定，而且兩條路都有代價：

| 作法 | 代價 |
|---|---|
| `ExecutionWorld` 加唯讀的額外根目錄 | 動到安全性最核心的元件 |
| 載入時把資源複製進工作區 | agent 改得到它們，而且兩份會不同步 |

純指引的 skill（內建那六個、大部分的規範類 skill）完全不受影響。

### 工具集的落差已經補完

現成 skill 假設的 Claude Code 工具集**全部有對應**了：Glob→`list`、Grep→`grep`、
TodoWrite→`todo_write`、Task→`subagent`、WebFetch/WebSearch→`web_fetch`/`web_search`
（搜尋要 key，見 `web-design.md` §7）。剩下的差異是隔離強度，不是能不能跑。

---

## 10. 安裝

```sh
cd develop
.venv/bin/python -m harness_core.app.skills --state-dir state list
.venv/bin/python -m harness_core.app.skills --state-dir state install obra/superpowers brainstorming
.venv/bin/python -m harness_core.app.skills --state-dir state install anthropics/skills internal-comms
.venv/bin/python -m harness_core.app.skills --state-dir state remove brainstorming
```

技能不在倉庫的 `skills/` 底下時用 `--path`（倉庫根目錄用 `--path ''`）。

裝完到設定頁 → 技能 → 重新掃描。**它還是關著的**——打開永遠是一個明確的人類動作。

### 這個指令做的事

1. 抓分支的 tarball，**只解出指定的那一個資料夾**
2. 用**正式的載入器**驗證（不自己再寫一套：兩套的判斷遲早會分岔，
   然後「安裝說沒問題、設定頁說讀不進來」誰對誰錯沒人說得清）
3. 驗過了才 rename 進去。壞掉的話什麼都不會留下
4. 印出**你正在信任什麼**：授權檔有沒有、帶了幾個 agent 拿不到的檔案、正文多長

### ⚠️ 解壓縮是攻擊面

tar 可以夾帶 `../` 或絕對路徑，解壓縮時就寫到目錄外面去；symlink 可以指到
`/etc/passwd`。這裡解的是**網路上下載的東西**，所以每一個 member 都逐一檢查路徑，
而且 symlink 與其他非檔案項目一律不解。

> 裝技能跟 `pip install` 一樣是**信任決定**，只是後果不同：套件會執行程式碼，
> 技能會對你的模型下指令。

---

## 11. 還沒做的

- **帶腳本的 skill**（§9）
- **skill hub**：`install` 指令已經能從 GitHub 裝（§10）。hub 要多的是**目錄與信任**
  ——搜尋、版本、簽章、更新通知，不是傳輸
- **skill 自己宣告需要哪些工具**（`allowed-tools`）：欄位已經保留下來
- **scope 收窄**：一份報表 skill 沒有理由碰得到 `shell`。`restrict` 已經有了，
  差把宣告接上去
