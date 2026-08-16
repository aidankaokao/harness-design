# 定時分析報告：第一個真實垂直場景

> **場景**：每天早上八點，agent 自己去查昨天的生產資料，寫一份分析報告，寄給主管。
> 沒有人打開瀏覽器，沒有人按核可。

這是第一個「不是 coding agent」的場景。挑它是因為它一次逼出四件事的最小版本，而且
**它本身就是可以拿去簡報的成果**——不是為了架構好看才做的中間層。

實作順序與現況見 §7。

---

## 1. 它打破了什麼

目前所有 turn 都由使用者發起。排程是**系統發起**的，這打破兩個一直成立的假設：

**① 沒有人可以按核可。** `ask` 模式在早上八點等於整輪卡死到你上班。

解法**不是**退回 `allow`（那等於沒有防護），而是**預先授權**：job 宣告這條排程允許
哪些工具，其餘一律拒絕，而且 scope 收窄到只看得到那些工具。

> 授權的**來源**變了（不是當場問人，是事前寫在 job 裡），但「守衛只能拒絕」那條
> 沒有變。不變式 #4 在無人值守下同樣成立。

**② 產出沒有地方去。** 沒有人在看畫面，所以 `ctx.notify` 不是附加功能，它是無人
值守 turn 的**輸出裝置**。

```
scheduler  →  turn  →  （報告檔案）  →  notify
```

---

## 2. 為什麼是三個接縫，不是四個

`product-architecture.md` §3 列了四個（`scheduler` / `datasource` / `artifact` /
`notify`）。這一版**只做三個**，`ctx.artifact` 先不做。

理由：markdown 與 CSV 用現有的 `ctx.fs` 就寫得出來，agent 已經有 `write` 工具。
`ctx.artifact` 真正要解決的是**二進位、模板驅動**的產出（Excel 有公式與格式、PDF 有
版面），那時候它才有一個 `ctx.fs` 給不了的介面。

> 「先具體做完一個垂直場景，再從裡面把插件機制抽出來。不要憑空設計插件系統。」
> 這條同樣適用於接縫本身。**現在就開 `ctx.artifact`，等於憑空猜它的介面長怎樣。**

---

## 3. 三個接縫的形狀

形態怎麼選（沿用既有規則）：「用哪一個」是**部署**決定 → 單一實作；是**使用者的
業務決定**而且要並存 → 註冊表。

### `ctx.notify` — 註冊表

一家公司會同時有「寄給主管的 email」「丟進產線群組的 Teams」「異常才發的 LINE」。
這是業務決定，而且並存 → 註冊表。

```
Definition   NotifyChannel.send(Notification) -> None
             Notification(subject, body, attachments)
Provider     FileOutbox（寫進 state/outbox/，開發與測試用）
             SmtpMailer（真的寄）
Consumer     notify 工具（**預設不進全域工具集**，見下）
```

### ⚠️ notify 不是一般工具

**工具只要在手邊模型就會用。** 實測時它為了回報一個自己搞出來的路徑錯誤，主動發了
兩封通知——本機收件匣無害，接上真的 SMTP 就是自作主張的信寄出去了。

所以 `notify` **不在全域工具集裡**。要拿到它有兩條路：

1. 排程 job 在 `allow` 裡寫了 `notify` → 預先授權政策把它註冊進**那個 agent 自己的
   scope**（`plugins/unattended.py`）
2. 部署層明確打開 `AppConfig.notify_tool` → 互動對話也能用

> 這跟預先授權是同一條線：**無人值守的 turn 需要輸出裝置，互動的 turn 有使用者。**
> 使用者要寄信，自己按送出就好。

⚠️ **SMTP 密碼走 `ctx.secrets`**，跟 LLM 憑證同一條路：設定裡只存 `CredentialRef`
（`env` 或 `vault`），值每次要用才解析。不另開一套。

### `ctx.datasource` — 註冊表

「查哪個資料庫」是業務決定（產線 MES、品質系統、ERP 同時存在，工具要指定查哪一個）
→ 註冊表。

```
Definition   DataSource.query(sql, limit) -> Rows
             DataSource.describe() -> 表與欄位
Provider     SqliteSource（**唯讀**）
Consumer     data_query / data_describe 工具
```

工具名帶 `data_` 前綴，不叫 `query` / `describe`：這兩個字太通用，之後任何一個 pack
想註冊自己的查詢工具都會撞名。

⚠️ **唯讀不是靠提示詞，是靠連線。** SQLite 用 `file:...?mode=ro` 開，寫入在驅動層
就失敗。「請不要 DROP TABLE」寫在 prompt 裡不是防護。

⚠️ **資料庫不放在 workspace 裡。** 放進去 agent 就能用 `read` 把整個檔案讀走，
`datasource` 這一層受控查詢就白做了。放 `develop/data/`，跟 `state/` 一樣在
workspace 外面。

### `ctx.scheduler` — 單一

一個部署一個排程器 → 單一實作。

```
Definition   Scheduler.register(Job) -> Disposer
             Scheduler.set_runner(fn) -> Disposer
             Scheduler.trigger(id) -> JobRun      ← 現在就跑一次
             Job(id, prompt, allow, every_seconds|at, route, notify_on_error)
Provider     IntervalScheduler（行程內 asyncio）
Consumer     plugins/unattended.py（怎麼跑）、app/jobs.py（CLI）
```

**排程器只管時間，不管怎麼跑。** 「建 agent、餵 prompt、收尾」是政策，透過
`set_runner` 注入——跟 `AgentRegistry.set_factory` 同一個手法。這樣之後換成 cron 或
Celery，`unattended.py` 一行都不用改。

