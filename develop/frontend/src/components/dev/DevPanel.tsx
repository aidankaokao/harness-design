/**
 * 開發者頁面的外框：接近滿版、但**留一圈邊**的懸浮面板。
 *
 * 留邊不是裝飾——看得到底下的對話，才知道自己是「蓋在應用上」而不是「切換到另一個
 * 應用」。滿版會讓人以為剛剛那場對話不見了。
 */
import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";

import { useDev } from "@/stores/dev";
import { DevSettingsPage } from "./pages/DevSettingsPage";
import { ProgressPage } from "./pages/ProgressPage";
import { RuntimePage } from "./pages/RuntimePage";

const TITLES: Record<string, { title: string; caption: string }> = {
  progress: { title: "開發進度", caption: "跟 docs/development-plan.md §3 同一份內容" },
  runtime: { title: "執行期資訊", caption: "這個後端現在實際掛了什麼" },
  settings: { title: "開發者設定", caption: "只影響這台機器的瀏覽器" },
};

export function DevPanel() {
  const page = useDev((s) => s.page);
  const close = useDev((s) => s.close);
  const meta = page ? TITLES[page] : null;

  return (
    <Dialog.Root open={page !== null} onOpenChange={(open) => !open && close()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/30 backdrop-blur-[2px]" />
        <Dialog.Content className="glass-float fixed left-1/2 top-1/2 z-50 flex h-[92vh] w-[94vw] max-w-6xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden bg-card p-0">
          <div className="flex h-14 shrink-0 items-center gap-3 border-b border-[--glass-border] px-5">
            <div className="min-w-0 flex-1">
              <Dialog.Title className="truncate text-sm font-semibold">
                {meta?.title ?? ""}
              </Dialog.Title>
              <Dialog.Description className="truncate text-xs text-muted-foreground">
                {meta?.caption ?? ""}
              </Dialog.Description>
            </div>
            <Dialog.Close
              className="flex h-8 w-8 items-center justify-center rounded-full text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
              title="關閉"
            >
              <X size={16} strokeWidth={2} />
            </Dialog.Close>
          </div>

          <div className="min-h-0 flex-1 overflow-auto p-5">
            {page === "progress" && <ProgressPage />}
            {page === "runtime" && <RuntimePage />}
            {page === "settings" && <DevSettingsPage />}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function DevSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6">
      <div className="section-label mb-2">{title}</div>
      {children}
    </section>
  );
}
