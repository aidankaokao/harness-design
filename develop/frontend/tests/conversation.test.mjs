/**
 * `lib/conversation.ts` 的分組邏輯。
 *
 * **不裝測試框架。** 這個檔案只需要「跑起來、對答案」，而 vite 已經帶了 esbuild，
 * 所以 `npm test` 就是「轉譯一個純函數檔 + 用 node 跑斷言」。多一個 devDependency
 * 換不到東西。
 *
 * 測的是**摺疊**（純函數），不是 React 畫面——畫面要測得靠瀏覽器，那是另一種成本。
 */
import { reduceAll, emptyConversation, groupNodes } from "./.build/conversation.mjs";

let pass = 0, fail = 0;
const ok = (name, cond) => { cond ? pass++ : (fail++, console.log("  ✗", name)); };

const ev = (seq, type, data = {}, view = null) => ({ kind: "session", seq, type, data, view });
const run = (...frames) => reduceAll(emptyConversation, frames);

const user = (seq, text) => ev(seq, "user/message", { content: [{ type: "text", text }], source: { kind: "user" } });
const asst = (seq, text) => ev(seq, "assistant/message", { message: { content: [{ type: "text", text }] } });
const call = (seq, id, name) => ev(seq, "tool/call", { call_id: id, name }, { card: "generic", title: `${name} x` });
const result = (seq, id) => ev(seq, "tool/result", { call_id: id, content: [{ type: "text", text: "ok" }] });

// ── 1. 沒有工具的 turn 不產生卡片 ──
{
  const s = run(ev(0, "turn/start"), user(1, "嗨"), asst(2, "你好"), ev(3, "turn/end", { reason: "completed" }));
  const b = groupNodes(s.nodes, s.turn, s.running);
  ok("純問答不產生卡片", b.every((x) => x.kind === "node"));
  ok("純問答節點數不變", b.length === 2);
}

// ── 2. 有工具 → 過程進卡片，最後的答案留在外面 ──
{
  const s = run(
    ev(0, "turn/start"), user(1, "查一下"),
    asst(2, "我先查查"), call(3, "c1", "grep"), result(4, "c1"),
    asst(5, "查到了：在 cart.py"),
    ev(6, "turn/end", { reason: "completed" }),
  );
  const b = groupNodes(s.nodes, s.turn, s.running);
  ok("使用者訊息在卡片外", b[0].kind === "node" && b[0].node.kind === "user");
  ok("中間有一張過程卡", b[1].kind === "process");
  ok("卡片裡是旁白+工具", b[1].kind === "process" && b[1].nodes.length === 2);
  ok("工具計數", b[1].kind === "process" && b[1].tools === 1);
  ok("最後的答案在卡片外", b[2].kind === "node" && b[2].node.text === "查到了：在 cart.py");
  ok("跑完了 → 不是 running", b[1].kind === "process" && b[1].running === false);
}

// ── 3. 還在跑 → 卡片要展開 ──
{
  const s = run(ev(0, "turn/start"), user(1, "查"), asst(2, "我查查"), call(3, "c1", "grep"));
  const b = groupNodes(s.nodes, s.turn, s.running);
  ok("進行中 → running", b.find((x) => x.kind === "process")?.running === true);
}

// ── 4. 技能載入會被摘要出來 ──
{
  const s = run(
    ev(0, "turn/start"), user(1, "寫報告"),
    call(2, "c1", "skill"), result(3, "c1"),
    call(4, "c2", "data_query"), result(5, "c2"),
    asst(6, "報告如下"), ev(7, "turn/end", { reason: "completed" }),
  );
  const p = groupNodes(s.nodes, s.turn, s.running).find((x) => x.kind === "process");
  ok("技能名稱抓得到", p.skills.length === 1 && p.skills[0] === "x");
  ok("工具算兩次", p.tools === 2);
}

// ── 5. 多個 turn 各自一張卡 ──
{
  const s = run(
    ev(0, "turn/start"), user(1, "一"), call(2, "c1", "grep"), result(3, "c1"), asst(4, "答一"), ev(5, "turn/end", { reason: "completed" }),
    ev(6, "turn/start"), user(7, "二"), call(8, "c2", "read"), result(9, "c2"), asst(10, "答二"), ev(11, "turn/end", { reason: "completed" }),
  );
  const b = groupNodes(s.nodes, s.turn, s.running);
  const cards = b.filter((x) => x.kind === "process");
  ok("兩個 turn 兩張卡", cards.length === 2);
  ok("卡片不會跨 turn", cards[0].turn === 1 && cards[1].turn === 2);
  ok("舊的 turn 不再 running", cards[0].running === false);
}

// ── 6. 壓縮摘要留在卡片外 ──
{
  const s = run(
    ev(0, "turn/start"),
    ev(1, "user/message", { content: [{ type: "text", text: "摘要" }], source: { kind: "compaction", data: { turns: 2 } } }),
    user(2, "問題"), call(3, "c1", "grep"), result(4, "c1"), asst(5, "答"),
    ev(6, "turn/end", { reason: "completed" }),
  );
  const b = groupNodes(s.nodes, s.turn, s.running);
  ok("壓縮摘要在卡片外", b[0].kind === "node" && b[0].node.source === "compaction");
}

// ── 7. 真實的事件序列（從後端 log 抄下來的）──
{
  // turn/start → 使用者提問 → 時間 context → 旁白 → 工具 → 答案 → turn/end
  const s = run(
    ev(0, "turn/start"),
    user(1, "workspace 裡有幾個 def？"),
    ev(2, "user/message", {
      content: [{ type: "text", text: "現在是 2026-08-16（週日）05:00 +08:00。" }],
      source: { kind: "runtime-context" },
    }),
    asst(3, "我用 grep 找一下"),
    call(4, "c1", "grep"),
    result(5, "c1"),
    asst(6, "總共 6 個。"),
    ev(7, "turn/end", { reason: "completed" }),
  );
  const b = groupNodes(s.nodes, s.turn, s.running);
  ok("提問在最外面", b[0].kind === "node" && b[0].node.text.includes("幾個 def"));
  ok("注入的 context 收進卡片", b[1].kind === "process" && b[1].nodes[0].source === "runtime-context");
  ok("卡片裡有旁白與工具", b[1].kind === "process" && b[1].nodes.length === 3);
  ok("答案留在最後面", b[2].kind === "node" && b[2].node.text === "總共 6 個。");
  ok("只有三個區塊", b.length === 3);
}

console.log(`\n${pass} 通過${fail ? `，${fail} 失敗` : ""}`);
process.exit(fail ? 1 : 0);
