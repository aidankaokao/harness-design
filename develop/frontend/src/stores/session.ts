/**
 * Session 狀態：事件流的訂閱者。
 *
 * 用原生 `EventSource` 訂閱 SSE。斷線時瀏覽器會自動重連，我們用 `?after=<lastSeq>`
 * 讓伺服器只補送沒看過的——**重連不掉事件**是協定設計的一部分，不是前端的事後補救。
 */
import { create } from "zustand";

import { api } from "@/lib/api";
import {
  emptyConversation,
  reduce,
  type Conversation,
} from "@/lib/conversation";
import type {
  ApprovalDecision,
  ApprovalFrame,
  AppInfo,
  Frame,
  SessionSummary,
} from "@/types/wire";

type State = {
  info: AppInfo | null;
  sessions: SessionSummary[];
  currentId: string | null;
  conversation: Conversation;
  status: "idle" | "running";
  /** SSE 通著沒有。斷線時瀏覽器會自己重試，但**畫面得說出來**——否則看起來就只是
   *  agent 很安靜，跟真的閒置分不出來。 */
  connected: boolean;
  approvals: ApprovalFrame[];
  error: string | null;

  boot: () => Promise<void>;
  openSession: (id: string) => void;
  newSession: () => Promise<void>;
  /** 重抓 /api/info。改完 LLM 路由要叫它——「能不能對話」的條件變了。 */
  refreshInfo: () => Promise<void>;
  deleteSession: (id: string) => Promise<void>;
  send: (text: string) => Promise<void>;
  cancel: () => Promise<void>;
  answer: (id: string, decision: ApprovalDecision) => Promise<void>;
  dismissError: () => void;
};

let source: EventSource | null = null;

export const useSession = create<State>((set, get) => ({
  info: null,
  sessions: [],
  currentId: null,
  conversation: emptyConversation,
  status: "idle",
  connected: false,
  approvals: [],
  error: null,

  boot: async () => {
    try {
      const [info, sessions] = await Promise.all([
        api.info(),
        api.listSessions(),
      ]);
      set({ info, sessions, error: null });
      // 已經在看某個對話就別把它踢掉——boot 也是「連不上」時的重試入口。
      if (get().currentId !== null) return;
      // **有舊對話就停在清單，不自動接續。** 開機直接跳進某一個舊對話，等於替使用者
      // 決定他想繼續哪一件事——而那多半猜錯。
      if (sessions.length === 0) await get().newSession();
    } catch (e) {
      set({ error: (e as Error).message });
    }
  },

  openSession: (id) => {
    source?.close();
    set({
      currentId: id,
      conversation: emptyConversation,
      approvals: [],
      status: "idle",
      connected: false,
    });

    const connect = () => {
      // 每次（含瀏覽器自動重連）都從目前的 lastSeq 續傳。
      source?.close();
      source = new EventSource(api.eventsUrl(id, get().conversation.lastSeq));
      source.onopen = () => {
        if (get().currentId !== id) return;
        set({ connected: true, error: null });
        // 順手重抓 /api/info：後端有可能是「補上金鑰之後重啟」才回來的，不重抓的話
        // 畫面會繼續拿著舊的「憑證沒設定」擋著使用者。
        void api
          .info()
          .then((info) => get().currentId === id && set({ info }))
          .catch(() => {
            /* 拿不到就維持舊的，下次重連再試 */
          });
      };
      source.onmessage = (event) => {
        const frame = JSON.parse(event.data) as Frame;
        set((prev) => apply(prev, frame));
      };
      source.onerror = () => {
        // EventSource 自己會重試，但它記不得 lastSeq——關掉重開才帶得到 after。
        source?.close();
        if (get().currentId === id) set({ connected: false });
        window.setTimeout(() => {
          if (get().currentId === id) connect();
        }, 1000);
      };
    };
    connect();
  },

  newSession: async () => {
    try {
      const created = await api.createSession();
      set((prev) => ({ sessions: [...prev.sessions, created] }));
      get().openSession(created.id);
    } catch (e) {
      set({ error: (e as Error).message });
    }
  },

  refreshInfo: async () => {
    try {
      set({ info: await api.info() });
    } catch {
      /* 拿不到就維持舊的 */
    }
  },

  deleteSession: async (id) => {
    try {
      await api.deleteSession(id);
    } catch (e) {
      set({ error: (e as Error).message });
      return;
    }
    const rest = get().sessions.filter((one) => one.id !== id);
    set({ sessions: rest });
    // 刪的不是正在看的那個就不動畫面——連線還接在原本的 session 上。
    if (get().currentId !== id) return;
    // 刪掉最後一個就開一個新的：對話區沒有「什麼都不選」這個合法狀態。
    if (rest.length > 0) get().openSession(rest[0].id);
    else await get().newSession();
  },

  send: async (text) => {
    const id = get().currentId;
    if (!id) return;
    try {
      await api.send(id, text);
    } catch (e) {
      set({ error: (e as Error).message });
    }
  },

  cancel: async () => {
    const id = get().currentId;
    if (!id) return;
    try {
      await api.cancel(id);
    } catch (e) {
      set({ error: (e as Error).message });
    }
  },

  answer: async (approvalId, decision) => {
    // 先樂觀移除：等待中的 dialog 不該在網路來回時還卡在畫面上。
    set((prev) => ({ approvals: prev.approvals.filter((a) => a.id !== approvalId) }));
    try {
      await api.answerApproval(approvalId, decision);
    } catch (e) {
      set({ error: (e as Error).message });
    }
  },

  dismissError: () => set({ error: null }),
}));

function apply(prev: State, frame: Frame): Partial<State> {
  switch (frame.kind) {
    case "session": {
      const next: Partial<State> = { conversation: reduce(prev.conversation, frame) };
      // 自動命名會在第一輪結束後才到。它是 session 事件，所以跟其他東西走同一條路
      // ——不必另外輪詢，也不必手動重抓清單。
      if (frame.type === "session/title") {
        const title = (frame.data?.title as string) ?? null;
        next.sessions = prev.sessions.map((one) =>
          one.id === prev.currentId ? { ...one, title } : one,
        );
      }
      return next;
    }
    case "status":
      return { status: frame.status };
    case "approval":
      return prev.approvals.some((a) => a.id === frame.id)
        ? {}
        : { approvals: [...prev.approvals, frame] };
    case "approval-resolved":
      return { approvals: prev.approvals.filter((a) => a.id !== frame.id) };
    case "error":
      return { error: frame.message };
  }
}
