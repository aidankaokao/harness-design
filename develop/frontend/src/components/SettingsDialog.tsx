/**
 * 設定：左邊大項、右邊內容。
 *
 * **分界線是「這個值住在哪裡」。** 顯示名稱、外觀住在瀏覽器，改得動；工作區、模型、
 * 權限模式住在後端的啟動參數，改它們要動部署——所以那些是唯讀的，而且明講原因。給一
 * 個按了沒反應的開關比不給更糟。
 */
import * as Dialog from "@radix-ui/react-dialog";
import {
  Check,
  Cpu,
  Database,
  FolderTree,
  Monitor,
  Moon,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Sun,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";

import { cn } from "@/lib/cn";
import { GUEST, LOCAL_KEYS, initials, useProfile } from "@/stores/profile";
import { useSession } from "@/stores/session";
import { useUi } from "@/stores/ui";
import {
  PALETTES,
  useTheme,
  type Palette,
  type ThemePreference,
} from "@/stores/theme";
import { DataSourceSettings } from "./settings/DataSourceSettings";
import { LlmSettings } from "./settings/LlmSettings";
import { SkillSettings } from "./settings/SkillSettings";
import type { AppInfo } from "@/types/wire";

const TABS = [
  { id: "general", label: "一般", icon: SlidersHorizontal },
  { id: "llm", label: "LLM", icon: Cpu },
  { id: "skills", label: "技能", icon: Sparkles },
  { id: "data", label: "資料", icon: Database },
  { id: "workspace", label: "工作區", icon: FolderTree },
] as const;

type TabId = (typeof TABS)[number]["id"];

const THEMES: { value: ThemePreference; label: string; icon: typeof Sun }[] = [
  { value: "light", label: "淺色", icon: Sun },
  { value: "dark", label: "深色", icon: Moon },
  { value: "system", label: "跟隨系統", icon: Monitor },
];

export function SettingsDialog() {
  // 開不開、開在哪一頁都由 store 決定——助手要能直接把人帶到某一頁（見 stores/ui.ts）。
  const opened = useUi((s) => s.settings);
  const openSettings = useUi((s) => s.openSettings);
  const closeSettings = useUi((s) => s.closeSettings);
  const tab = opened ?? "general";
  const setTab = (next: TabId) => openSettings(next);
  const open = opened !== null;
  const onOpenChange = (next: boolean) => (next ? openSettings(tab) : closeSettings());
  const info = useSession((s) => s.info);

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/30 backdrop-blur-[2px]" />
        <Dialog.Content className="glass-float fixed left-1/2 top-1/2 z-50 flex h-[min(560px,88vh)] w-[92vw] max-w-3xl -translate-x-1/2 -translate-y-1/2 overflow-hidden bg-card p-0">
          <Dialog.Title className="sr-only">設定</Dialog.Title>
          <Dialog.Description className="sr-only">
            外觀、顯示名稱、LLM 路由、技能與工作區資訊。
          </Dialog.Description>

          {/* 左：大項 */}
          <nav className="flex w-40 shrink-0 flex-col gap-1 border-r border-[--glass-border] bg-surface/30 p-3 sm:w-48">
            <div className="section-label mb-1 px-2">設定</div>
            {TABS.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                onClick={() => setTab(id)}
                className={cn(
                  "flex h-9 items-center gap-2.5 rounded-xl px-3 text-sm transition",
                  tab === id
                    ? "bg-surface/85 font-medium text-primary shadow-sm ring-1 ring-[hsl(var(--primary))]/15"
                    : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
                )}
              >
                <Icon size={16} strokeWidth={1.75} className="shrink-0" />
                {label}
              </button>
            ))}
          </nav>

          {/* 右：內容。捲動只發生在這一欄，左邊的選單永遠在原位。 */}
          <div className="flex min-w-0 flex-1 flex-col">
            <div className="flex h-14 shrink-0 items-center justify-between px-5">
              <h2 className="text-[15px] font-semibold">
                {TABS.find((t) => t.id === tab)?.label}
              </h2>
              <Dialog.Close
                className="flex h-8 w-8 items-center justify-center rounded-xl text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
                title="關閉"
              >
                <X size={16} strokeWidth={1.75} />
              </Dialog.Close>
            </div>

            <div className="min-h-0 flex-1 overflow-auto px-5 pb-5">
              {tab === "general" && <General />}
              {tab === "llm" && <LlmSettings />}
              {tab === "skills" && <SkillSettings />}
              {tab === "data" && <DataSourceSettings />}
              {tab === "workspace" && <Workspace info={info} />}
            </div>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

