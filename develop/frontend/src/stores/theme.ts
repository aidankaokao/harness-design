/**
 * 佈景主題：淺色 / 深色 / 跟隨系統。
 *
 * 存的是**偏好**（三態），套用的是**解析結果**（兩態）。分開的理由：「跟隨系統」是
 * 一個要一直生效的選擇，不是「開啟當下抄一份系統設定」——後者會在使用者晚上把系統
 * 切成深色之後，還固執地留在淺色。
 *
 * 實際套用的是 `<html data-theme>`，顏色全部由 `index.css` 的變數決定。
 */
import { create } from "zustand";

/** ⚠️ 這兩個字串在 `index.html` 的 inline script 裡也有一份，兩邊要一致。 */
const STORAGE_KEY = "harness-theme";
const PALETTE_KEY = "harness-palette";

export type Theme = "light" | "dark";
export type ThemePreference = Theme | "system";

/**
 * 色盤。**跟深淺色是兩個獨立的軸**——每個色盤都有自己的淺色與深色版本。
 *
 * 這裡只有識別字，顏色全部在 `index.css`。讓 TS 再抄一份色碼就會有兩個真相。
 */
export const PALETTES = ["wave", "ember", "forest", "ocean", "rose", "slate"] as const;
export type Palette = (typeof PALETTES)[number];

function storedPalette(): Palette {
  try {
    const value = localStorage.getItem(PALETTE_KEY);
    return (PALETTES as readonly string[]).includes(value ?? "")
      ? (value as Palette)
      : "wave";
  } catch {
    return "wave";
  }
}

const darkQuery = () => window.matchMedia("(prefers-color-scheme: dark)");

function storedPreference(): ThemePreference {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    // 無痕模式之類拿不到 localStorage——退回跟著系統，不要整個掛掉。
    return "system";
  }
}

function resolve(preference: ThemePreference): Theme {
  if (preference !== "system") return preference;
  return darkQuery().matches ? "dark" : "light";
}

function apply(theme: Theme) {
  document.documentElement.dataset.theme = theme;
}

function applyPalette(palette: Palette) {
  document.documentElement.dataset.palette = palette;
}

type State = {
  preference: ThemePreference;
  /** 實際套用的兩態結果。 */
  theme: Theme;
  setPreference: (preference: ThemePreference) => void;
  palette: Palette;
  setPalette: (palette: Palette) => void;
  /** 在淺／深之間切換，並把選擇定下來（不再跟隨系統）。 */
  toggle: () => void;
};

export const useTheme = create<State>((set, get) => {
  const preference = storedPreference();
  const theme = resolve(preference);
  const palette = storedPalette();
  applyPalette(palette);
  // index.html 已經在首次繪製前設過同一個值；這裡是為了讓非瀏覽器入口（測試、
  // 之後的 Tauri）也拿得到正確狀態。
  apply(theme);

  darkQuery().addEventListener("change", () => {
    if (get().preference !== "system") return;
    const next = resolve("system");
    apply(next);
    set({ theme: next });
  });

  const setPreference = (next: ThemePreference) => {
    try {
      // 「跟隨系統」等於沒有選擇——**刪掉鍵**，而不是存一個 index.html 看不懂的值。
      if (next === "system") localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, next);
    } catch {
      /* 存不起來就只在這次工作階段有效 */
    }
    const theme = resolve(next);
    apply(theme);
    set({ preference: next, theme });
  };

  const setPalette = (next: Palette) => {
    try {
      localStorage.setItem(PALETTE_KEY, next);
    } catch {
      /* 存不起來就只在這次工作階段有效 */
    }
    applyPalette(next);
    set({ palette: next });
  };

  return {
    preference,
    theme,
    palette,
    setPalette,
    setPreference,
    toggle: () => setPreference(get().theme === "dark" ? "light" : "dark"),
  };
});
