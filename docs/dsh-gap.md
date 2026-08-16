# 跟 dsh 的差距：誠實盤點

**問題**：dsh 的功能都改寫成 Python 了嗎？
**答案**：**沒有，而且差很遠。** 骨架與十六個接縫有了，dsh 有大約五十個套件群組。

但「差很遠」不等於「落後」——**目標從來不是 1:1 移植**。dsh 是通用 coding agent，
我們要做的是領域 agent 開發板（`product-architecture.md` §1）。下面把差距分成四類，
第四類是**刻意不做**的。

---

## 1. ✅ 有了

| dsh 套件 | 我們 |
|---|---|
| `core/*`（agent-loop、scope、session、system-prompt、tools） | `core/` |
| `llm`、`llm-*` | `seams/llm/`（openai-compat + replay） |
| `fs/fs-local`、`tool-fs`、**`tool-fs-search`** | `seams/fs/`（含 `grep`） |
| `shell/bash-local`、`tool-bash`、`shell-env` | `seams/shell/` |
| `interaction/user-approval` | `seams/approval/`（cli + web） |
| `session-persistence-sqlite`、`session-log-export` | `seams/persistence/` |
| `session-title-llm` | `plugins/auto_title.py` |
| `settings`、`credentials` | `seams/settings/`、`seams/secrets/` |
| `workspace` | `seams/world.py` |
| `preset/persona` | `plugins/persona.py` |
| `schedule` | `seams/scheduler/` |
| `skill`、`tool-skill`、`skill-filesystem` | `seams/skill/` + `app/skills.py`（安裝） |
| `context/time-context` | `plugins/time_context.py` |
| **`context/agent-instructions`** | `plugins/project_instructions.py`（AGENTS.md） |
| **`web`、`tool-web`** | `seams/web/`（抓取 + 搜尋，含 SSRF 檢查） |
| **`tool-todo`** | `plugins/todo.py` |
| **`compaction/*`** | `seams/compaction/` + `plugins/compaction.py` |
| **`compaction-tool-result-pruner`** | `plugins/tool_result_pruning.py` |
| **`sandbox`**（landlock / seatbelt） | `seams/sandbox/`（Level 1；容器版還沒做） |
| **`subagent/*`**（in-process 那支） | `seams/subagent/` |
| `web`（前端 UI） | `frontend/` |

**dsh 沒有、我們自己長出來的**：`seams/datasource/`（唯讀結構化查詢）、`seams/notify/`
（無人值守的輸出裝置）、`plugins/unattended.py`（預先授權）、`eval/`（重跑評測）。
這四個都來自領域場景，不是 coding agent 會需要的東西。

---

## 2. 🔨 該補，而且缺很有感

排序就是建議的優先序。

| 缺的 | dsh 對應 | 為什麼有感 |
|---|---|---|
| **持久 shell** | `terminal` | 每次 `bash` 都是新行程，`cd` 與環境變數不留 |
| **附件** | `attachment` | PDF 與圖片現在是明確拒絕（見 `web-design.md` §5） |
| **子 agent 多輪／外部** | `subagent-acp` 等 | 現在只有行程內、單輪 |
| **容器沙箱**（Level 2） | `sandbox` 的另一半 | Level 1 擋得住誤用；要跑完全不信任的 pack 還是需要容器 |

已經做完移到 §1 的：AGENTS.md、網頁擷取、工具結果修剪、**沙箱 Level 1**。

---

## 3. ⬜ 之後再說

`spill`（大輸出外溢）、`mcp-client`、`plan-mode`、`goal`、`session-query`（agent 查
自己的歷史）、`guard`（重複呼叫提醒、逾時政策）、`storage`（我們直接用 SQLAlchemy）、
`e2b`（遠端沙箱）。


---

## 4. ✋ 刻意不做

不是還沒做，是**產品方向不同**：

- `acp`、`sdk`、`api/gateway` —— 對接其他 agent 協定。我們是終端產品不是中介層
- `hooks-claude-code`、`hooks-codex` —— 相容別家 agent 的 hook 格式
- `lsp`、`code-runtime`、`workflow`、`typert` —— coding agent 的東西
- `identity`、`feedback`、`runtime-diagnostics` —— dsh 產品營運需要，我們規模還用不上

---

## 5. 那為什麼可以先做 skill？

因為 skill **不依賴上面任何一項缺的東西**。它需要的是 prompt section、工具註冊、
設定持久化——三個都有。

而且它在我們自己的計畫裡本來就排在這裡：「**從這個場景反推 skills 包機制**」
（`product-architecture.md` §8 第 4 步）。

現成的 skill 多半假設 Claude Code 的工具集
（Read/Write/Edit/Bash/Glob/Grep/**Task**/**WebFetch**/TodoWrite）。

| 它們假設的 | 我們的 | |
|---|---|---|
| Read / Write / Edit / Bash | `read` / `write` / `edit` / `bash` | ✅ |
| Glob | `list`（本來就吃 glob 樣式） | ✅ |
| Grep | `grep` | ✅ |
| TodoWrite | `todo_write` | ✅ |
| Task（子 agent） | `subagent` | ✅ |
| WebFetch / WebSearch | `web_fetch` / `web_search` | ✅（搜尋要 key） |

**工具集已經對齊。** 剩下的差異是隔離強度（沙箱），不是能不能跑。
