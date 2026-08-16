/**
 * 開機畫面：選一個舊對話，或開一個新的。
 *
 * **不自動接續上次那個。** 開機直接跳進某個舊對話，等於替使用者決定他想繼續哪一件
 * 事——而那多半猜錯。有東西可選就讓他選。
 */
import { MessageSquare, Plus, Sparkles } from "lucide-react";

import { cn } from "@/lib/cn";
import { readiness } from "@/lib/readiness";
import { useSession } from "@/stores/session";
import { ScatterText, sessionLabel } from "./ScatterText";
import { Blocker } from "./Blocker";

export function SessionPicker() {
  const sessions = useSession((s) => s.sessions);
  const openSession = useSession((s) => s.openSession);
  const newSession = useSession((s) => s.newSession);
  const info = useSession((s) => s.info);
  const connected = useSession((s) => s.connected);
  // watching=false：還沒選對話，本來就沒有串流——這時報「串流中斷」只會嚇人。
  const ready = readiness(info, connected, false);
  const blocked = ready.level === "blocked";

  return (
    <div className="mx-auto flex h-full max-w-lg flex-col items-center justify-center gap-5 px-4 py-8">
      <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-primary to-[hsl(var(--primary-2))] text-primary-foreground shadow-lg shadow-primary/25">
        <Sparkles size={26} strokeWidth={1.75} />
      </div>

      {ready.level !== "ok" && <Blocker ready={ready} className="w-full" />}

      <button
        type="button"
        onClick={() => void newSession()}
        disabled={blocked}
        className={cn(
          "flex h-11 w-full items-center justify-center gap-2 rounded-2xl bg-primary text-sm font-medium text-primary-foreground shadow-md shadow-primary/25 transition",
          blocked ? "opacity-50" : "hover:-translate-y-px hover:shadow-lg",
        )}
      >
        <Plus size={18} strokeWidth={2} />
        開始新對話
      </button>

      {sessions.length > 0 && (
        <div className="w-full">
          <div className="section-label mb-2 px-1">繼續之前的</div>
          <div className="flex max-h-72 flex-col gap-1.5 overflow-auto">
            {sessions.map((one) => (
              <button
                key={one.id}
                type="button"
                onClick={() => openSession(one.id)}
                className="glass-card flex items-center gap-3 px-3.5 py-2.5 text-left transition hover:-translate-y-px hover:shadow-md"
              >
                <MessageSquare
                  size={16}
                  strokeWidth={1.75}
                  className={cn(
                    "shrink-0",
                    // 已經在記憶體裡的比較亮；灰的那些點開才會從資料庫載回來。
                    one.active ? "text-primary" : "text-muted-foreground",
                  )}
                />
                <ScatterText
                  text={sessionLabel(one)}
                  className="min-w-0 flex-1 truncate text-sm font-medium"
                />
                <span className="shrink-0 text-xs text-muted-foreground">
                  {one.events} 筆・{when(one.updated_at)}
                </span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/** 粗略的相對時間。精確到分鐘沒有意義，這裡只是要分辨「剛剛」跟「上個月」。 */
function when(epochMs: number): string {
  if (!epochMs) return "—";
  const minutes = Math.floor((Date.now() - epochMs) / 60000);
  if (minutes < 1) return "剛剛";
  if (minutes < 60) return `${minutes} 分鐘前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小時前`;
  return `${Math.floor(hours / 24)} 天前`;
}
