/**
 * 擋住對話的原因。
 *
 * **講三件事：壞了什麼、為什麼、怎麼修。** 只講前兩件的話，使用者知道自己卡住了卻不
 * 知道下一步——那跟一顆紅燈沒有差別。
 */
import { AlertTriangle, RefreshCw } from "lucide-react";

import { cn } from "@/lib/cn";
import type { Readiness } from "@/lib/readiness";
import { useSession } from "@/stores/session";

export function Blocker({
  ready,
  className,
}: {
  ready: Readiness;
  className?: string;
}) {
  const boot = useSession((s) => s.boot);
  if (ready.level === "ok") return null;
  const bad = ready.level === "blocked";

  return (
    <div
      role="alert"
      className={cn(
        "flex items-start gap-2.5 rounded-2xl px-3.5 py-3 text-xs leading-relaxed ring-1",
        bad
          ? "bg-destructive/[0.08] ring-[hsl(var(--destructive))]/25"
          : "bg-warning/[0.1] ring-[hsl(var(--warning))]/25",
        className,
      )}
    >
      <AlertTriangle
        size={15}
        strokeWidth={1.75}
        className={cn("mt-0.5 shrink-0", bad ? "text-destructive" : "text-warning")}
      />
      <div className="min-w-0 flex-1">
        <div className={cn("font-medium", bad ? "text-destructive" : "text-warning")}>
          {ready.title}
        </div>
        <div className="mt-0.5 text-muted-foreground">{ready.detail}</div>
      </div>
      {ready.retryable && (
        <button
          type="button"
          onClick={() => void boot()}
          className="flex shrink-0 items-center gap-1.5 rounded-full bg-surface/70 px-2.5 py-1 font-medium ring-1 ring-[--glass-border] transition hover:bg-surface"
        >
          <RefreshCw size={12} strokeWidth={2} />
          重試
        </button>
      )}
    </div>
  );
}
