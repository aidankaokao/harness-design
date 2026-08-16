/**
 * 把事件流摺成畫面要的節點。
 *
 * **這是後端 `derive_messages()` 的前端對應物**——同一份事件，不同的投影。後端投影
 * 出「模型看的 history」，這裡投影出「人看的對話」，兩者都不儲存，都從事件算出來。
 *
 * 純函數，所以好測、也好重播（重新整理時補送的歷史走完全一樣的路徑）。
 */
import type { Frame, SessionEventFrame, ToolCallView, ToolResultView } from "@/types/wire";

export type UserNode = {
  kind: "user";
  key: string;
  turn: number;
  text: string;
  /** 非人類輸入（注入的 context、工具結果、壓縮摘要）——UI 要低調處理，不要當成使用者說的話。 */
  source: string;
  /** `source.data`。壓縮摘要用它顯示「摘掉了幾輪」。 */
  meta?: Record<string, unknown>;
};

export type AssistantNode = {
  kind: "assistant";
  key: string;
  turn: number;
  text: string;
  /** 還在串流中，UI 顯示游標。 */
  streaming: boolean;
};

export type ToolNode = {
  kind: "tool";
  key: string;
  turn: number;
  callId: string;
  name: string;
  callView: ToolCallView | null;
  resultView: ToolResultView | null;
  /** 結果的原始文字，UI 沒有對應卡片時的退路。 */
  fallback: string;
  isError: boolean;
  done: boolean;
};

export type TurnEndNode = {
  kind: "turn-end";
  key: string;
  turn: number;
  reason: string;
  error: string | null;
};

/** 對話裡發生過、但不是任何人「說的話」的事，例如一次「本對話都放行」的授權。 */
export type NoticeNode = {
  kind: "notice";
  key: string;
  turn: number;
  text: string;
};

export type Node = UserNode | AssistantNode | ToolNode | TurnEndNode | NoticeNode;

/** 摺疊的中間狀態。放在 store 裡增量推進，不用每次重算整份。 */
export type Conversation = {
  nodes: Node[];
  /** 最後一個 seq，重連時當 `after` 用。 */
  lastSeq: number;
  /** 看過幾個 `turn/start`。節點靠它分組成「一次執行」。 */
  turn: number;
  /** 目前這個 turn 還在跑嗎。過程卡片靠它決定要展開還是收起。 */
  running: boolean;
};

export const emptyConversation: Conversation = {
  nodes: [],
  lastSeq: -1,
  turn: 0,
  running: false,
};

function textOf(blocks: any): string {
  if (!Array.isArray(blocks)) return "";
  return blocks
    .filter((b) => b?.type === "text")
    .map((b) => b.text as string)
    .join("");
}

/** 吃一格，回傳新的對話狀態。不修改傳入的物件。 */
export function reduce(state: Conversation, frame: Frame): Conversation {
  if (frame.kind !== "session") return state;
  const event = frame as SessionEventFrame;
  const nodes = state.nodes.slice();
  const lastSeq = Math.max(state.lastSeq, event.seq);
  let turn = state.turn;
  let running = state.running;

  switch (event.type) {
    // turn 邊界不產生節點，但**沒有它就分不出「過程」與「結果」**——
    // 一個 turn 的最後一則 assistant 訊息才是答案，前面的都是做事的過程。
    case "turn/start": {
      turn += 1;
      running = true;
      break;
    }

    case "user/message": {
      const source = event.data?.source?.kind ?? "user";
      nodes.push({
        kind: "user",
        key: `u-${event.seq}`,
        turn,
        text: textOf(event.data?.content),
        source,
        meta: event.data?.source?.data ?? undefined,
      });
      break;
    }

    case "assistant/chunk": {
      const chunk = event.data?.chunk;
      if (chunk?.type !== "text-delta") break;
      const tail = nodes[nodes.length - 1];
      if (tail?.kind === "assistant" && tail.streaming) {
        nodes[nodes.length - 1] = { ...tail, text: tail.text + chunk.text };
      } else {
        nodes.push({
          kind: "assistant",
          key: `a-${event.seq}`,
          turn,
          text: chunk.text,
          streaming: true,
        });
      }
      break;
    }

    case "assistant/message": {
      // 組裝好的訊息是權威版本；把串流中的那顆定案（沒有文字就丟掉）。
      const text = textOf(event.data?.message?.content);
      const tail = nodes[nodes.length - 1];
      if (tail?.kind === "assistant" && tail.streaming) {
        if (text) nodes[nodes.length - 1] = { ...tail, text, streaming: false };
        else nodes.pop();
      } else if (text) {
        nodes.push({
          kind: "assistant",
          key: `a-${event.seq}`,
          turn,
          text,
          streaming: false,
        });
      }
      break;
    }

    case "tool/call": {
      nodes.push({
        kind: "tool",
        key: `t-${event.data.call_id}`,
        turn,
        callId: event.data.call_id,
        name: event.data.name,
        callView: (frame.view as ToolCallView) ?? null,
        resultView: null,
        fallback: "",
        isError: false,
        done: false,
      });
      break;
    }

    case "tool/result": {
      const index = nodes.findIndex(
        (n) => n.kind === "tool" && n.callId === event.data.call_id,
      );
      if (index < 0) break;
      const node = nodes[index] as ToolNode;
      nodes[index] = {
        ...node,
        resultView: (frame.view as ToolResultView) ?? null,
        fallback: textOf(event.data?.content),
        isError: Boolean(event.data?.is_error),
        done: true,
      };
      break;
    }

    // 授權是 log 裡的一筆事件，所以它跟其他東西一樣是**投影**出來的，重新整理
    // 之後還在原本的位置上——不是一個會被重整洗掉的 toast。
    case "approval/always": {
      nodes.push({
        kind: "notice",
        key: `n-${event.seq}`,
        turn,
        text: `已允許這個對話中的所有 ${event.data?.tool} 呼叫，不再逐次詢問。`,
      });
      break;
    }

    case "turn/end": {
      running = false;
      const reason = event.data?.reason ?? "completed";
      if (reason !== "completed") {
        nodes.push({
          kind: "turn-end",
          key: `e-${event.seq}`,
          turn,
          reason,
          error: event.data?.error?.message ?? null,
        });
      }
      break;
    }
  }

  return { nodes, lastSeq, turn, running };
}

