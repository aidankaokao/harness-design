/**
 * 助手：右下角的小夥伴。
 *
 * **它做三件事，一個模型都沒用到**（理由見 `lib/assistant.ts`）：
 *
 * 1. 跑起來的時候，說出**它現在在做什麼**（正在查資料庫、正在讀檔案…）
 * 2. 有該處理的狀況時，主動冒出來，而且附一顆**按了就到得了**的按鈕
 * 3. 點開來可以搜尋說明
 *
 * ## ⚠️ 兩個「不要惹人厭」的規則
 *
 * **不要一直說話。** 提醒只在「有 blocked 等級的狀況」時自動展開一次；使用者關掉之後
 * 這一輪就不再自己跳出來。一個每次都要手動關掉的東西，第三次就會被討厭。
 *
 * **不要蓋住輸入框。** 它浮在右下角、輸入框上方，而且沒展開時只有一顆藥丸的高度。
 */
import {
  HelpCircle,
  Loader2,
  MessageCircleQuestion,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import {
  HELP,
  activity,
  hints,
  search,
  type Destination,
  type Hint,
} from "@/lib/assistant";
import { cn } from "@/lib/cn";
import { api } from "@/lib/api";
import { useDev } from "@/stores/dev";
import { useSession } from "@/stores/session";
import type { AssistantReply, DataSourceInfo, SkillInfo } from "@/types/wire";

const LEVEL_STYLE: Record<string, string> = {
  blocked: "bg-destructive/[0.08] ring-[hsl(var(--destructive))]/25",
  warning: "bg-warning/[0.1] ring-[hsl(var(--warning))]/25",
  info: "bg-surface/60 ring-[--glass-border]",
};

export function Assistant({ onGo }: { onGo: (to: Destination) => void }) {
  const info = useSession((s) => s.info);
  const conversation = useSession((s) => s.conversation);
  const isDefaultPassword = useDev((s) => s.isDefaultPassword);

  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [query, setQuery] = useState("");
  const [answer, setAnswer] = useState<AssistantReply | null>(null);
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);
  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [sources, setSources] = useState<DataSourceInfo[]>([]);
  const box = useRef<HTMLInputElement>(null);

  useEffect(() => {
    void api.skills().then(setSkills).catch(() => undefined);
    void api.datasources().then(setSources).catch(() => undefined);
  }, [info]);

  const list = useMemo(
    () => hints(info, skills, sources, isDefaultPassword()),
    [info, skills, sources, isDefaultPassword],
  );
  const blocking = list.find((one) => one.level === "blocked");
  const now = activity(conversation);

  // 有東西擋住的時候自己開一次。**關掉之後就不再自己跳**——直到那個狀況變了。
  useEffect(() => {
    if (blocking && !dismissed) setOpen(true);
  }, [blocking, dismissed]);
  useEffect(() => {
    setDismissed(false);
  }, [blocking?.id]);

  useEffect(() => {
    if (open) box.current?.focus();
  }, [open]);

  // 改了問題就把上一個答案收掉——留著會讓人以為那是新問題的答案。
  useEffect(() => {
    setAnswer(null);
    setAskError(null);
  }, [query]);

  const ask = async () => {
    setAsking(true);
    setAskError(null);
    try {
      setAnswer(await api.askAssistant(query, HELP));
    } catch (e) {
      setAskError(e instanceof Error ? e.message : String(e));
    } finally {
      setAsking(false);
    }
  };

  const found = search(query);
  // ⚠️ **確定性的先來。** 說明裡有答案就不要問模型——那一份是對的，而且是免費的。
  // 模型只在「找不到」而且有路由的時候才上場。
  const canAsk = Boolean(info?.routes.some((route) => route.active)) && query.trim().length > 0;

  return (
    <div className="pointer-events-none absolute bottom-24 right-4 z-20 flex w-[min(23rem,calc(100vw-2rem))] flex-col items-end gap-2">
      {open && (
        <div className="glass-float pointer-events-auto flex max-h-[min(30rem,60vh)] w-full flex-col overflow-hidden">
          <div className="flex h-11 shrink-0 items-center gap-2 border-b border-[--glass-border] px-3.5">
            <Sparkles size={15} strokeWidth={1.75} className="text-primary" />
            <span className="flex-1 text-sm font-medium">助手</span>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                setDismissed(true);
              }}
              title="關閉"
              className="flex h-7 w-7 items-center justify-center rounded-full text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
            >
              <X size={14} strokeWidth={2} />
            </button>
          </div>

          <div className="min-h-0 flex-1 overflow-auto p-3">
            {list.length > 0 && (
              <div className="mb-3 grid gap-2">
                {list.map((hint) => (
                  <HintCard key={hint.id} hint={hint} onGo={onGo} />
                ))}
              </div>
            )}

            <label className="mb-2 flex h-9 items-center gap-2 rounded-xl bg-surface/60 px-3 ring-1 ring-[--glass-border] focus-within:ring-2 focus-within:ring-[hsl(var(--ring))]/30">
              <Search size={14} strokeWidth={1.75} className="shrink-0 text-muted-foreground" />
              <input
                ref={box}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="想知道什麼？例如「怎麼刪除對話」"
                className="w-full min-w-0 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
              />
            </label>

            {found.length === 0 ? (
              <div className="px-1 py-2">
                {answer ? (
                  <div className="rounded-xl bg-surface/60 px-3 py-2.5 text-xs leading-relaxed ring-1 ring-[--glass-border]">
                    {answer.text}
                    <div className="mt-1.5 text-[11px] text-muted-foreground">
                      由 {answer.model} 回答——說明裡沒有這一題，所以這是模型講的
                    </div>
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    說明裡沒有這一題。
                    {canAsk ? "可以問問看助手。" : "設定好 LLM 之後就能直接問助手。"}
                  </p>
                )}
                {canAsk && (
                  <button
                    type="button"
                    onClick={() => void ask()}
                    disabled={asking}
                    className="mt-2 flex h-8 items-center gap-1.5 rounded-xl bg-primary px-3 text-xs font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-60"
                  >
                    {asking ? (
                      <Loader2 size={13} className="animate-spin" />
                    ) : (
                      <Sparkles size={13} strokeWidth={1.75} />
                    )}
                    {asking ? "問問看…" : answer ? "再問一次" : "問助手"}
                  </button>
                )}
                {askError && <p className="mt-1.5 text-xs text-destructive">{askError}</p>}
              </div>
            ) : (
              <div className="grid gap-1">
                {found.map((entry) => (
                  <details key={entry.question} className="group rounded-xl px-2.5 py-2 hover:bg-surface/50">
                    <summary className="flex cursor-pointer list-none items-center gap-2 text-sm">
                      <MessageCircleQuestion
                        size={14}
                        strokeWidth={1.75}
                        className="shrink-0 text-muted-foreground"
                      />
                      {entry.question}
                    </summary>
                    <p className="mt-1.5 pl-6 text-xs leading-relaxed text-muted-foreground">
                      {entry.answer}
                    </p>
                    {entry.to && (
                      <button
                        type="button"
                        onClick={() => entry.to && onGo(entry.to)}
                        className="ml-6 mt-1.5 text-xs text-primary hover:underline"
                      >
                        直接帶我去 →
                      </button>
                    )}
                  </details>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* 沒展開時只有一顆藥丸；跑起來的時候它就是進度條上的那句話。 */}
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title="助手"
        className={cn(
          "glass-float pointer-events-auto flex h-9 max-w-full items-center gap-2 rounded-[18px] px-3.5 text-sm transition hover:shadow-lg",
          blocking && !open ? "text-destructive" : "text-muted-foreground hover:text-foreground",
        )}
      >
        {now.running ? (
          <Sparkles size={15} strokeWidth={1.75} className="shrink-0 animate-pulse text-primary" />
        ) : (
          <HelpCircle size={15} strokeWidth={1.75} className="shrink-0" />
        )}
        <span className="truncate">
          {now.running ? now.text : blocking ? blocking.title : "助手"}
        </span>
        {!now.running && list.length > 0 && !open && (
          <span className="shrink-0 rounded-full bg-primary/15 px-1.5 text-[11px] text-primary">
            {list.length}
          </span>
        )}
      </button>
    </div>
  );
}

function HintCard({ hint, onGo }: { hint: Hint; onGo: (to: Destination) => void }) {
  return (
    <div className={cn("rounded-xl px-3 py-2.5 text-xs leading-relaxed ring-1", LEVEL_STYLE[hint.level])}>
      <div className="font-medium">{hint.title}</div>
      <div className="mt-0.5 text-muted-foreground">{hint.detail}</div>
      {hint.action && hint.to && (
        <button
          type="button"
          onClick={() => hint.to && onGo(hint.to)}
          className="mt-1.5 text-primary hover:underline"
        >
          {hint.action} →
        </button>
      )}
    </div>
  );
}
