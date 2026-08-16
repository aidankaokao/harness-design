/**
 * 開發者設定：改密碼、關閉模式。
 *
 * **開頭就講清楚它不是安全機制。** 一個問密碼的畫面會自動讓人以為背後有存取控制；
 * 沒有講明的話，之後真的有人拿它當防線。
 */
import { Lock, ShieldAlert } from "lucide-react";
import { useState } from "react";

import { DEFAULT_PASSWORD, useDev } from "@/stores/dev";
import { DevSection } from "../DevPanel";

export function DevSettingsPage() {
  const changePassword = useDev((s) => s.changePassword);
  const isDefault = useDev((s) => s.isDefaultPassword)();
  const lock = useDev((s) => s.lock);

  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (next !== again) {
      setMessage({ ok: false, text: "兩次輸入的新密碼不一樣" });
      return;
    }
    if (!next.trim()) {
      setMessage({ ok: false, text: "新密碼不能是空的" });
      return;
    }
    if (!changePassword(current, next)) {
      setMessage({ ok: false, text: "目前的密碼不對" });
      return;
    }
    setCurrent("");
    setNext("");
    setAgain("");
    setMessage({ ok: true, text: "改好了。下一次解鎖用新的。" });
  };

  return (
    <>
      <div className="glass-card mb-6 flex items-start gap-3 px-4 py-3">
        <ShieldAlert size={18} strokeWidth={1.75} className="mt-0.5 shrink-0 text-amber-600" />
        <div className="text-sm">
          <p className="font-medium">這是一道門，不是一道牆。</p>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            密碼存在這台機器的瀏覽器裡、由前端自己比對——開 devtools 就看得到也改得掉。
            它擋的是誤觸與「不小心讓客戶看到開發中的東西」，<strong>不是未授權存取</strong>。
            真正的存取控制要做在後端，而目前整個 <code>/api</code> 本來就沒有身分驗證。
          </p>
        </div>
      </div>

      <DevSection title="密碼">
        {isDefault && (
          <p className="mb-3 text-xs text-muted-foreground">
            目前還是預設密碼 <code>{DEFAULT_PASSWORD}</code>。
          </p>
        )}
        <form onSubmit={submit} className="grid max-w-sm gap-2.5">
          <Field label="目前的密碼" value={current} onChange={setCurrent} />
          <Field label="新密碼" value={next} onChange={setNext} />
          <Field label="再輸入一次" value={again} onChange={setAgain} />
          <button
            type="submit"
            className="mt-1 h-9 rounded-xl bg-primary px-4 text-sm font-medium text-primary-foreground transition hover:opacity-90"
          >
            更新密碼
          </button>
          {message && (
            <p
              className={
                message.ok ? "text-xs text-primary" : "text-xs text-destructive"
              }
            >
              {message.text}
            </p>
          )}
        </form>
      </DevSection>

      <DevSection title="關閉">
        <button
          type="button"
          onClick={lock}
          className="flex h-9 items-center gap-2 rounded-xl px-3.5 text-sm text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
        >
          <Lock size={15} strokeWidth={1.75} />
          關閉開發者模式
        </button>
        <p className="mt-2 text-xs text-muted-foreground">
          橢圓與泡泡會消失。要再打開，雙擊側邊欄最上方的 <strong>harness</strong>。
        </p>
      </DevSection>
    </>
  );
}

function Field({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="grid gap-1">
      <span className="text-xs text-muted-foreground">{label}</span>
      <input
        type="password"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-9 rounded-xl border border-[--glass-border] bg-surface/60 px-3 text-sm outline-none transition focus:ring-2 focus:ring-[hsl(var(--primary))]/30"
      />
    </label>
  );
}
