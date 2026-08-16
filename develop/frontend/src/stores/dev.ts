/**
 * 開發者模式：把「使用者不該常看到」的東西收起來，需要時再叫出來。
 *
 * ## ⚠️ 這是一道門，不是一道牆
 *
 * 密碼存在**這台機器的 localStorage** 裡，前端自己比對。任何人開 devtools 都看得到，
 * 也改得掉。它擋的是「誤觸」與「不小心讓客戶看到開發中的東西」，**不是未授權存取**。
 *
 * 真正的存取控制要做在後端（API 要驗身分），而現在整個 `/api` 本來就沒有驗證——所以
 * 在這裡假裝有安全性，只會製造一種其實不存在的安心感。等後端有登入了，這裡會變成
 * 「向伺服器要一個開發者 token」，而不是被整個丟掉。
 *
 * 所以密碼**不做雜湊**：雜湊會讓它看起來像個安全機制。明文存、明白講。
 */
import { create } from "zustand";

const PASSWORD_KEY = "harness-dev-password";
const UNLOCKED_KEY = "harness-dev-unlocked";
export const DEFAULT_PASSWORD = "admin";

/** 開發者頁面的識別碼。加一頁 = 這裡加一個。 */
export type DevPageId = "progress" | "runtime" | "settings";

function read(key: string): string {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* 無痕模式之類 —— 頂多是重整之後要再解鎖一次 */
  }
}

type State = {
  /** 開發者模式開著沒有。**跨重整記住**——不然每次熱重載都要再輸入一次。 */
  unlocked: boolean;
  /** 橢圓選單有沒有展開。 */
  menuOpen: boolean;
  /** 目前打開哪一頁；`null` 表示沒有。 */
  page: DevPageId | null;
  /** 解鎖對話框開著沒有。 */
  asking: boolean;
  /** 上一次解鎖失敗的訊息。 */
  error: string;

  ask: () => void;
  cancelAsk: () => void;
  unlock: (password: string) => boolean;
  lock: () => void;
  toggleMenu: () => void;
  open: (page: DevPageId) => void;
  close: () => void;
  /** 改密碼。舊密碼對不上就回 `false`，**不會**留下任何痕跡。 */
  changePassword: (current: string, next: string) => boolean;
  /** 密碼還是預設值嗎（設定頁要提醒）。 */
  isDefaultPassword: () => boolean;
};

export const useDev = create<State>((set) => ({
  unlocked: read(UNLOCKED_KEY) === "1",
  menuOpen: false,
  page: null,
  asking: false,
  error: "",

  ask: () => set({ asking: true, error: "" }),
  cancelAsk: () => set({ asking: false, error: "" }),

  unlock: (password) => {
    const expected = read(PASSWORD_KEY) || DEFAULT_PASSWORD;
    if (password !== expected) {
      set({ error: "密碼不對" });
      return false;
    }
    write(UNLOCKED_KEY, "1");
    // 解鎖之後**不自動展開選單**：橢圓自己會浮出來，那已經是足夠的回饋。
    set({ unlocked: true, asking: false, error: "", menuOpen: false });
    return true;
  },

  lock: () => {
    write(UNLOCKED_KEY, null);
    set({ unlocked: false, menuOpen: false, page: null });
  },

  toggleMenu: () => set((s) => ({ menuOpen: !s.menuOpen })),
  // 打開一頁就把選單收起來——泡泡留在滿版面板後面只是噪音。
  open: (page) => set({ page, menuOpen: false }),
  close: () => set({ page: null }),

  changePassword: (current, next) => {
    const expected = read(PASSWORD_KEY) || DEFAULT_PASSWORD;
    if (current !== expected || !next) return false;
    write(PASSWORD_KEY, next);
    return true;
  },

  isDefaultPassword: () => !read(PASSWORD_KEY) || read(PASSWORD_KEY) === DEFAULT_PASSWORD,
}));

export { PASSWORD_KEY, UNLOCKED_KEY };
