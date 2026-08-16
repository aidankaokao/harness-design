/**
 * 助手的腦（`lib/assistant.ts`）。
 *
 * **這批測試就是「不用模型」這個決定的證據**：助手該說什麼是可以斷言的，而斷言得了的
 * 東西不該交給機率模型。
 */
import { hints, activity, search, HELP } from "./.build/assistant.mjs";

let pass = 0,
  fail = 0;
const ok = (name, cond) => {
  cond ? pass++ : (fail++, console.log("  ✗", name));
};

const route = (extra = {}) => ({
  name: "openai",
  base_url: "https://api.openai.com/v1",
  model: "gpt-4o",
  active: true,
  credential: { kind: "vault", name: "route:openai", resolved: true },
  context_window: 128000,
  ...extra,
});
const info = (extra = {}) => ({
  workspace: "/ws",
  provider: "openai",
  model: "gpt-4o",
  permission_mode: "ask",
  tools: ["read"],
  routes: [route()],
  sandbox: "macOS seatbelt（sandbox-exec）",
  ...extra,
});

// ── 提醒 ────────────────────────────────────────────────────────────────

// 1. 沒連上後端時只講那一件事——連不上就別談路由設不設定
{
  const list = hints(null);
  ok("沒後端只回一條", list.length === 1 && list[0].id === "offline");
}

// 2. 沒有路由 = 擋住你的，而且要有去得了的地方
{
  const list = hints(info({ routes: [] }));
  const first = list[0];
  ok("沒路由排第一", first.id === "no-route" && first.level === "blocked");
  ok("沒路由帶得走", first.to?.kind === "settings" && first.to.tab === "llm");
}

// 3. blocked 一定排在 warning、info 前面——一次列十件事等於沒有重點
{
  const list = hints(info({ routes: [], sandbox: "" }), [], [], true);
  const levels = list.map((one) => one.level);
  ok("依嚴重度排序", levels.indexOf("blocked") < levels.indexOf("warning"));
  ok("info 在最後", levels[levels.length - 1] === "info");
}

// 4. 路由沒填脈絡長度 → 壓縮不會動，而那是「安靜地不作用」
{
  const list = hints(info({ routes: [route({ context_window: null })] }));
  ok("提醒填脈絡長度", list.some((one) => one.id === "no-context-window"));
}

// 5. 一切正常時不要沒事找話講（只剩「還沒接資料庫」這種提議）
{
  const list = hints(info(), [{ name: "a", enabled: true }], [{ name: "db", mounted: true }]);
  ok("正常時沒有 blocked/warning", list.every((one) => one.level === "info"));
}

// 6. 資料來源掛不上要講是哪一個、為什麼
{
  const list = hints(info(), [], [{ name: "prod", mounted: false, problem: "檔案不存在" }]);
  const hint = list.find((one) => one.id === "datasource-broken");
  ok("講得出壞在哪", hint?.detail.includes("prod") && hint.detail.includes("檔案不存在"));
}

// 7. 技能全關要提，但只是 info——那是預設值，不是故障
{
  const list = hints(info(), [{ name: "a", enabled: false }]);
  ok("技能全關是 info", list.find((one) => one.id === "no-skill")?.level === "info");
}

// ── 現在在做什麼 ────────────────────────────────────────────────────────

const conv = (nodes, running) => ({ nodes, running, lastSeq: 0, turn: 1 });
const tool = (name, done, title = null) => ({
  kind: "tool",
  name,
  done,
  callView: title ? { title } : null,
});

// 8. 沒在跑就不要說話
ok("閒著時不出聲", activity(conv([], false)).running === false);

// 9. 講的是**還沒做完**的那一個工具——做完的已經在畫面上了
{
  const now = activity(conv([tool("read", true), tool("data_query", false)], true));
  ok("講當下那一步", now.text.includes("正在查資料庫"));
}

// 10. 有標題就一起講（「正在查資料庫：production」比「正在查資料庫」有用）
{
  const now = activity(conv([tool("data_query", false, "production")], true));
  ok("帶上細節", now.text.includes("production"));
}

// 11. 不認識的工具也要講得出話，不能空白
{
  const now = activity(conv([tool("某個新工具", false)], true));
  ok("未知工具有退路", now.text.includes("某個新工具"));
}

// 12. 在串流回答時講「正在回答」，不是「正在想」
{
  const now = activity(conv([{ kind: "assistant", streaming: true }], true));
  ok("串流中說正在回答", now.text === "正在回答…");
}

// ── 說明 ────────────────────────────────────────────────────────────────

// 13. 空字串回全部——「打開來看看有什麼」不該得到一片空白
ok("空查詢回全部", search("").length === HELP.length);

// 14. 用自己的講法也找得到（關鍵字，不只是標題）
ok("關鍵字找得到", search("暗色").some((one) => one.question.includes("介面風格")));
ok("英文也找得到", search("dark").length > 0);

// 15. 標題命中排在內文命中前面
{
  const found = search("對話");
  ok("標題優先", found[0].question.includes("對話"));
}

// 16. 每一條說明都要有答案——空答案比沒有那一條更糟
ok(
  "每條都有答案",
  HELP.every((one) => one.answer.trim().length > 10),
);

console.log(`\n${pass} 通過${fail ? `，${fail} 失敗` : ""}`);
process.exit(fail ? 1 : 0);
