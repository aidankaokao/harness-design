/**
 * 介面層的共用狀態：目前只有「設定對話框開在哪一頁」。
 *
 * **為什麼要一個 store**：側邊欄的齒輪要開它，助手的「去設定 LLM」也要開它，而那兩個
 * 元件離很遠。把狀態往上提到 App 再一路傳下去也可以，但那會讓每一層都認識一個跟它
 * 無關的東西——**共用的狀態就住在共用的地方**。
 */
import { create } from "zustand";

export type SettingsTab = "general" | "llm" | "skills" | "data" | "workspace";

type State = {
  /** 設定開在哪一頁；`null` 表示沒開。 */
  settings: SettingsTab | null;
  openSettings: (tab?: SettingsTab) => void;
  closeSettings: () => void;
};

export const useUi = create<State>((set) => ({
  settings: null,
  openSettings: (tab = "general") => set({ settings: tab }),
  closeSettings: () => set({ settings: null }),
}));