// ── 一般 ────────────────────────────────────────────────────────────────

function General() {
  const preference = useTheme((s) => s.preference);
  const setPreference = useTheme((s) => s.setPreference);
  const name = useProfile((s) => s.name);
  const displayName = useProfile((s) => s.displayName);
  const setName = useProfile((s) => s.setName);
  const [draft, setDraft] = useState(name);

  const reset = () => {
    for (const key of LOCAL_KEYS) {
      try {
        localStorage.removeItem(key);
      } catch {
        /* 拿不到就算了 */
      }
    }
    // 重新載入最單純：主題、側邊欄寬度、名稱散在三個地方，逐一回捲容易漏。
    window.location.reload();
  };

  return (
    <>
      <Section title="你">
        <div className="flex items-center gap-3">
          <Avatar name={displayName} size="lg" />
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => setName(draft)}
            // 同 Composer：選字中的 Enter 是「確認這個字」，不是「確定」。
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                setName(draft);
              }
            }}
            placeholder={GUEST}
            maxLength={24}
            className="h-10 min-w-0 flex-1 rounded-xl bg-surface/60 px-3.5 text-sm outline-none ring-1 ring-[--glass-border] transition placeholder:text-muted-foreground focus:ring-2 focus:ring-[hsl(var(--ring))]/30"
          />
        </div>
        <Note>還沒有帳號機制，這個名稱只存在這台機器的瀏覽器，不會送到後端。</Note>
      </Section>

      <Section title="外觀">
        <div className="grid grid-cols-3 gap-2">
          {THEMES.map(({ value, label, icon: Icon }) => (
            <button
              key={value}
              type="button"
              onClick={() => setPreference(value)}
              className={cn(
                "flex flex-col items-center gap-1.5 rounded-xl px-2 py-3 text-xs transition",
                preference === value
                  ? "bg-primary/[0.12] font-medium text-primary ring-1 ring-[hsl(var(--primary))]/30"
                  : "bg-surface/50 text-muted-foreground ring-1 ring-[--glass-border] hover:bg-surface/80 hover:text-foreground",
              )}
            >
              <Icon size={18} strokeWidth={1.75} />
              {label}
            </button>
          ))}
        </div>
      </Section>

      <PaletteSection />

      <Section title="本機資料">
        <button
          type="button"
          onClick={reset}
          className="flex h-9 w-full items-center justify-center gap-2 rounded-xl text-xs text-muted-foreground ring-1 ring-[--glass-border] transition hover:bg-destructive/10 hover:text-destructive"
        >
          <RotateCcw size={14} strokeWidth={1.75} />
          重設這台機器上的偏好設定
        </button>
        <Note>清掉名稱、外觀與側邊欄寬度後重新載入。對話紀錄在後端，不受影響。</Note>
      </Section>
    </>
  );
}

/**
 * 色盤：點選只是**待選**，按儲存才生效。
 *
 * 跟上面的深淺色不一樣（那個是即時的），因為換色盤是整個畫面的顏色都動——按一下就
 * 全變會讓「我只是想看看」變成一次不小心的決定。圓形直接呈現色盤本身，不用文字。
 */
