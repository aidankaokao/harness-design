/**
 * 解鎖：雙擊側邊欄標題之後跳出來的小對話框。
 *
 * **密碼錯了不說「是哪裡錯」**，也不鎖定次數——因為它本來就不是安全機制（見
 * `stores/dev.ts`），假裝嚴格只會讓自己人多按幾次。
 */
import * as Dialog from "@radix-ui/react-dialog";
import { FlaskConical } from "lucide-react";
import { useEffect, useState } from "react";

import { useDev } from "@/stores/dev";

export function UnlockDialog() {
  const asking = useDev((s) => s.asking);
  const cancelAsk = useDev((s) => s.cancelAsk);
  const unlock = useDev((s) => s.unlock);
  const error = useDev((s) => s.error);
  const [password, setPassword] = useState("");

  useEffect(() => {
    if (asking) setPassword("");
  }, [asking]);

  return (
    <Dialog.Root open={asking} onOpenChange={(open) => !open && cancelAsk()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/30 backdrop-blur-[2px]" />
        <Dialog.Content className="glass-float fixed left-1/2 top-1/2 z-50 w-[92vw] max-w-xs -translate-x-1/2 -translate-y-1/2 bg-card p-5">
          <Dialog.Title className="flex items-center gap-2 text-sm font-semibold">
            <FlaskConical size={16} strokeWidth={1.75} className="text-primary" />
            開發者模式
          </Dialog.Title>
          <Dialog.Description className="mt-1 text-xs text-muted-foreground">
            輸入密碼以顯示開發者才看得到的頁面。
          </Dialog.Description>

          <form
            onSubmit={(event) => {
              event.preventDefault();
              unlock(password);
            }}
            className="mt-3 grid gap-2"
          >
            {/* autoFocus：這個對話框只有一個輸入框，游標放別的地方都是多按一下。 */}
            <input
              autoFocus
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="h-9 rounded-xl border border-[--glass-border] bg-surface/60 px-3 text-sm outline-none transition focus:ring-2 focus:ring-[hsl(var(--primary))]/30"
            />
            {error && <p className="text-xs text-destructive">{error}</p>}
            <div className="mt-1 flex justify-end gap-2">
              <button
                type="button"
                onClick={cancelAsk}
                className="h-9 rounded-xl px-3.5 text-sm text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
              >
                取消
              </button>
              <button
                type="submit"
                className="h-9 rounded-xl bg-primary px-4 text-sm font-medium text-primary-foreground transition hover:opacity-90"
              >
                解鎖
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
