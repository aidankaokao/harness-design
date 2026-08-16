/**
 * 工具卡片。
 *
 * **依 `view.card` 分派，不依工具名稱。** 這是整個呈現設計的重點：後端加一個用既有
 * 卡片的新工具，這個檔案一行都不用改。UI 只認識六種卡片，不認識 N 個工具。
 *
 * 六種卡片各有自己的色相。一輪任務會刷出二十幾張卡，全部同色就只是一份清單；上了色
 * 才掃得出「這裡讀檔、這裡跑指令、這裡改了東西」。
 */
import {
  AlertCircle,
  Check,
  ChevronRight,
  FileDiff,
  FileText,
  Globe,
  Search,
  Terminal,
  Wrench,
} from "lucide-react";
import { useState } from "react";

import { cn } from "@/lib/cn";
import type { ToolNode } from "@/lib/conversation";
import type { ToolResultView } from "@/types/wire";

/**
 * 每種卡片的圖示與色相。
 *
 * 這裡用 Tailwind 的固定色階（500）而不是主題變數——它們是**語意色**（哪一類動作），
 * 不是介面表面色；500 這一階在深淺兩種底色上都讀得出來。
 */
const CARDS = {
  terminal: { icon: Terminal, tint: "text-emerald-500", wash: "bg-emerald-500/[0.12]" },
  diff: { icon: FileDiff, tint: "text-amber-500", wash: "bg-amber-500/[0.12]" },
  read: { icon: FileText, tint: "text-sky-500", wash: "bg-sky-500/[0.12]" },
  search: { icon: Search, tint: "text-violet-500", wash: "bg-violet-500/[0.12]" },
  web: { icon: Globe, tint: "text-cyan-500", wash: "bg-cyan-500/[0.12]" },
  generic: { icon: Wrench, tint: "text-muted-foreground", wash: "bg-muted/60" },
} as const;

export function ToolCard({ node, className }: { node: ToolNode; className?: string }) {
  const [open, setOpen] = useState(false);
  const card = (node.resultView?.card ??
    node.callView?.card ??
    "generic") as keyof typeof CARDS;
  const { icon: Icon, tint, wash } = CARDS[card] ?? CARDS.generic;

  return (
    <div
      className={cn(
        "glass-card overflow-hidden text-sm transition duration-200",
        "hover:-translate-y-px hover:shadow-[0_10px_28px_-10px_rgba(15,23,42,0.35)]",
        node.isError && "ring-1 ring-[hsl(var(--destructive))]/35",
        className,
      )}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-3 px-3 py-2.5 text-left transition hover:bg-surface/40"
      >
        <span
          className={cn(
            "relative flex h-8 w-8 shrink-0 items-center justify-center rounded-xl",
            node.isError ? "bg-destructive/[0.12] text-destructive" : cn(wash, tint),
          )}
        >
          {/* 執行中：底色自己呼吸，比換成 spinner 更不吵。
              **不要用 animate-ping**——它會放大到兩倍，被卡片的 overflow-hidden 切掉半邊。 */}
          {!node.done && (
            <span className={cn("absolute inset-0 animate-pulse rounded-xl", wash)} />
          )}
          <Icon size={16} strokeWidth={1.75} className="relative" />
        </span>

        <span className="min-w-0 flex-1 truncate font-medium">{title(node)}</span>
        <Status node={node} />
        <ChevronRight
          size={16}
          strokeWidth={1.75}
          className={cn(
            "shrink-0 text-muted-foreground transition-transform duration-200",
            open && "rotate-90",
          )}
        />
      </button>

      {/* grid-rows 0fr→1fr：純 CSS 的高度動畫，不必量元素高度。 */}
      <div
        className={cn(
          "grid transition-all duration-300 ease-out",
          open ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0",
        )}
      >
        <div className="overflow-hidden">
          <div className="border-t border-[--glass-border] px-3 py-3">
            <Body node={node} />
          </div>
        </div>
      </div>
    </div>
  );
}

function title(node: ToolNode): string {
  const view = node.callView ?? node.resultView;
  if (view && "title" in view && view.title) return view.title;
  return node.name;
}

// ── 狀態藥丸 ────────────────────────────────────────────────────────────

