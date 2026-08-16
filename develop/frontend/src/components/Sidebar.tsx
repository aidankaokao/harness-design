/**
 * 側邊欄：懸浮的玻璃卡片、可折疊、可拖寬（寬度記在 localStorage）。
 *
 * **折疊鈕長在這裡，不在 Header。** 控制項要待在它控制的東西上——放在對話欄的
 * Header 裡，等於在一個離側邊欄很遠的地方操作側邊欄。
 */
import {
  Download,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useDev } from "@/stores/dev";
import { useProfile } from "@/stores/profile";
import { useUi } from "@/stores/ui";
import { useSession } from "@/stores/session";
import { ConfirmDialog } from "./ConfirmDialog";
import { ScatterText, sessionLabel } from "./ScatterText";
import { Avatar } from "./SettingsDialog";

const STORAGE_KEY = "harness-sidebar-w";
const MIN = 180;
const MAX = 480;
const COLLAPSED = 64;

export function Sidebar({
  collapsed,
  onToggle,
}: {
  collapsed: boolean;
  onToggle: () => void;
}) {
  const [width, setWidth] = useState(() => {
    const saved = Number(localStorage.getItem(STORAGE_KEY));
    return saved >= MIN && saved <= MAX ? saved : 240;
  });
  const [dragging, setDragging] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const frame = useRef<HTMLDivElement>(null);
  const displayName = useProfile((s) => s.displayName);
  const askDev = useDev((s) => s.ask);
  const openSettings = useUi((s) => s.openSettings);

  const sessions = useSession((s) => s.sessions);
  const currentId = useSession((s) => s.currentId);
  const openSession = useSession((s) => s.openSession);
  const newSession = useSession((s) => s.newSession);
  const deleteSession = useSession((s) => s.deleteSession);

  const onDown = useCallback(() => setDragging(true), []);

  useEffect(() => {
    if (!dragging) return;
    const onMove = (e: MouseEvent) => {
      const left = frame.current?.getBoundingClientRect().left ?? 0;
      setWidth(Math.min(MAX, Math.max(MIN, e.clientX - left)));
    };
    const onUp = () => setDragging(false);
    document.body.style.userSelect = "none";
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      document.body.style.userSelect = "";
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [dragging]);

  useEffect(() => {
    if (!dragging) localStorage.setItem(STORAGE_KEY, String(width));
  }, [dragging, width]);

  return (
    <div
      ref={frame}
      style={{
        width: collapsed ? COLLAPSED : width,
        // 折疊時收成膠囊 = 半個短邊。
        //
        // **不能用 `rounded-full`。** 9999px 會被 CSS 夾成「半個短邊」再畫出來，但
        // 補間跑的是**未夾住的原值**：從 9999 掉到 20 的路上，前 98% 都還遠大於半個
        // 寬度，所以夾住之後看起來一直是膠囊，最後一瞬間才塌下來。寫死實際值就沒有
        // 這個落差，整段都是單調變化。
        borderRadius: collapsed ? COLLAPSED / 2 : undefined,
      }}
      // 沒有 border-r——分隔靠的是卡片邊緣與陰影，不是一條線。
      className={cn(
        "glass-float relative flex shrink-0 flex-col overflow-hidden",
        // 拖寬時**不能**有 transition，否則每一格滑鼠移動都被補間，會拖泥帶水。
        !dragging && "transition-[width,border-radius] duration-300 ease-out",
      )}
    >
      <div
        className={cn(
          "flex h-14 items-center gap-2.5 px-3",
          collapsed && "justify-center px-0",
        )}
      >
        {collapsed ? (
          // 折疊時只有 64px 寬，塞不下「標誌 + 展開鈕」兩個東西。所以讓標誌**就是**
          // 展開鈕：滑過去時圖示換成箭頭。少一個目標，也少一次「這顆是幹嘛的」。
          <button
            type="button"
            onClick={onToggle}
            title="展開側邊欄"
            className="group relative flex h-9 w-9 items-center justify-center rounded-full bg-primary/15 text-primary transition hover:bg-primary hover:text-primary-foreground"
          >
            <Sparkles
              size={18}
              strokeWidth={1.75}
              className="absolute transition-opacity group-hover:opacity-0"
            />
            <PanelLeftOpen
              size={18}
              strokeWidth={1.75}
              className="absolute opacity-0 transition-opacity group-hover:opacity-100"
            />
          </button>
        ) : (
          <>
            {/* 圖示一律圓形：跟折疊時的展開鈕、底下的頭像同一套語彙。 */}
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/15 text-primary">
              <Sparkles size={18} strokeWidth={1.75} />
            </div>
            {/* 雙擊 = 開發者模式的入口。**故意沒有任何提示**——它是給知道的人用的，
                而且單擊不做任何事，所以誤觸的成本是零。 */}
            <span
              onDoubleClick={askDev}
              title="harness"
              className="min-w-0 flex-1 select-none truncate font-semibold"
            >
              harness
            </span>
            <button
              type="button"
              onClick={onToggle}
              title="折疊側邊欄"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-muted-foreground transition hover:bg-surface/70 hover:text-foreground hover:shadow-sm"
            >
              <PanelLeftClose size={18} strokeWidth={1.75} />
            </button>
          </>
        )}
      </div>

      <div className={cn("px-3 pb-2", collapsed && "px-2")}>
        <button
          type="button"
          onClick={() => void newSession()}
          title="新對話"
          className={cn(
            "flex h-9 w-full items-center gap-2 rounded-xl px-3 text-sm text-muted-foreground",
            "transition hover:bg-surface/70 hover:text-foreground hover:shadow-sm",
            collapsed && "justify-center px-0",
          )}
        >
          <Plus size={18} strokeWidth={1.75} />
          {!collapsed && <span>新對話</span>}
        </button>
      </div>

      {!collapsed && <div className="section-label px-4 pb-1 pt-2">對話</div>}

      <nav className={cn("flex-1 overflow-auto px-3 pb-3", collapsed && "px-2")}>
        {sessions.map((session) => {
          const active = session.id === currentId;
          return (
            // 刪除鈕不能包在開啟鈕裡面（button 不能巢狀），所以外面包一層 div，
            // 兩顆並排。刪除鈕**永遠佔位**、只切換透明度——否則滑進滑出時整列會抖。
            <div key={session.id} className="group mb-1 flex items-center gap-0.5">
              <button
                type="button"
                onClick={() => openSession(session.id)}
                title={sessionLabel(session)}
                className={cn(
                  "flex h-9 min-w-0 flex-1 items-center gap-2 rounded-xl px-3 text-sm transition",
                  collapsed && "justify-center px-0",
                  active
                    ? // 選中的那項自己也像一張小卡片浮起來，而不是塗一塊底色。
                      "bg-surface/85 font-semibold text-primary shadow-sm ring-1 ring-[hsl(var(--primary))]/15"
                    : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
                )}
              >
                <MessageSquare
                  size={18}
                  strokeWidth={1.75}
                  // 灰的表示還在資料庫裡沒載入，點開才 hydrate。
                  className={cn("shrink-0", !active && !session.active && "opacity-50")}
                />
                {!collapsed && (
                  <ScatterText text={sessionLabel(session)} className="truncate" />
                )}
              </button>

              {!collapsed && (
                <button
                  type="button"
                  onClick={() => setPendingDelete(session.id)}
                  title={`刪除 ${sessionLabel(session)}`}
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-muted-foreground opacity-0 transition hover:bg-destructive/10 hover:text-destructive focus-visible:opacity-100 group-hover:opacity-100"
                >
                  <Trash2 size={15} strokeWidth={1.75} />
                </button>
              )}
            </div>
          );
        })}
      </nav>

      {/* 帳號列釘在最下面。上緣那條細線是唯一的分隔——它跟對話清單是兩件事。 */}
      <div className={cn("border-t border-[--glass-border] p-3", collapsed && "px-2")}>
        <button
          type="button"
          onClick={() => openSettings()}
          title={`${displayName}——開啟設定`}
          className={cn(
            "group flex h-11 w-full items-center gap-2.5 rounded-xl px-2 text-left transition",
            "hover:bg-surface/70 hover:shadow-sm",
            collapsed && "justify-center px-0",
          )}
        >
          <Avatar name={displayName} />
          {!collapsed && (
            <>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium">{displayName}</span>
                <span className="block truncate text-[11px] text-muted-foreground">
                  未登入
                </span>
              </span>
              <Settings
                size={16}
                strokeWidth={1.75}
                className="shrink-0 text-muted-foreground transition-transform duration-300 group-hover:rotate-90"
              />
            </>
          )}
        </button>
      </div>

      {!collapsed && (
        <div
          className="sidebar-resizer"
          data-dragging={dragging}
          onMouseDown={onDown}
          role="separator"
          aria-orientation="vertical"
        />
      )}


      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(next) => !next && setPendingDelete(null)}
        title="刪除這個對話？"
        destructive
        confirmLabel="刪除"
        description={
          <>
            <span className="font-mono">{pendingDelete}</span>{" "}
            的所有訊息與工具紀錄會從資料庫一併刪除。
            {/* 硬刪。我們不做軟刪，所以封存只有匯出這條路——按鈕就放在旁邊。 */}
            <strong className="font-medium text-foreground">
              這是硬刪除，沒有垃圾桶。
            </strong>
            要留一份就先匯出。
          </>
        }
        extra={
          pendingDelete && (
            <a
              href={api.exportUrl(pendingDelete)}
              download
              className="flex items-center gap-1.5 rounded-xl px-3 py-2 text-xs text-muted-foreground ring-1 ring-[--glass-border] transition hover:bg-surface/70 hover:text-foreground"
            >
              <Download size={13} strokeWidth={1.75} />
              先匯出
            </a>
          )
        }
        onConfirm={() => {
          const id = pendingDelete;
          setPendingDelete(null);
          if (id) void deleteSession(id);
        }}
      />
    </div>
  );
}
