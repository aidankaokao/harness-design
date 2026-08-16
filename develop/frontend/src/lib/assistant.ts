/**
 * 助手的腦：**全部是純函數，一個模型都沒有。**
 *
 * ## 為什麼不用模型（`product-architecture.md` §9）
 *
 * 助手要回答的問題大半是**狀態**與**固定答案**：「還沒設定 LLM」是一個判斷、「怎麼刪
 * 對話」的步驟是寫死的。把固定的答案交給機率模型，是拿確定性換風險——而且風險發生在
 * 使用者第一次用這個產品的時候。
 *
 * 之後真的要接自由問答，就在 UI 那一層多一個 provider（用使用者已經配好的路由）。
 * **這個檔案不會因此改變**：確定性的部分永遠優先，模型只補它答不了的那些。
 *
 * ## 三件事
 *
 * 1. `hints()` —— 現在有什麼**該處理的狀況**（沒路由、沒技能、壓縮不會動…），每一條都
 *    附「按了就到得了」的去處。
 * 2. `activity()` —— 跑起來的時候**它正在做什麼**。這比「請稍候」有用得多，而且是真的。
 * 3. `search()` —— 一份可搜尋的說明。
 */
import type { Conversation } from "./conversation";
import type { AppInfo, DataSourceInfo, SkillInfo } from "@/types/wire";

/** 助手要帶使用者去哪裡。UI 收到之後自己決定怎麼開。 */
export type Destination =
  | { kind: "settings"; tab: "general" | "llm" | "skills" | "data" | "workspace" }
  | { kind: "none" };

export type Level = "blocked" | "warning" | "info";

export type Hint = {
  id: string;
  level: Level;
  title: string;
  detail: string;
  /** 按鈕文字；沒有 `action` 就不畫按鈕。 */
  action?: string;
  to?: Destination;
};

/**
 * 現在有什麼該處理的狀況。
 *
 * **排序是「擋住你的」在前、「可以更好的」在後**——一次列十件事等於沒有重點，而使用者
 * 真正需要先看到的永遠是那個讓他動不了的。
 *
 * :param info: `/api/info`；`null` 表示還沒拿到。
 * :param skills: 技能清單（拿不到就傳空陣列）。
 * :param datasources: 資料來源清單。
 * :param devPassword: 開發者模式的密碼還是預設值嗎。
 * :returns: 要顯示的提醒，已排序。
 */
export function hints(
  info: AppInfo | null,
  skills: SkillInfo[] = [],
  datasources: DataSourceInfo[] = [],
  devPassword = false,
): Hint[] {
  const out: Hint[] = [];
  if (info === null) {
    return [
      {
        id: "offline",
        level: "blocked",
        title: "還沒連上後端",
        detail: "後端沒起來的話，這個視窗什麼都做不了。",
      },
    ];
  }

  const active = info.routes.find((route) => route.active);
  if (active === undefined) {
    out.push({
      id: "no-route",
      level: "blocked",
      title: "還沒設定 LLM，所以還不能對話",
      detail: "註冊一條路由（雲端 API 或本機的 vLLM / Ollama 都可以），測試連線通過就能開始。",
      action: "去設定 LLM",
      to: { kind: "settings", tab: "llm" },
    });
  } else if (!active.context_window) {
    // 壓縮靠這個數字決定門檻。沒填的話它會在 log 裡喊一次然後閉嘴——**安靜地不作用
    // 是最糟的失敗模式**，所以在這裡講出來。
    out.push({
      id: "no-context-window",
      level: "warning",
      title: `路由 ${active.name} 沒有填脈絡長度`,
      detail: "沒有它，長對話不會自動壓縮——會一路變慢，然後某一次請求突然被拒絕。",
      action: "去填",
      to: { kind: "settings", tab: "llm" },
    });
  }

  const broken = datasources.filter((one) => !one.mounted);
  if (broken.length > 0) {
    out.push({
      id: "datasource-broken",
      level: "warning",
      title: `有 ${broken.length} 個資料來源掛不上`,
      detail: broken.map((one) => `${one.name}：${one.problem}`).join("；"),
      action: "去看看",
      to: { kind: "settings", tab: "data" },
    });
  }

  if (info.sandbox === "") {
    out.push({
      id: "no-sandbox",
      level: "warning",
      title: "沙箱沒有啟用",
      detail: "`bash` 現在只有工作區邊界與憑證過濾這兩層防護，指令跑得到家目錄。",
    });
  }

  if (skills.length > 0 && skills.every((skill) => !skill.enabled)) {
    out.push({
      id: "no-skill",
      level: "info",
      title: "技能全部關著",
      detail: `裝了 ${skills.length} 個但一個都沒開。技能是給模型的作法指引，開了才會影響它怎麼做事。`,
      action: "去看技能",
      to: { kind: "settings", tab: "skills" },
    });
  }

  if (datasources.length === 0) {
    out.push({
      id: "no-data",
      level: "info",
      title: "還沒有資料來源",
      detail: "接上資料庫之後，模型才會有 `data_query`，才問得了「上個月的不良率」這種問題。",
      action: "去加一個",
      to: { kind: "settings", tab: "data" },
    });
  }

  if (devPassword) {
    out.push({
      id: "dev-password",
      level: "info",
      title: "開發者模式還是預設密碼",
      detail: "它擋的是誤觸，不是未授權存取——但預設密碼連誤觸都擋不住。",
    });
  }

  const order: Record<Level, number> = { blocked: 0, warning: 1, info: 2 };
  return out.sort((a, b) => order[a.level] - order[b.level]);
}

