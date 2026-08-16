/**
 * 開發進度：分期 → 項目 → 狀態。
 *
 * 三種狀態而不是兩種：**「刻意鎖住」跟「還沒做」不一樣**。網路搜尋是寫好了但關起來，
 * 沙箱是根本還沒有——把它們畫成同一個灰點，看的人會問錯問題。
 */
import { Check, Lock, Minus } from "lucide-react";

import { cn } from "@/lib/cn";
import { DevSection } from "../DevPanel";
import { FACTS, PHASES, type Status } from "../progress-data";

const STYLE: Record<Status, { icon: typeof Check; ring: string; label: string }> = {
  done: { icon: Check, ring: "bg-primary/15 text-primary", label: "已完成" },
  locked: { icon: Lock, ring: "bg-amber-500/15 text-amber-600", label: "刻意鎖住" },
  todo: { icon: Minus, ring: "bg-surface/70 text-muted-foreground", label: "還沒做" },
};

export function ProgressPage() {
  return (
    <>
      <DevSection title="量過的數字">
        <div className="flex flex-wrap gap-2.5">
          {FACTS.map((fact) => (
            <div
              key={fact.label}
              className="glass-card min-w-[8.5rem] flex-1 px-4 py-3"
              title={fact.note}
            >
              <div className="text-2xl font-semibold tabular-nums">{fact.value}</div>
              <div className="text-xs text-muted-foreground">{fact.label}</div>
              {fact.note && (
                <div className="mt-1 text-[11px] leading-snug text-muted-foreground/80">
                  {fact.note}
                </div>
              )}
            </div>
          ))}
        </div>
      </DevSection>

      {PHASES.map((phase) => {
        const done = phase.items.filter((i) => i.status === "done").length;
        return (
          <DevSection key={phase.id} title={`${phase.title} — ${phase.caption}`}>
            <div className="mb-2 flex items-center gap-2">
              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface/70">
                <div
                  className="h-full rounded-full bg-primary/70 transition-[width] duration-500"
                  style={{ width: `${(done / phase.items.length) * 100}%` }}
                />
              </div>
              <span className="text-xs tabular-nums text-muted-foreground">
                {done}/{phase.items.length}
              </span>
            </div>

            <ul className="grid gap-1.5 sm:grid-cols-2">
              {phase.items.map((item) => {
                const style = STYLE[item.status];
                return (
                  <li
                    key={item.name}
                    className="flex items-start gap-2.5 rounded-xl px-2.5 py-2 transition hover:bg-surface/50"
                  >
                    <span
                      title={style.label}
                      className={cn(
                        "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full",
                        style.ring,
                      )}
                    >
                      <style.icon size={12} strokeWidth={2.5} />
                    </span>
                    <span className="min-w-0">
                      <span
                        className={cn(
                          "block text-sm",
                          item.status === "todo" && "text-muted-foreground",
                        )}
                      >
                        {item.name}
                      </span>
                      {item.note && (
                        <span className="block text-xs text-muted-foreground">
                          {item.note}
                        </span>
                      )}
                      {item.where && (
                        <span className="block font-mono text-[11px] text-muted-foreground/70">
                          {item.where}
                        </span>
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
          </DevSection>
        );
      })}
    </>
  );
}