function PaletteSection() {
  const palette = useTheme((s) => s.palette);
  const setPalette = useTheme((s) => s.setPalette);
  const [pending, setPending] = useState<Palette>(palette);

  // 別的地方改了色盤（重設偏好設定）就跟上，免得待選值停在一個已經不存在的狀態。
  useEffect(() => setPending(palette), [palette]);

  const dirty = pending !== palette;

  return (
    <Section title="色盤">
      <div className="flex flex-wrap gap-2.5">
        {PALETTES.map((one) => (
          <button
            key={one}
            type="button"
            onClick={() => setPending(one)}
            aria-label={one}
            aria-pressed={pending === one}
            className={cn(
              "palette-swatch relative h-9 w-9 shrink-0 rounded-full transition",
              "ring-offset-2 ring-offset-[hsl(var(--card))] hover:scale-105",
              pending === one
                ? "ring-2 ring-[hsl(var(--foreground))]/60"
                : "ring-1 ring-[--glass-border]",
            )}
            data-palette={one}
          >
            {palette === one && (
              // 目前**生效中**的那個打勾；待選的只有外框。兩者要分得開，否則按下
              // 儲存之前使用者不知道自己動到了什麼。
              <Check
                size={14}
                strokeWidth={3}
                className="absolute inset-0 m-auto text-white drop-shadow"
              />
            )}
          </button>
        ))}
      </div>

      <div className="mt-3 flex items-center gap-2">
        <button
          type="button"
          onClick={() => setPalette(pending)}
          disabled={!dirty}
          className={cn(
            "h-9 rounded-xl px-4 text-xs font-medium transition",
            dirty
              ? "bg-primary text-primary-foreground shadow-md shadow-primary/25 hover:opacity-90"
              : "bg-muted/70 text-muted-foreground",
          )}
        >
          儲存
        </button>
        {dirty && (
          <button
            type="button"
            onClick={() => setPending(palette)}
            className="h-9 rounded-xl px-3 text-xs text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
          >
            取消
          </button>
        )}
        <Note className="!mt-0">{dirty ? "按儲存才會套用" : "深淺色兩種模式共用同一個色盤"}</Note>
      </div>
    </Section>
  );
}

// ── LLM ─────────────────────────────────────────────────────────────────
// 內容搬到 settings/LlmSettings.tsx——它有表單、測試連線與金鑰輸入，塞在這裡會讓
// 這個檔案變成「什麼都有」的那種檔案。

// ── 工作區 ──────────────────────────────────────────────────────────────

function Workspace({ info }: { info: AppInfo | null }) {
  if (!info) return <Loading />;
  return (
    <>
      <Section title="路徑">
        <div className="break-all rounded-xl bg-surface/50 p-3 font-mono text-xs ring-1 ring-[--glass-border]">
          {info.workspace}
        </div>
        <Note>
          所有檔案與指令都被關在這個目錄裡——<Code>ctx.world</Code> 的邊界。
        </Note>
      </Section>

      <Section title="權限模式">
        <div className="inline-flex items-center gap-2 rounded-xl bg-surface/50 px-3 py-2 text-xs ring-1 ring-[--glass-border]">
          <span className="font-mono font-semibold">{info.permission_mode}</span>
          <span className="text-muted-foreground">{PERMISSION[info.permission_mode]}</span>
        </div>
        <Note>
          由 <Code>HARNESS_PERMISSION</Code> 決定。「本對話都放行」的授權記在該對話的
          log 裡，不在這裡。
        </Note>
      </Section>

      <Section title="工具">
        <div className="flex flex-wrap gap-1.5">
          {info.tools.map((tool) => (
            <span
              key={tool}
              className="rounded-full bg-surface/60 px-2.5 py-1 font-mono text-xs ring-1 ring-[--glass-border]"
            >
              {tool}
            </span>
          ))}
        </div>
      </Section>
    </>
  );
}

const PERMISSION: Record<string, string> = {
  ask: "改動前先問",
  allow: "全部放行",
  "read-only": "拒絕所有改動",
};

// ── 小零件 ──────────────────────────────────────────────────────────────

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mb-6">
      <h3 className="section-label mb-2">{title}</h3>
      {children}
    </section>
  );
}

function Note({
  className,
  children,
}: {
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <p className={cn("mt-2 text-xs leading-relaxed text-muted-foreground", className)}>
      {children}
    </p>
  );
}

function Code({ children }: { children: React.ReactNode }) {
  return (
    <code className="rounded bg-surface/70 px-1 py-0.5 font-mono text-[11px]">
      {children}
    </code>
  );
}

function Loading() {
  return <p className="text-xs text-muted-foreground">載入中…</p>;
}

/** 訪客頭像：漸層底 + 名字第一個字。有帳號之後這裡才會換成真的圖片。 */
export function Avatar({ name, size = "sm" }: { name: string; size?: "sm" | "lg" }) {
  return (
    <span
      className={cn(
        "flex shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-primary to-[hsl(var(--primary-2))] font-semibold text-primary-foreground shadow-sm shadow-primary/25",
        size === "lg" ? "h-10 w-10 text-sm" : "h-7 w-7 text-xs",
      )}
    >
      {initials(name)}
    </span>
  );
}