/** 助手現在該說什麼（跑起來的時候）。 */
export type Activity = { running: boolean; text: string };

const TOOL_WORDS: Record<string, string> = {
  read: "正在讀檔案",
  write: "正在寫檔案",
  edit: "正在改檔案",
  list: "正在看有哪些檔案",
  grep: "正在搜尋內容",
  bash: "正在跑指令",
  data_describe: "正在看資料表的結構",
  data_query: "正在查資料庫",
  web_fetch: "正在抓網頁",
  web_search: "正在搜尋網路",
  skill: "正在載入技能",
  subagent: "正在派一個子 agent 去查",
  todo_write: "正在整理待辦",
  notify: "正在送出通知",
};

/**
 * 它現在在做什麼。
 *
 * **比「請稍候」有用得多，而且是真的。** 等待時最難受的不是久，是不知道還要多久、
 * 也不知道它是不是卡住了——講出當下那一步，兩個問題同時解掉一半。
 *
 * :param conversation: 目前的對話狀態。
 * :returns: 要顯示的一句話；沒在跑的時候 `running` 是 `false`。
 */
export function activity(conversation: Conversation): Activity {
  if (!conversation.running) return { running: false, text: "" };

  // 從後面找**還沒做完**的工具。做完的那些已經在畫面上了，助手要講的是「現在」。
  for (let index = conversation.nodes.length - 1; index >= 0; index--) {
    const node = conversation.nodes[index];
    if (node.kind === "tool" && !node.done) {
      const what = TOOL_WORDS[node.name] ?? `正在用 ${node.name}`;
      const detail = node.callView?.title ?? "";
      return { running: true, text: detail ? `${what}：${detail}` : what };
    }
  }
  const last = conversation.nodes[conversation.nodes.length - 1];
  if (last?.kind === "assistant" && last.streaming) {
    return { running: true, text: "正在回答…" };
  }
  return { running: true, text: "正在想…" };
}

export type HelpEntry = {
  question: string;
  answer: string;
  /** 搜尋時額外比對的字，讓使用者用自己的講法也找得到。 */
  keywords: string[];
  to?: Destination;
};

/**
 * 說明條目。
 *
 * ⚠️ **每一條的答案都是寫死的**，因為它們的答案本來就是固定的。這裡出錯的代價是「教錯
 * 步驟」，而那正是機率模型最不該碰的地方。
 */
