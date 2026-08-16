/**
 * 核可對話框。
 *
 * 它是 `ctx.approval` 這個接縫的**網頁那一半**——CLI 版問 y/n/a，這裡跳 dialog。
 * 工具管線、權限政策、agent 迴圈都不知道差別。
 */
import * as Dialog from "@radix-ui/react-dialog";
import { ShieldAlert } from "lucide-react";

import { useSession } from "@/stores/session";

export function ApprovalDialog() {
  const approvals = useSession((s) => s.approvals);
  const answer = useSession((s) => s.answer);
  const current = approvals[0];

  return (
    <Dialog.Root open={Boolean(current)}>
      <Dialog.Portal>
        {/* 遮罩是「壓暗背後的東西」，兩種主題都該是黑的——不跟著主題換。 */}
        <Dialog.Overlay className="fixed inset-0 bg-black/30 backdrop-blur-[2px]" />
        <Dialog.Content
          className="glass-float fixed left-1/2 top-1/2 z-50 w-[92vw] max-w-lg -translate-x-1/2 -translate-y-1/2 bg-card p-5"
          // 沒有回答就不該關掉——關了使用者就不知道 agent 在等什麼。
          onEscapeKeyDown={(e) => e.preventDefault()}
          onPointerDownOutside={(e) => e.preventDefault()}
        >
          {current && (
            <>
              <div className="mb-3 flex items-center gap-2">
                <ShieldAlert size={20} strokeWidth={1.75} className="text-warning" />
                <Dialog.Title className="text-[15px] font-semibold">
                  需要核可
                </Dialog.Title>
              </div>

              <Dialog.Description className="mb-3 text-sm text-muted-foreground">
                {current.reason ?? `agent 想執行 ${current.tool}`}
              </Dialog.Description>

              <div className="mb-4 rounded-md border border-[--glass-border] bg-muted/40 p-3">
                <div className="mb-1 font-mono text-xs font-semibold">{current.tool}</div>
                <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-muted-foreground">
                  {JSON.stringify(current.arguments, null, 2)}
                </pre>
              </div>

              <div className="flex flex-wrap items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => void answer(current.id, "deny")}
                  className="h-9 rounded-md border border-[hsl(var(--input))] px-4 text-sm hover:bg-accent"
                >
                  拒絕
                </button>
                {/*
                  中間選項的範圍要寫在按鈕上，不能只寫「一律放行」——使用者必須看得
                  出來自己授權的是「這個對話裡的這個工具」，不是全部。
                */}
                <button
                  type="button"
                  onClick={() => void answer(current.id, "always")}
                  className="h-9 rounded-md border border-[hsl(var(--input))] px-4 text-sm hover:bg-accent"
                >
                  本對話都放行 {current.tool}
                </button>
                <button
                  type="button"
                  onClick={() => void answer(current.id, "once")}
                  className="h-9 rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:opacity-90"
                >
                  這次放行
                </button>
              </div>

              {approvals.length > 1 && (
                <p className="mt-2 text-right text-xs text-muted-foreground">
                  還有 {approvals.length - 1} 個等待中
                </p>
              )}
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