`trigger()` 不是測試用的方便函式：排程最糟的失敗模式是「設好了，然後每天安靜地什麼
都沒發生」，而那件事要等到隔天早上才發現。**先 run 一次確認，再交給 serve。**

**這一版沒有工具。** agent 不能自己排程——「agent 可以安排自己未來執行」是一個大得多
的授權問題，不該搭在第一個場景上一起做。

---

## 4. 無人值守的 turn 怎麼授權

job 宣告白名單：

`<state-dir>/jobs.json`：

```json
{
  "id": "daily-report",
  "at": "08:00",
  "allow": ["data_describe", "data_query", "write", "notify"],
  "prompt": "查昨天的生產資料，寫一份分析報告寄給主管",
  "notify_on_error": "outbox"
}
```

⚠️ **不認得的欄位大聲失敗**：`allow` 打成 `allowed` 這種錯，靜默忽略的結果是一個什麼
工具都不能用的 job，而它看起來完全正常。

**兩層，方向相反：**

1. **收窄 scope** —— `ctx.tools.restrict` 只留白名單裡的。名單外的工具在這個 agent
   眼裡**不存在**（連 schema 都看不到），所以它不會去試
2. **預先授權** —— `tools/pre-execute` 對名單內的回 `Allow`，名單外的回 `Deny`

第 2 層在第 1 層之後看起來多餘。**它不是多餘的**：restrict 是「看得見什麼」，
pre-execute 是「准不准做」。哪天有人加了一個從別的路徑註冊工具的插件，第 1 層就漏了。
兩層都在，漏一層還有一層。

而且**守衛照跑**——`read-only` 模式在無人值守下一樣擋得住寫入。預先授權只能跳過
「問人」這一步，不能翻掉任何一道拒絕。

### ⚠️ 這個 listener 一定要 `prepend=True`

**這是實作時才發現的，而且它的失敗症狀最難查。**

權限政策收到要核可的工具時會直接回 `Ask` 而**不呼叫 `next_()`**（不變式 #3：不呼叫
就是刻意短路）。所以排在它後面註冊的 listener 根本不會被執行到——預先授權完全失效，
排程會停在一個沒有人會回答的核可上。

而症狀是**卡住**，不是報錯。凌晨的排程卡住跟排程沒跑，在早上看起來一模一樣。

---

## 5. 測試資料

`develop/data/production.db`（不進版控，用腳本生成）：

```sql
production_log(date, line, product, output_qty, defect_qty, downtime_min)
```

一個月的假資料，其中埋幾個異常（某條線某天不良率暴增、某天停機特別久），這樣報告
才有東西可寫，也才看得出模型有沒有抓到重點。

> 這批資料同時是**重跑的題目**：跑一次存成 log，之後換模型重跑同一批輸入比對
> （`rerun-design.md`）。第一個場景與量尺是配套的。

---

## 6. ⚠️ 這個場景會踩到的三件事

**① 排程器與 turn 的生命週期。** job 觸發時要建一個 agent、跑完、拆掉。拆不乾淨就是
每天多一個活的 agent 掛在記憶體裡。用既有的 `ctx.agents.dispose()`，不要自己管。

**② 失敗要通知，不能只寫 log。** 無人值守的 turn 失敗時沒有人會看到——這是它跟互動
turn 最大的差別。**失敗本身就要走 `notify`**，否則「報告沒寄來」跟「今天沒異常」在
收件匣裡長得一模一樣。

**③ 時間要能注入。** 「昨天」是什麼，決定於現在幾點。寫死 `datetime.now()` 的話
測試只能等到明天才驗得了。時間從外面傳進來。

---

## 7. 實作順序

每一步都要能單獨看到效益：

| # | 做什麼 | 做完可以看到 | 狀態 |
|---|---|---|---|
| 1 | `ctx.notify` + FileOutbox + `notify` 工具 | 叫 agent「寄封信給我」，outbox 出現檔案 | ✅ |
| 2 | `ctx.datasource` + SqliteSource + 測試資料 | 問「上週不良率多少」，它自己查 | ✅ |
| 3 | `plugins/unattended.py` + `ctx.scheduler` | 不用人也會跑 | ✅ |
| 4 | SmtpMailer | 信真的寄到信箱 | ⬜ |
| 5 | 從這四步反推 skills 包機制 | —— | ⬜ |

第 4 步排在最後不是因為它難，是因為**前三步不需要它就能驗完**。SMTP 一插進來，每次
測試都要有網路、有帳號、有一個真的收件匣。


---

## 8. 實跑之後的三個觀察

**① 模型會猜表名。** 第一次跑真實模型時，它跳過 `data_describe` 直接 `SELECT * FROM
data`，撞到「no such table」才回頭去查結構。工具描述裡寫了「查詢之前先看這個」也沒用。

這**不是** bug——它一輪就自己修正了，而 `data_describe` 存在的意義就是給它一條修正的
路。但它說明一件事：**提示詞是建議，不是保證**。真的要保證，得讓那件事在介面上做不到
（例如查詢前強制先呼叫 describe），而那個成本目前不值得。

**② 「今天幾號」要主動餵。** 模型不知道今天是哪一天。互動使用時那個資訊是使用者順口
帶進來的（「昨天的資料」＋人類知道今天），無人值守沒有人可以順口。所以 job 的 prompt
前面會補一句「現在是 YYYY-MM-DD HH:MM，這是一次排程執行」。

**③ 報告的品質取決於資料裡有沒有東西可寫。** 示範資料**故意埋了異常**（L3 連續三天
不良率跳三倍、L1 某天停機 310 分鐘），模型兩個都抓到了。如果資料是乾淨的，「一切正常」
這種報告誰寫都對，看不出模型行不行。

> 這也是評測資料集的通則：**沒有訊號的題目測不出能力。**