function Status({ node }: { node: ToolNode }) {
  if (!node.done) {
    return (
      <Badge className="bg-primary/[0.12] text-primary">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-primary" />
        執行中
      </Badge>
    );
  }
  if (node.isError) {
    return (
      <Badge className="bg-destructive/[0.12] text-destructive">
        <AlertCircle size={12} strokeWidth={2} />
        失敗
      </Badge>
    );
  }

  const view = node.resultView;
  // 指令跑完但回傳非 0：**不是失敗，但也不是「完成」**。給它自己的顏色，別讓一個綠色
  // 勾勾把「測試沒過」說成成功了。
  if (view?.card === "terminal" && view.exit_code !== 0 && view.exit_code !== null) {
    // 用 --warning 而不是 amber-500：這是**文字**，兩種主題都要夠對比，而 token 深淺
    // 各調過一次。圖示可以用固定色階（裝飾性），文字不行。
    return <Badge className="bg-warning/[0.15] text-warning">exit {view.exit_code}</Badge>;
  }

  return (
    <Badge className="bg-success/[0.12] text-success">
      <Check size={12} strokeWidth={2.5} />
      {summary(view)}
    </Badge>
  );
}

function Badge({
  className,
  children,
}: {
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium",
        className,
      )}
    >
      {children}
    </span>
  );
}

function summary(view: ToolResultView | null): string {
  if (!view) return "完成";
  switch (view.card) {
    case "diff":
      return `${view.diffs.length} 個檔案`;
    case "read":
      return `${view.lines.length} / ${view.total_lines} 行`;
    case "search":
      return `${view.total} 筆${view.truncated ? "（已截斷）" : ""}`;
    case "web":
      return view.status_code ? `HTTP ${view.status_code}` : "完成";
    default:
      return "完成";
  }
}

// ── 展開後的內容 ────────────────────────────────────────────────────────

function Body({ node }: { node: ToolNode }) {
  const view = node.resultView;
  if (!view) return <Pre text={node.fallback || "執行中…"} />;

  switch (view.card) {
    case "terminal":
      return <TerminalOut text={view.output || "（沒有輸出）"} />;

    case "diff":
      return (
        <div className="space-y-3">
          {view.diffs.map((d) => (
            <div key={d.path}>
              <div className="mb-1.5 font-mono text-xs text-muted-foreground">
                {d.path}
              </div>
              <div className="overflow-hidden rounded-xl ring-1 ring-[--glass-border]">
                {d.old_text !== null && d.old_text !== "" && (
                  <Line sign="−" text={d.old_text} tone="removed" />
                )}
                <Line sign="+" text={d.new_text} tone="added" />
              </div>
            </div>
          ))}
        </div>
      );

    case "read":
      return (
        <div className="overflow-x-auto rounded-xl bg-surface/60 ring-1 ring-[--glass-border]">
          <table className="w-full font-mono text-xs">
            <tbody>
              {view.lines.map((line) => (
                <tr key={line.number}>
                  <td className="w-px select-none border-r border-[--glass-border] px-2.5 py-0.5 text-right text-muted-foreground">
                    {line.number}
                  </td>
                  <td className="whitespace-pre px-3 py-0.5">{line.text}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );

    case "search":
    case "web":
    case "generic":
    default:
      // UI 沒有專屬呈現時退回原始結果文字——不會壞，只是比較樸素。
      return <Pre text={node.fallback || "（沒有內容）"} />;
  }
}

/**
 * 終端機輸出永遠是深色底——**深淺兩種主題都一樣**。這不是漏了主題化：終端機本來就長
 * 這樣，跟著介面變成白底反而認不出那是一段指令輸出。
 */
function TerminalOut({ text }: { text: string }) {
  return (
    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-[hsl(222_47%_10%)] p-3 font-mono text-xs leading-relaxed text-[hsl(213_31%_88%)] ring-1 ring-black/40">
      {text}
    </pre>
  );
}

function Pre({ text }: { text: string }) {
  return (
    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-surface/60 p-3 font-mono text-xs leading-relaxed ring-1 ring-[--glass-border]">
      {text}
    </pre>
  );
}

function Line({
  sign,
  text,
  tone,
}: {
  sign: string;
  text: string;
  tone: "added" | "removed";
}) {
  return (
    <div
      className={cn(
        "flex gap-2.5 px-3 py-1.5 font-mono text-xs",
        tone === "added"
          ? "bg-success/10 text-success"
          : "bg-destructive/10 text-destructive",
      )}
    >
      <span className="select-none font-semibold">{sign}</span>
      <span className="whitespace-pre-wrap break-words text-foreground/85">{text}</span>
    </div>
  );
}