export const HELP: HelpEntry[] = [
  {
    question: "介面風格在哪裡調？",
    answer: "設定 → 一般，可以切淺色／深色／跟隨系統，還有六個色盤。這些只存在這台機器的瀏覽器裡。",
    keywords: ["主題", "顏色", "深色", "暗色", "外觀", "色盤", "theme", "dark"],
    to: { kind: "settings", tab: "general" },
  },
  {
    question: "怎麼刪除對話？",
    answer: "把滑鼠移到左邊那條對話上，右邊會出現垃圾桶圖示，點它。會再問一次才真的刪掉。",
    keywords: ["刪除", "刪掉", "移除", "對話", "session"],
  },
  {
    question: "怎麼開始一個新對話？",
    answer: "側邊欄最上面的「新對話」。編號會自動找第一個沒被用過的。",
    keywords: ["新對話", "新增", "開新的"],
  },
  {
    question: "怎麼設定 LLM？",
    answer:
      "設定 → LLM → 新增路由：填端點（雲端 API 或本機 vLLM / Ollama）、模型名稱、金鑰。" +
      "按「測試連線」通過再存。金鑰只會往伺服器送，不會再回到畫面上。",
    keywords: ["llm", "模型", "路由", "api", "金鑰", "key", "openai", "ollama", "vllm"],
    to: { kind: "settings", tab: "llm" },
  },
  {
    question: "怎麼接自己的資料庫？",
    answer:
      "設定 → 資料 → 加一個資料來源：填絕對路徑，按「測試連線」會列出裡面有哪些表。" +
      "⚠️ 資料庫不能放在工作區裡面——放進去 agent 就能用 `read` 整個讀走。",
    keywords: ["資料庫", "資料來源", "sqlite", "data", "查詢", "sql"],
    to: { kind: "settings", tab: "data" },
  },
  {
    question: "技能是什麼？為什麼預設全部關著？",
    answer:
      "技能是給模型的作法指引（SKILL.md）。正文會進 system prompt，等於「誰能寫技能誰就能對模型下指令」" +
      "——所以打開是一個明確的決定，不是預設值。設定 → 技能。",
    keywords: ["技能", "skill", "指引", "為什麼關著"],
    to: { kind: "settings", tab: "skills" },
  },
  {
    question: "為什麼它要問我可不可以執行？",
    answer:
      "會改變東西的工具（write / edit / bash）與會送出去的工具（web_fetch）預設要先問。" +
      "可以選「這次」「本對話都放行」或拒絕。權限模式由後端啟動時決定（ask / allow / read-only）。",
    keywords: ["核可", "權限", "問我", "允許", "approval", "ask"],
  },
  {
    question: "它能碰我電腦上的哪些東西？",
    answer:
      "只有工作區那一個資料夾。`bash` 另外關在沙箱裡：只有工作區可寫、預設不能連網、" +
      "`~/.ssh` 那類憑證位置讀不到。設定 → 工作區可以看到實際路徑。",
    keywords: ["安全", "沙箱", "檔案", "權限", "工作區", "隱私"],
    to: { kind: "settings", tab: "workspace" },
  },
  {
    question: "對話會存在哪裡？",
    answer:
      "存在本機的 SQLite（state/sessions.db），不會上傳到任何地方。" +
      "只有你送出的訊息與模型的回覆會經過你設定的那條 LLM 路由。",
    keywords: ["儲存", "存在哪", "隱私", "上傳", "資料庫", "紀錄"],
  },
  {
    question: "回答很久，它是不是卡住了？",
    answer:
      "看助手這一行——它會說現在在做什麼（正在查資料庫、正在讀檔案…）。" +
      "真的要停就按輸入框旁邊的停止鈕，已經做完的部分會留著。",
    keywords: ["很久", "卡住", "停止", "取消", "慢"],
  },
  {
    question: "開發者模式是什麼？怎麼開？",
    answer:
      "雙擊側邊欄最上面的「harness」，輸入密碼（預設 admin）。裡面有開發進度與執行期資訊。" +
      "⚠️ 它是一道門不是一道牆——密碼存在瀏覽器裡，擋的是誤觸。",
    keywords: ["開發者", "隱藏", "進度", "dev"],
  },
];

/**
 * 搜尋說明。
 *
 * 比對問題、答案與關鍵字；**空字串回全部**（那是「打開來看看有什麼」的情況，回空的
 * 清單只會讓人以為壞了）。
 *
 * :param query: 使用者打的字。
 * :returns: 命中的條目，依相關性（標題命中的排前面）。
 */
export function search(query: string): HelpEntry[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return HELP;
  const scored = HELP.map((entry) => {
    const inQuestion = entry.question.toLowerCase().includes(needle);
    const inKeyword = entry.keywords.some((word) => word.toLowerCase().includes(needle));
    const inAnswer = entry.answer.toLowerCase().includes(needle);
    return { entry, score: (inQuestion ? 4 : 0) + (inKeyword ? 2 : 0) + (inAnswer ? 1 : 0) };
  }).filter((one) => one.score > 0);
  scored.sort((a, b) => b.score - a.score);
  return scored.map((one) => one.entry);
}