/** 一次吃多格（補送歷史用）。 */
export function reduceAll(state: Conversation, frames: Frame[]): Conversation {
  return frames.reduce(reduce, state);
}

// ── 分組：把「做事的過程」收進一張大卡片 ────────────────────────────────

/** 一次執行的過程：模型的中間敘述、工具呼叫、技能載入。 */
export type ProcessBlock = {
  kind: "process";
  key: string;
  turn: number;
  nodes: Node[];
  /** 還在跑——卡片要展開讓人看得到進度。 */
  running: boolean;
  /** 收起來時要說的話：叫了幾次工具、載了哪些技能。 */
  tools: number;
  skills: string[];
};

export type Block = { kind: "node"; node: Node } | ProcessBlock;

/** 使用者說的話與壓縮摘要**永遠在卡片外面**。
 *
 * 前者是對話的主線，後者是歷史的替身——兩個都不是「這一輪做了什麼」。 */
function isOutside(node: Node): boolean {
  return node.kind === "user" && (node.source === "user" || node.source === "compaction");
}

/**
 * 把節點分成「過程卡片」與「單獨顯示」。
 *
 * **判準是最後一次工具呼叫。** 一個 turn 裡，最後一次工具呼叫之後的 assistant 訊息
 * 就是答案，在那之前的全部是過程——中間的敘述、每一次工具、每一次技能載入。
 *
 * 沒有工具呼叫的 turn（單純問答）**不產生卡片**：把一句話包進折疊卡只是多一次點擊。
 *
 * @param nodes 依序的節點。
 * @param turn 目前跑到第幾個 turn。
 * @param running 那個 turn 還在跑嗎。
 * @returns 要畫的區塊，順序跟輸入一致。
 */
export function groupNodes(nodes: Node[], turn: number, running: boolean): Block[] {
  // 每個 turn 最後一次工具呼叫的位置。沒有就是 -1（那個 turn 不需要卡片）。
  const lastTool = new Map<number, number>();
  nodes.forEach((node, index) => {
    if (node.kind === "tool") lastTool.set(node.turn, index);
  });

  const blocks: Block[] = [];
  let open: ProcessBlock | null = null;

  const flush = () => {
    if (open) blocks.push(open);
    open = null;
  };

  nodes.forEach((node, index) => {
    const cut = lastTool.get(node.turn) ?? -1;
    const inside = !isOutside(node) && node.kind !== "turn-end" && index <= cut;
    if (!inside) {
      flush();
      blocks.push({ kind: "node", node });
      return;
    }
    if (!open || open.turn !== node.turn) {
      flush();
      open = {
        kind: "process",
        key: `p-${node.turn}-${node.key}`,
        turn: node.turn,
        nodes: [],
        running: node.turn === turn && running,
        tools: 0,
        skills: [],
      };
    }
    open.nodes.push(node);
    if (node.kind === "tool") {
      open.tools += 1;
      // 技能載入在收起來的摘要裡值得單獨講——它決定了模型照著哪一份指引在做事。
      if (node.name === "skill") {
        const named = (node.callView as { title?: string } | null)?.title ?? "";
        const name = named.replace(/^skill\s+/, "").trim();
        if (name) open.skills.push(name);
      }
    }
  });
  flush();
  return blocks;
}
