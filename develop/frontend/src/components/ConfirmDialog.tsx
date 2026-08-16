/**
 * 確認框：做不可逆的事之前擋一下。
 *
 * 刻意**不能**用 Esc 或點外面關掉——那兩個手勢在別的地方是「算了」，在這裡會變成
 * 「不小心避開了一個問題」。要離開就明確按取消。
 */
import * as Dialog from "@radix-ui/react-dialog";
import { AlertTriangle } from "lucide-react";

import { cn } from "@/lib/cn";

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "確認",
  destructive = false,
  extra,
  onConfirm,
  onOpenChange,
}: {
  open: boolean;
  title: string;
  description: React.ReactNode;
  confirmLabel?: string;
  destructive?: boolean;
  /** 動手之前的替代出路，例如「先匯出」。放在按鈕列左邊，跟取消／確認分開。 */
  extra?: React.ReactNode;
  onConfirm: () => void;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/30 backdrop-blur-[2px]" />
        <Dialog.Content
          className="glass-float fixed left-1/2 top-1/2 z-50 w-[92vw] max-w-sm -translate-x-1/2 -translate-y-1/2 bg-card p-5"
          onEscapeKeyDown={(e) => e.preventDefault()}
          onPointerDownOutside={(e) => e.preventDefault()}
        >
          <div className="mb-3 flex items-center gap-2.5">
            <span
              className={cn(
                "flex h-9 w-9 shrink-0 items-center justify-center rounded-full",
                destructive
                  ? "bg-destructive/[0.12] text-destructive"
                  : "bg-warning/[0.15] text-warning",
              )}
            >
              <AlertTriangle size={17} strokeWidth={1.75} />
            </span>
            <Dialog.Title className="text-[15px] font-semibold">{title}</Dialog.Title>
          </div>

          <Dialog.Description asChild>
            <div className="mb-5 text-sm leading-relaxed text-muted-foreground">
              {description}
            </div>
          </Dialog.Description>

          <div className="flex items-center justify-end gap-2">
            {extra && <div className="mr-auto">{extra}</div>}
            <button
              type="button"
              onClick={() => onOpenChange(false)}
              className="h-9 rounded-xl px-4 text-sm ring-1 ring-[--glass-border] transition hover:bg-surface/70"
            >
              取消
            </button>
            <button
              type="button"
              onClick={onConfirm}
              className={cn(
                "h-9 rounded-xl px-4 text-sm font-medium text-white shadow-md transition hover:opacity-90",
                destructive ? "bg-destructive" : "bg-primary",
              )}
            >
              {confirmLabel}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
