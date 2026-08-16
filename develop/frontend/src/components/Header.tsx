/**
 * Header：h-14，標題＋副標，右側狀態。
 *
 * **沒有底色也沒有底線**——側邊欄與輸入框懸浮之後，一條橫貫的實心橫槓會把版面重新
 * 切回方框，懸浮感就沒了。標題直接坐在背景漸層上。
 *
 * 折疊鈕不在這裡，在 `Sidebar` 上——控制項要待在它控制的東西上。
 */
import { Loader2, Moon, Square, Sun } from "lucide-react";

import { cn } from "@/lib/cn";
import { useSession } from "@/stores/session";
import { useTheme } from "@/stores/theme";

export function Header() {
  const info = useSession((s) => s.info);
  const status = useSession((s) => s.status);
  const cancel = useSession((s) => s.cancel);
  const theme = useTheme((s) => s.theme);
  const toggleTheme = useTheme((s) => s.toggle);

  return (
    <header className="flex h-14 shrink-0 items-center gap-3 px-3">
      <div className="min-w-0 flex-1">
        <div className="truncate text-[15px] font-semibold">
          {info?.workspace ?? "載入中…"}
        </div>
        {info && (
          <div className="truncate text-xs text-muted-foreground">
            {info.provider}/{info.model}｜權限 {info.permission_mode}｜
            {info.tools.length} 個工具
          </div>
        )}
      </div>

      <button
        type="button"
        onClick={toggleTheme}
        title={theme === "dark" ? "切換成淺色" : "切換成深色"}
        aria-label={theme === "dark" ? "切換成淺色" : "切換成深色"}
        // 兩個圖示疊在同一格裡互相淡出淡入，順便轉一下——切換本身就該有點手感。
        className="group relative flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-surface/55 text-muted-foreground ring-1 ring-[--glass-border] transition hover:bg-surface hover:text-foreground"
      >
        <Sun
          size={15}
          strokeWidth={1.75}
          className={cn(
            "absolute transition-all duration-300",
            theme === "dark"
              ? "rotate-90 scale-50 opacity-0"
              : "rotate-0 scale-100 opacity-100",
          )}
        />
        <Moon
          size={15}
          strokeWidth={1.75}
          className={cn(
            "absolute transition-all duration-300",
            theme === "dark"
              ? "rotate-0 scale-100 opacity-100"
              : "-rotate-90 scale-50 opacity-0",
          )}
        />
      </button>

      {/*
        **閒置時這裡什麼都不放。** 一顆寫著「閒置」的標籤（或一顆綠燈）只是在說「沒事
        發生」，而沒事發生本來就看得出來。真正要講的事——連不上、憑證沒設——講在使用者
        要動手的地方，也就是輸入框（見 `lib/readiness.ts`）。

        執行中的這顆留著，因為它是**按鈕**：它是唯一能中止這一輪的地方。
      */}
      {status === "running" && (
        <button
          type="button"
          onClick={() => void cancel()}
          title="中止這一輪"
          className="flex h-8 items-center gap-1.5 rounded-full bg-surface/75 px-3 text-xs font-medium shadow-sm ring-1 ring-[--glass-border] transition hover:bg-surface"
        >
          <Loader2 size={14} strokeWidth={1.75} className="animate-spin text-primary" />
          <span>執行中</span>
          <Square size={12} strokeWidth={2} className="ml-1 text-destructive" />
        </button>
      )}
    </header>
  );
}
