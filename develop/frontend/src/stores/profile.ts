/**
 * 使用者身分。
 *
 * **目前沒有帳號機制，所以只有「訪客」。** 名稱純粹存在這台機器的瀏覽器裡，不會送到
 * 後端、也不進 session log——它是介面上的稱呼，不是身分驗證。之後真的接了登入，這裡
 * 會變成「從伺服器拿到的身分」的其中一個 fallback，而不是被整個丟掉。
 */
import { create } from "zustand";

const STORAGE_KEY = "harness-display-name";
export const GUEST = "訪客";

/** 這些鍵都是「這台機器上的偏好」，設定裡的重設按鈕會一次清掉。 */
export const LOCAL_KEYS = [
  STORAGE_KEY,
  "harness-theme",
  "harness-palette",
  "harness-sidebar-w",
  // 開發者模式也住在這台機器上，所以「重設偏好」要一起清掉——留著一個解鎖狀態、
  // 一個改過的密碼，就變成「重設之後還有東西記得我」。
  "harness-dev-password",
  "harness-dev-unlocked",
];

function stored(): string {
  try {
    return localStorage.getItem(STORAGE_KEY)?.trim() || "";
  } catch {
    return "";
  }
}

type State = {
  /** 使用者設定的稱呼；空字串代表沿用「訪客」。 */
  name: string;
  /** 實際要顯示的字。 */
  displayName: string;
  setName: (name: string) => void;
};

export const useProfile = create<State>((set) => {
  const name = stored();
  return {
    name,
    displayName: name || GUEST,
    setName: (next: string) => {
      const trimmed = next.trim();
      try {
        if (trimmed) localStorage.setItem(STORAGE_KEY, trimmed);
        else localStorage.removeItem(STORAGE_KEY);
      } catch {
        /* 存不起來就只在這次工作階段有效 */
      }
      set({ name: trimmed, displayName: trimmed || GUEST });
    },
  };
});

/** 取名字的前一到兩個字當頭像。 */
export function initials(name: string): string {
  const first = Array.from(name.trim())[0];
  return first ? first.toUpperCase() : "訪";
}
