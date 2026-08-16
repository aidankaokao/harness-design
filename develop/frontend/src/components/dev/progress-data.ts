/**
 * 開發進度的資料。
 *
 * ⚠️ **這份要跟 `docs/development-plan.md` §3 一起改。** 兩邊會不同步是已知的代價：
 * 換來的是進度頁可以用狀態標籤、分組、統計來呈現，而不是把一份 markdown 原樣倒出來
 * （那需要一個 markdown 剖析器，而這個專案的規矩是不為了一件小事多背一個依賴）。
 */

export type Status = "done" | "locked" | "todo";

export type Item = {
  name: string;
  status: Status;
  /** 一句話：做到什麼程度、或為什麼還沒做。 */
  note?: string;
  /** 住在哪個檔案。 */
  where?: string;
};

export type Phase = {
  id: string;
  title: string;
  caption: string;
  items: Item[];
};

export const PHASES: Phase[] = [
  {
    id: "v0",
    title: "v0 核心驗證",
    caption: "骨架跑得起來",
    items: [
      { name: "最小 Cordis（context / events / disposable）", status: "done", where: "core/" },
      { name: "十五個能力接縫", status: "done", where: "seams/" },
      { name: "Event-sourced session log + surface", status: "done", where: "core/session/" },
      { name: "turn / step 迴圈", status: "done", note: "已接 OpenAI 實跑" },
      {
        name: "本機 vLLM 驗證 tool calling",
        status: "todo",
        note: "接口與量尺都備好了，還沒跑",
      },
      { name: "網頁 UI", status: "done", where: "frontend/（glass-wave）" },
    ],
  },
  {
    id: "v1",
    title: "v1 可用產品",
    caption: "真的能交給人用",
    items: [
      { name: "工具集 read / write / edit / list / bash / grep / todo", status: "done" },
      { name: "權限政策（ask / allow / read-only）", status: "done", where: "plugins/permission.py" },
      { name: "憑證防護兩層（環境過濾 + 值遮蔽）", status: "done" },
      { name: "持久化（SQLite + 匯出 + 遷移）", status: "done", where: "seams/persistence/" },
      { name: "LLM 路由介面註冊 + 憑證保管", status: "done", where: "seams/settings/ secrets/" },
      { name: "對話自動命名", status: "done", where: "plugins/auto_title.py" },
      {
        name: "結構化資料來源（六種）",
        status: "done",
        note: "SQLite／PostgreSQL＋Timescale／MySQL／SQL Server／InfluxDB／MongoDB",
        where: "seams/datasource/",
      },
      { name: "排程 + 無人值守 turn", status: "done", where: "seams/scheduler/ plugins/unattended.py" },
      { name: "通知（寫檔收件匣）", status: "done", note: "SMTP 擱置——沒有 server" },
      { name: "技能（SKILL.md，預設全關）", status: "done", note: "六個內建 + 從 GitHub 一鍵安裝" },
      { name: "脈絡壓縮", status: "done", where: "seams/compaction/" },
      { name: "工具結果修剪（turn 中間）", status: "done", where: "plugins/tool_result_pruning.py" },
      { name: "子 agent（行程內、單輪）", status: "done", where: "seams/subagent/" },
      { name: "AGENTS.md 載入", status: "done", note: "使用者自己建檔，harness 不會自動產生" },
      { name: "抓網頁（含 SSRF 檢查）", status: "done", where: "seams/web/" },
      {
        name: "網路搜尋",
        status: "locked",
        note: "刻意鎖住：本地／內網優先。要 web_search=True 才掛",
      },
      {
        name: "重跑評測：--repeat 統計、--live 真跑、--rubric 評審",
        status: "done",
        where: "eval/",
      },
      {
        name: "沙箱 Level 1（macOS seatbelt / Linux bwrap）",
        status: "done",
        note: "不用裝 Docker。只有工作區可寫、預設斷網、憑證位置讀不到",
        where: "seams/sandbox/",
      },
      { name: "設定分層（profile / patch）", status: "todo", note: "compose.py 演化成 loader" },
    ],
  },
  {
    id: "ux",
    title: "介面體驗",
    caption: "讓人一打開就知道下一步",
    items: [
      {
        name: "助手（提醒／它正在做什麼／說明）",
        status: "done",
        note: "純函數，一個模型都沒用到——固定的答案不該交給機率模型",
        where: "lib/assistant.ts",
      },
      {
        name: "助手接自由問答（用你已配好的路由）",
        status: "done",
        note: "說明裡有答案就不問模型；沒有工具、不進 session log",
        where: "plugins/assistant.py",
      },
      { name: "內建小模型", status: "locked", note: "刻意不做：31 MB → 300 MB~1 GB，而且最不擅長照文件回答步驟" },
    ],
  },
  {
    id: "v1.5",
    title: "v1.5 桌面",
    caption: "包成一個能雙擊打開的東西",
    items: [
      {
        name: "Tauri v2 外殼（動態埠、起後端、開視窗）",
        status: "done",
        note: "殼被 SIGKILL 後端也會跟著死——實測驗過",
        where: "desktop/",
      },
      { name: "後端自己出前端（`/` 給 dist）", status: "done", where: "app/api.py" },
      {
        name: "PyInstaller sidecar（單一執行檔，含技能與前端）",
        status: "done",
        note: "26 MB，完全不靠 venv",
        where: "desktop/backend.spec",
      },
      {
        name: "macOS 打包（.app / .dmg）",
        status: "done",
        note: "31 MB，實測 open 起得來、殼被 SIGKILL 後端也會收掉",
      },
      { name: "簽章與公證", status: "todo", note: "沒有的話別人下載打不開" },
      { name: "Windows / Linux 版", status: "todo", note: "在各自平台上做、各自平台上測" },
      { name: "自動更新", status: "todo" },
    ],
  },
  {
    id: "next",
    title: "下一步",
    caption: "照這個順序",
    items: [
      { name: "持久 shell（terminal）", status: "todo", note: "現在每次 bash 都是新行程" },
      { name: "附件（PDF / 圖片）", status: "todo" },
      { name: "容器沙箱（Level 2）", status: "todo", note: "跑完全不信任的第三方 pack" },
    ],
  },
];

/** 已知的量測數字。**這裡只放真的量過的東西**，不放感覺。 */
export const FACTS: { label: string; value: string; note?: string }[] = [
  { label: "後端測試", value: "713" },
  { label: "前端測試", value: "39", note: "摺疊 + 助手邏輯，不裝框架" },
  { label: "能力接縫", value: "16" },
  { label: "內建技能", value: "6", note: "預設全部關閉" },
  {
    label: "同一題答對率",
    value: "0/5",
    note: "gpt-4o-mini 作答、gpt-4o 對人寫的判準評分。路徑五次全一樣，算術五次全錯",
  },
];
