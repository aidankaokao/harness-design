/**
 * 對話區：使用者訊息、agent 回覆（含串流游標）、工具卡片。
 *
 * 三種節點三種形狀，**不靠顏色分辨說話的人**：使用者是靠右的漸層氣泡、agent 是靠左
 * 帶頭像的純文字、系統性的事（授權、turn 異常結束）是置中的小藥丸。形狀不同，掃過去
 * 就分得出來，不必讀字。
 *
 * ## 過程收進一張卡片
 *
 * 做事的過程（中間敘述、每一次工具、每一次技能載入）包在一張大折疊卡裡：**跑的時候
 * 展開**讓人看得到進度，**跑完自動收起**只留下答案。要回看再點開。
 *
 * 沒有工具呼叫的 turn 不產生卡片——把一句話包進折疊卡只是多一次點擊。
 */
import {
  AlertCircle,
  ChevronDown,
  FoldVertical,
  Info,
  Loader2,
  ShieldCheck,
  Sparkles,
  Wrench,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/cn";
import { groupNodes, type Node, type ProcessBlock } from "@/lib/conversation";
import { useSession } from "@/stores/session";
import { ToolCard } from "./cards/ToolCard";

export function Conversation() {
  const nodes = useSession((s) => s.conversation.nodes);
  const turn = useSession((s) => s.conversation.turn);
  const running = useSession((s) => s.conversation.running);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [nodes]);

  // 空狀態不畫在這裡——輸入框這時停在畫面中央，開場白跟著它走（見 Composer）。
  if (nodes.length === 0) return null;

  const blocks = groupNodes(nodes, turn, running);

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-5 pt-2">
      {blocks.map((block) =>
        block.kind === "process" ? (
          <Process key={block.key} block={block} />
        ) : (
          <Bubble key={block.node.key} node={block.node} />
        ),
      )}
      {/* 這塊留白的高度就是懸浮輸入框的高度。捲到底時最後一則訊息才不會躲在它底下
          ——`scrollIntoView` 對齊的是這個 sentinel 的下緣，不是容器的 padding。 */}
      <div ref={bottom} className="h-28 shrink-0" />
    </div>
  );
}

/** 每個節點掛載時淡入上浮一次。節點有 key，所以重新算不會重播動畫。 */
const ENTER = "animate-in fade-in slide-in-from-bottom-2 duration-300 ease-out";

/**
 * 一次執行的過程。
 *
 * ⚠️ **跑完自動收起，但使用者碰過就不再自動動它。** 沒有這個判斷的話，人在中途點開來
 * 看，turn 一結束畫面就在他眼前闔上——那比一直開著更煩。
 */
function Process({ block }: { block: ProcessBlock }) {
  const [open, setOpen] = useState(block.running);
  const [touched, setTouched] = useState(false);

  useEffect(() => {
    if (!touched) setOpen(block.running);
  }, [block.running, touched]);

  const summary = block.running
    ? "執行中…"
    : [
        `${block.tools} 次工具呼叫`,
        block.skills.length ? `技能 ${block.skills.join("、")}` : "",
      ]
        .filter(Boolean)
        .join(" · ");

  return (
    <div className={cn("glass-card overflow-hidden", ENTER)}>
      <button
        type="button"
        onClick={() => {
          setTouched(true);
          setOpen((was) => !was);
        }}
        className="flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left text-xs text-muted-foreground transition hover:bg-surface/40 hover:text-foreground"
      >
        {block.running ? (
          <Loader2 size={14} className="shrink-0 animate-spin text-primary" />
        ) : (
          <Wrench size={14} strokeWidth={1.75} className="shrink-0" />
        )}
        <span className="min-w-0 flex-1 truncate">{summary}</span>
        <ChevronDown
          size={14}
          strokeWidth={1.75}
          className={cn("shrink-0 transition-transform", open && "rotate-180")}
        />
      </button>
      {open && (
        <div className="flex flex-col gap-3 border-t border-[--glass-border] bg-surface/20 px-3.5 py-3">
          {block.nodes.map((node) => (
            <Bubble key={node.key} node={node} inProcess />
          ))}
        </div>
      )}
    </div>
  );
}

