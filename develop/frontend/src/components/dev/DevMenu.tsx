/**
 * 開發者選單：主畫面右上角的懸浮橢圓，點開往下長出一串泡泡。
 *
 * **它浮在主畫面上，不在 Header 裡。** Header 是這個對話的東西（標題、狀態）；開發者
 * 選單跟對話無關，它是覆蓋在整個應用上的一層。放進 Header 會讓它看起來像對話的一部分。
 *
 * 泡泡是**逐一延遲**出現的（每顆差 40ms）。同時出現的話，三顆泡泡看起來像一塊面板
 * 突然彈出來；錯開之後才讀得出「它們是從那顆橢圓長出來的」。
 */
import { ChevronDown, FlaskConical, Gauge, Lock, Settings2, Wrench } from "lucide-react";

import { cn } from "@/lib/cn";
import { useDev, type DevPageId } from "@/stores/dev";

const PAGES: { id: DevPageId; label: string; hint: string; icon: typeof Gauge }[] = [
  { id: "progress", label: "開發進度", hint: "分期、狀態、量過的數字", icon: Gauge },
  { id: "runtime", label: "執行期資訊", hint: "工作區、模型、工具、路由", icon: Wrench },
  { id: "settings", label: "開發者設定", hint: "改密碼、關閉模式", icon: Settings2 },
];

export function DevMenu() {
  const unlocked = useDev((s) => s.unlocked);
  const menuOpen = useDev((s) => s.menuOpen);
  const toggleMenu = useDev((s) => s.toggleMenu);
  const open = useDev((s) => s.open);
  const lock = useDev((s) => s.lock);

  if (!unlocked) return null;

  return (
    // pointer-events-none 在容器上、auto 在按鈕上：泡泡沒展開時，這一塊不能擋住底下
    // 的對話（它蓋在對話區的右上角）。
    <div className="pointer-events-none absolute right-4 top-16 z-30 flex flex-col items-end gap-2">
      <div className="pointer-events-auto flex items-center gap-1.5">
        <button
          type="button"
          onClick={toggleMenu}
          title="開發者選單"
          className={cn(
            "glass-float flex h-9 items-center gap-2 px-3.5 text-sm transition",
            // 橢圓：高度的一半。理由同側邊欄折疊——不要用 rounded-full。
            "rounded-[18px] hover:shadow-lg",
            menuOpen ? "text-primary" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <FlaskConical size={15} strokeWidth={1.75} />
          <span className="font-medium">開發者選單</span>
          <ChevronDown
            size={14}
            strokeWidth={2}
            className={cn("transition-transform duration-200", menuOpen && "rotate-180")}
          />
        </button>

        <button
          type="button"
          onClick={lock}
          title="關閉開發者模式"
          className="glass-float flex h-9 w-9 items-center justify-center rounded-[18px] text-muted-foreground transition hover:text-destructive hover:shadow-lg"
        >
          <Lock size={15} strokeWidth={1.75} />
        </button>
      </div>

      {menuOpen &&
        PAGES.map((page, index) => (
          <button
            key={page.id}
            type="button"
            onClick={() => open(page.id)}
            style={{ animationDelay: `${index * 40}ms` }}
            className="dev-bubble glass-float pointer-events-auto flex w-56 items-center gap-2.5 rounded-2xl px-3.5 py-2.5 text-left transition hover:shadow-lg"
          >
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/15 text-primary">
              <page.icon size={16} strokeWidth={1.75} />
            </span>
            <span className="min-w-0">
              <span className="block truncate text-sm font-medium">{page.label}</span>
              <span className="block truncate text-xs text-muted-foreground">
                {page.hint}
              </span>
            </span>
          </button>
        ))}
    </div>
  );
}
