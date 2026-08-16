/**
 * 輸入區：Enter 送出、Shift+Enter 換行、隨內容長高。
 *
 * **懸浮在對話區上方**（絕對定位），對話從它底下捲過去。整張卡片就是輸入框——
 * textarea 自己沒有邊框也沒有底色，focus 時亮的是整張卡片。
 *
 * 還沒有對話時它停在**畫面中央**，第一則訊息進來才滑到底部。空白畫面的主角是輸入框，
 * 有內容之後它才退位成工具。
 */
import { SendHorizontal, Sparkles } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/cn";
import { readiness } from "@/lib/readiness";
import { useSession } from "@/stores/session";
import { Blocker } from "./Blocker";

const MAX_HEIGHT = 200;

export function Composer() {
  const [text, setText] = useState("");
  const [multiline, setMultiline] = useState(false);
  const send = useSession((s) => s.send);
  const status = useSession((s) => s.status);
  const info = useSession((s) => s.info);
  const connected = useSession((s) => s.connected);
  const ready = readiness(info, connected);
  const blocked = ready.level === "blocked";
  // **不能只看 nodes 是不是空的。** 剛開啟一個既有對話時它也是空的（SSE 還沒補送
  // 完），那樣輸入框會先彈到中間、補送完再滑下來。session 摘要裡的事件數是立刻就
  // 知道的，用它擋掉那一次誤判。
  const centered = useSession(
    (s) =>
      s.conversation.nodes.length === 0 &&
      (s.sessions.find((one) => one.id === s.currentId)?.events ?? 0) === 0,
  );
  const box = useRef<HTMLTextAreaElement>(null);
  /** 單行時的 scrollHeight，開場量一次，之後拿來判斷有沒有換行。 */
  const singleLine = useRef(0);

  useEffect(() => {
    singleLine.current = box.current?.scrollHeight ?? 0;
  }, []);

  const submit = () => {
    const trimmed = text.trim();
    if (!trimmed || blocked) return;
    setText("");
    setMultiline(false);
    if (box.current) box.current.style.height = "auto";
    void send(trimmed);
  };

  const grow = (el: HTMLTextAreaElement) => {
    el.style.height = "auto";
    const wanted = el.scrollHeight;
    el.style.height = `${Math.min(wanted, MAX_HEIGHT)}px`;
    // 差一點點就當作還是單行——不同瀏覽器的 scrollHeight 會有次像素誤差。
    // 基準量不到（=0）時退成單行：寧可維持藥丸，也不要永遠是方角。
    setMultiline(singleLine.current > 0 && wanted > singleLine.current + 4);
  };

  return (
    <footer
      className={cn(
        // 外框不吃滑鼠事件，否則會擋掉底下對話區的捲動與點選。
        "pointer-events-none absolute inset-x-0 z-10 px-3 pb-3",
        // 位移靠 `top` 百分比 + `translateY` 兩個**都能補間**的屬性。
        // 用 `bottom-0` ⇄ `top-1/2` 會直接跳過去，因為那是換了定位基準，不是動畫。
        "transition-[top,transform] duration-500 ease-out",
        centered ? "top-1/2 -translate-y-1/2" : "top-full -translate-y-full",
      )}
    >
      <div className="pointer-events-auto mx-auto max-w-3xl">
        {/* 開場白跟置中的輸入框是同一個視覺單位，所以它住在這裡而不是對話區。 */}
        <div
          className={cn(
            "flex flex-col items-center gap-3 overflow-hidden transition-all duration-500 ease-out",
            centered ? "mb-6 max-h-40 opacity-100" : "mb-0 max-h-0 opacity-0",
          )}
        >
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-primary to-[hsl(var(--primary-2))] text-primary-foreground shadow-lg shadow-primary/25">
            <Sparkles size={26} strokeWidth={1.75} />
          </div>
          <p className="text-[15px] text-muted-foreground">今天想做什麼？</p>
        </div>

        {/* 卡片的玻璃底在鎖住時要收掉一點，讓「這裡現在不能打字」看得出來。 */}

        {/* 提示放在卡片**上方**——放下面會被擠出畫面，因為整個 footer 是貼著底緣的。 */}
        {ready.level !== "ok" ? (
          <Blocker ready={ready} className="mb-3" />
        ) : (
          status === "running" && (
            <p className="mb-2 text-center text-xs text-muted-foreground">
              agent 執行中——送出的訊息會排在下一輪。
            </p>
          )
        )}

        <div
          className={cn(
            "glass-float flex items-end gap-2 p-2 transition-all duration-200",
            !blocked && "focus-within:ring-2 focus-within:ring-[hsl(var(--ring))]/25",
            blocked && "opacity-60",
            // 單行時收成藥丸。多行之後圓角一定要收回來，否則長方形配半圓兩端會很怪。
            multiline ? "rounded-[--radius-float]" : "rounded-full",
          )}
        >
          <textarea
            ref={box}
            rows={1}
            value={text}
            disabled={blocked}
            placeholder={
              blocked
                ? "設定好之後才能開始對話"
                : "說點什麼…（Enter 送出、Shift+Enter 換行）"
            }
            onChange={(e) => {
              setText(e.target.value);
              grow(e.target);
            }}
            onKeyDown={(e) => {
              // ⚠️ **選字中的 Enter 是「確認這個字」，不是「送出」。**
              // 中文、日文、韓文都要先選字：打完注音按 Enter 是把候選字定下來，
              // 那一下不該把訊息送出去——不然每次打中文都會送出半句話。
              //
              // `isComposing` 是瀏覽器給的組字狀態。`keyCode === 229` 是舊 Safari／
              // 某些輸入法的退路：它們在組字期間不送真正的鍵碼，一律回 229。
              // WebView（桌面版）走的就是 Safari 那一套，所以兩個都要看。
              const composing = e.nativeEvent.isComposing || e.keyCode === 229;
              if (e.key === "Enter" && !e.shiftKey && !composing) {
                e.preventDefault();
                submit();
              }
            }}
            // 邊框與底色都交給外面那張卡片，這裡只負責文字。
            // 藥丸狀態下多給一點左邊距，文字才不會貼著圓弧。
            className={cn(
              "flex-1 resize-none bg-transparent py-2 text-sm outline-none transition-[padding] placeholder:text-muted-foreground",
              multiline ? "px-2.5" : "pl-4 pr-2.5",
              blocked && "cursor-not-allowed",
            )}
          />
          <button
            type="button"
            onClick={submit}
            disabled={!text.trim() || blocked}
            title={blocked ? ready.title : "送出"}
            className={cn(
              "flex h-10 w-10 shrink-0 items-center justify-center rounded-full transition",
              text.trim() && !blocked
                ? "bg-primary text-primary-foreground shadow-md shadow-[hsl(var(--primary))]/25 hover:-translate-y-0.5 hover:shadow-lg hover:shadow-[hsl(var(--primary))]/30"
                : "bg-muted/70 text-muted-foreground",
            )}
          >
            <SendHorizontal size={18} strokeWidth={1.75} />
          </button>
        </div>
      </div>
    </footer>
  );
}