function Bubble({ node, inProcess = false }: { node: Node; inProcess?: boolean }) {
  switch (node.kind) {
    case "user":
      // 壓縮摘要是一整段交接文字，用 Pill 會變成畫面頂端的一面文字牆。
      if (node.source === "compaction") return <Compacted node={node} />;
      // 注入的 context 與工具結果不是使用者說的話，降級成置中的細字。
      return node.source === "user" ? (
        <div className={cn("flex justify-end", ENTER)}>
          <div className="max-w-[85%] rounded-2xl rounded-br-md bg-gradient-to-br from-primary to-[hsl(var(--primary-2))] px-4 py-2.5 text-sm leading-relaxed text-primary-foreground shadow-lg shadow-primary/20">
            {node.text}
          </div>
        </div>
      ) : node.text ? (
        <Pill icon={Info} className={ENTER}>
          {node.text}
        </Pill>
      ) : null;

    case "assistant":
      // 過程裡的 assistant 文字是**旁白**不是答案：拿掉頭像、字級降一階、顏色調淡。
      // 卡片收起來之後留在畫面上的那一段，才是「模型回答了什麼」。
      if (inProcess) {
        return (
          <div className="min-w-0 whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground">
            {node.text}
            {node.streaming && (
              <span className="ml-1 inline-block h-3 w-[2px] animate-pulse rounded-full bg-primary align-middle" />
            )}
          </div>
        );
      }
      return (
        <div className={cn("flex gap-3", ENTER)}>
          <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-primary to-[hsl(var(--primary-2))] text-primary-foreground shadow-sm shadow-primary/25">
            <Sparkles size={14} strokeWidth={2} />
          </div>
          <div className="min-w-0 flex-1 whitespace-pre-wrap pt-0.5 text-sm leading-relaxed">
            {node.text}
            {node.streaming && (
              <span className="ml-1 inline-block h-3.5 w-[3px] animate-pulse rounded-full bg-primary align-middle" />
            )}
          </div>
        </div>
      );

    case "tool":
      return <ToolCard node={node} className={ENTER} />;

    case "notice":
      return (
        <Pill icon={ShieldCheck} className={ENTER}>
          {node.text}
        </Pill>
      );

    case "turn-end":
      return (
        <Pill
          icon={AlertCircle}
          className={cn(
            ENTER,
            node.reason !== "aborted" &&
              "text-destructive ring-[hsl(var(--destructive))]/30",
          )}
        >
          {node.reason === "aborted" ? "已取消" : `turn 結束：${node.reason}`}
          {node.error ? ` — ${node.error}` : ""}
        </Pill>
      );
  }
}

/** 置中的小藥丸：不是任何人「說的話」的事都長這樣。 */
/** 壓縮摘要：預設收起來，因為它是**歷史的替身**，不是對話的內容。
 *
 * 展開得開，因為使用者會想確認「模型現在到底記得什麼」——尤其在它答錯的時候。
 * 原文沒有消失（log 是 append-only），但那要匯出才看得到，這裡至少要看得到摘要。 */
function Compacted({ node }: { node: Extract<Node, { kind: "user" }> }) {
  const [open, setOpen] = useState(false);
  const turns = Number(node.meta?.turns ?? 0);

  return (
    <div className={cn("flex flex-col items-center gap-2", ENTER)}>
      <button
        type="button"
        onClick={() => setOpen((was) => !was)}
        className="flex max-w-[90%] items-center gap-2 rounded-full bg-surface/50 px-3.5 py-1.5 text-xs text-muted-foreground ring-1 ring-[--glass-border] transition hover:bg-surface/80 hover:text-foreground"
      >
        <FoldVertical size={13} strokeWidth={1.75} className="shrink-0" />
        <span>{turns > 0 ? `前 ${turns} 輪已壓縮成摘要` : "前面的對話已壓縮成摘要"}</span>
        <ChevronDown
          size={13}
          strokeWidth={1.75}
          className={cn("shrink-0 transition-transform", open && "rotate-180")}
        />
      </button>
      {open && (
        <div className="w-full whitespace-pre-wrap rounded-2xl bg-surface/40 px-4 py-3 text-xs leading-relaxed text-muted-foreground ring-1 ring-[--glass-border]">
          {node.text}
        </div>
      )}
    </div>
  );
}

function Pill({
  icon: Icon,
  className,
  children,
}: {
  icon: typeof Info;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div className={cn("flex justify-center", className)}>
      <div className="flex max-w-[90%] items-center gap-2 rounded-full bg-surface/50 px-3.5 py-1.5 text-xs text-muted-foreground ring-1 ring-[--glass-border]">
        <Icon size={13} strokeWidth={1.75} className="shrink-0" />
        <span className="truncate">{children}</span>
      </div>
    </div>
  );
}
