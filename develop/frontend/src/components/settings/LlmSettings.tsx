/**
 * LLM 路由設定：註冊、測試、切換、刪除。
 *
 * **金鑰只往一個方向走。** 表單裡的輸入框永遠是空的——後端不會把值送回來，所以「留白
 * 代表沿用」是唯一可能的語意，而不是我們選的。畫面上只看得到「已設定 / 未設定」。
 */
import {
  Check,
  Loader2,
  Plug,
  Plus,
  Trash2,
  AlertTriangle,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useSession } from "@/stores/session";
import type {
  CredentialKind,
  ProbeResponse,
  RouteInfo,
  RoutePreset,
} from "@/types/wire";

type Draft = {
  name: string;
  base_url: string;
  model: string;
  kind: CredentialKind;
  envName: string;
  /** 只在使用者這次真的輸入時才有值。**不會被後端回填。** */
  secret: string;
  parallel_tool_calls: boolean;
  structured_output: boolean;
  reasoning_effort: boolean;
  vision: boolean;
  context_window: string;
};

const BLANK: Draft = {
  name: "",
  base_url: "",
  model: "",
  kind: "none",
  envName: "",
  secret: "",
  parallel_tool_calls: false,
  structured_output: false,
  reasoning_effort: false,
  vision: false,
  context_window: "",
};

export function LlmSettings() {
  const [routes, setRoutes] = useState<RouteInfo[]>([]);
  const [presets, setPresets] = useState<RoutePreset[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refreshInfo = useSession((s) => s.refreshInfo);

  const reload = async () => {
    setRoutes(await api.routes());
    // 換了路由 = 換了能不能對話的條件，輸入框的鎖要跟著更新。
    await refreshInfo();
  };

  useEffect(() => {
    void api.routes().then(setRoutes).catch(() => undefined);
    void api.presets().then(setPresets).catch(() => undefined);
  }, []);

  const run = async (work: () => Promise<unknown>) => {
    setError(null);
    try {
      await work();
      await reload();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (draft) {
    return (
      <RouteForm
        draft={draft}
        presets={presets}
        existing={routes.some((one) => one.name === draft.name)}
        onChange={setDraft}
        onCancel={() => setDraft(null)}
        onSaved={async () => {
          setDraft(null);
          await reload();
        }}
      />
    );
  }

  return (
    <>
      {error && (
        <p className="mb-3 rounded-xl bg-destructive/[0.08] px-3 py-2 text-xs text-destructive ring-1 ring-[hsl(var(--destructive))]/25">
          {error}
        </p>
      )}

      <div className="mb-4 space-y-2">
        {routes.length === 0 ? (
          <p className="rounded-xl bg-surface/50 px-3.5 py-3 text-xs leading-relaxed text-muted-foreground ring-1 ring-[--glass-border]">
            還沒有任何路由。註冊一個之後才能開始對話。
          </p>
        ) : (
          routes.map((route) => (
            <RouteRow
              key={route.name}
              route={route}
              onActivate={() => void run(() => api.activateRoute(route.name))}
              onDelete={() => void run(() => api.deleteRoute(route.name))}
              onEdit={() => setDraft(toDraft(route))}
            />
          ))
        )}
      </div>

      <button
        type="button"
        onClick={() => setDraft({ ...BLANK })}
        className="flex h-10 w-full items-center justify-center gap-2 rounded-xl bg-primary text-sm font-medium text-primary-foreground shadow-md shadow-primary/25 transition hover:-translate-y-px"
      >
        <Plus size={16} strokeWidth={2} />
        新增路由
      </button>
    </>
  );
}

// ── 清單 ────────────────────────────────────────────────────────────────

function RouteRow({
  route,
  onActivate,
  onDelete,
  onEdit,
}: {
  route: RouteInfo;
  onActivate: () => void;
  onDelete: () => void;
  onEdit: () => void;
}) {
  const bad = route.credential.kind !== "none" && !route.credential.resolved;
  return (
    <div
      className={cn(
        "group rounded-xl bg-surface/50 p-3 ring-1 ring-[--glass-border] transition",
        route.active && "ring-[hsl(var(--primary))]/35",
      )}
    >
      <div className="mb-1.5 flex items-center gap-2">
        <span className="truncate font-mono text-xs font-semibold">{route.name}</span>
        {route.active && (
          <span className="rounded-full bg-primary/[0.12] px-2 py-0.5 text-[10px] font-medium text-primary">
            使用中
          </span>
        )}
        <span className="flex-1" />
        {!route.active && (
          <button
            type="button"
            onClick={onActivate}
            className="rounded-full px-2 py-0.5 text-[11px] text-muted-foreground opacity-0 transition hover:bg-surface hover:text-foreground group-hover:opacity-100"
          >
            設為使用中
          </button>
        )}
        <button
          type="button"
          onClick={onEdit}
          className="rounded-full px-2 py-0.5 text-[11px] text-muted-foreground opacity-0 transition hover:bg-surface hover:text-foreground group-hover:opacity-100"
        >
          編輯
        </button>
        <button
          type="button"
          onClick={onDelete}
          title={`刪除 ${route.name}`}
          className="flex h-6 w-6 items-center justify-center rounded-full text-muted-foreground opacity-0 transition hover:bg-destructive/10 hover:text-destructive group-hover:opacity-100"
        >
          <Trash2 size={13} strokeWidth={1.75} />
        </button>
      </div>
      <dl className="space-y-1 text-xs">
        <Row label="模型" value={route.model} mono />
        <Row label="端點" value={route.base_url} mono />
        <Row
          label="憑證"
          value={credentialLabel(route)}
          mono={route.credential.kind === "env"}
          tone={bad ? "warning" : undefined}
        />
      </dl>
    </div>
  );
}

function credentialLabel(route: RouteInfo): string {
  const { kind, name, resolved } = route.credential;
  if (kind === "none") return "不需要";
  if (kind === "env") return `${name}（${resolved ? "已設定" : "未設定"}）`;
  return resolved ? "已存在保管庫" : "保管庫裡找不到";
}

// ── 表單 ────────────────────────────────────────────────────────────────

function RouteForm({
  draft,
  presets,
  existing,
  onChange,
  onCancel,
  onSaved,
}: {
  draft: Draft;
  presets: RoutePreset[];
  existing: boolean;
  onChange: (draft: Draft) => void;
  onCancel: () => void;
  onSaved: () => Promise<void>;
}) {
  const [probe, setProbe] = useState<ProbeResponse | null>(null);
  const [busy, setBusy] = useState<"probe" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const set = (patch: Partial<Draft>) => onChange({ ...draft, ...patch });

  const credential = () => ({
    kind: draft.kind,
    name: draft.kind === "env" ? draft.envName.trim() : "",
    value: draft.kind === "vault" && draft.secret ? draft.secret : null,
  });

  const test = async () => {
    setBusy("probe");
    setError(null);
    try {
      setProbe(
        await api.probeRoute({
          base_url: draft.base_url.trim(),
          model: draft.model.trim(),
          credential: credential(),
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    setBusy("save");
    setError(null);
    try {
      await api.putRoute(draft.name.trim(), {
        base_url: draft.base_url.trim(),
        model: draft.model.trim(),
        credential: credential(),
        parallel_tool_calls: draft.parallel_tool_calls,
        structured_output: draft.structured_output,
        reasoning_effort: draft.reasoning_effort,
        vision: draft.vision,
        context_window: draft.context_window ? Number(draft.context_window) : null,
      });
      await onSaved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <h4 className="text-sm font-medium">{existing ? "編輯路由" : "新增路由"}</h4>
        <span className="flex-1" />
        <button
          type="button"
          onClick={onCancel}
          className="flex h-7 w-7 items-center justify-center rounded-full text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
        >
          <X size={15} strokeWidth={1.75} />
        </button>
      </div>

      {presets.length > 0 && !existing && (
        <div className="flex flex-wrap gap-1.5">
          {presets.map((one) => (
            <button
              key={one.name}
              type="button"
              onClick={() =>
                set({
                  name: draft.name || one.name,
                  base_url: one.base_url,
                  kind: one.api_key_env ? "env" : "none",
                  envName: one.api_key_env ?? "",
                })
              }
              className="rounded-full bg-surface/60 px-2.5 py-1 text-[11px] ring-1 ring-[--glass-border] transition hover:bg-surface"
            >
              {one.name}
            </button>
          ))}
          <span className="self-center text-[11px] text-muted-foreground">
            ← 預填常見端點
          </span>
        </div>
      )}

      <Field label="名稱">
        <input
          value={draft.name}
          onChange={(e) => set({ name: e.target.value })}
          readOnly={existing}
          placeholder="local-vllm"
          className={cn(inputClass, existing && "opacity-60")}
        />
      </Field>

      <Field label="端點">
        <input
          value={draft.base_url}
          onChange={(e) => set({ base_url: e.target.value })}
          placeholder="http://127.0.0.1:8000/v1"
          className={cn(inputClass, "font-mono")}
        />
      </Field>

      <Field label="模型">
        <input
          value={draft.model}
          onChange={(e) => set({ model: e.target.value })}
          placeholder="qwen3"
          className={cn(inputClass, "font-mono")}
        />
      </Field>

      <Credential draft={draft} existing={existing} onChange={set} />

      <details className="rounded-xl bg-surface/40 px-3 py-2 ring-1 ring-[--glass-border]">
        <summary className="cursor-pointer text-xs text-muted-foreground">
          進階能力（預設全關）
        </summary>
        <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">
          <strong className="font-medium text-foreground">實測支援了才打開。</strong>
          宣告了卻不支援，harness 會送出對方看不懂的請求；沒宣告的話它會直接拒絕，
          那是安全的一邊。
        </p>
        <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
          <strong className="font-medium text-foreground">脈絡長度會影響行為。</strong>
          自動壓縮靠它決定什麼時候該把舊對話摘要掉——留空的話壓縮不會啟動，長對話會
          一路變慢直到被模型拒絕。上面四個勾選目前還沒有消費端（迴圈不會主動要求
          這些能力），但先照實填，之後用得上時不必回頭猜。
        </p>
        <div className="mt-2 space-y-1.5">
          <Toggle
            label="平行工具呼叫"
            on={draft.parallel_tool_calls}
            onToggle={(v) => set({ parallel_tool_calls: v })}
          />
          <Toggle
            label="結構化輸出"
            on={draft.structured_output}
            onToggle={(v) => set({ structured_output: v })}
          />
          <Toggle
            label="推理強度"
            on={draft.reasoning_effort}
            onToggle={(v) => set({ reasoning_effort: v })}
          />
          <Toggle label="視覺" on={draft.vision} onToggle={(v) => set({ vision: v })} />
        </div>
        <Field label="脈絡長度" className="mt-3">
          <input
            value={draft.context_window}
            onChange={(e) =>
              set({ context_window: e.target.value.replace(/\D/g, "") })
            }
            placeholder="留空＝不宣告，自動壓縮不會啟動"
            className={inputClass}
          />
        </Field>
      </details>

      {probe && <ProbeResult result={probe} />}
      {error && (
        <p className="rounded-xl bg-destructive/[0.08] px-3 py-2 text-xs text-destructive ring-1 ring-[hsl(var(--destructive))]/25">
          {error}
        </p>
      )}

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => void test()}
          disabled={!draft.base_url.trim() || busy !== null}
          className="flex h-10 flex-1 items-center justify-center gap-2 rounded-xl text-sm ring-1 ring-[--glass-border] transition hover:bg-surface/70 disabled:opacity-50"
        >
          {busy === "probe" ? (
            <Loader2 size={15} strokeWidth={1.75} className="animate-spin" />
          ) : (
            <Plug size={15} strokeWidth={1.75} />
          )}
          測試連線
        </button>
        <button
          type="button"
          onClick={() => void save()}
          disabled={!draft.name.trim() || !draft.model.trim() || busy !== null}
          className="h-10 flex-1 rounded-xl bg-primary text-sm font-medium text-primary-foreground shadow-md shadow-primary/25 transition hover:opacity-90 disabled:opacity-50"
        >
          {existing ? "儲存" : "註冊"}
        </button>
      </div>
    </div>
  );
}

function Credential({
  draft,
  existing,
  onChange,
}: {
  draft: Draft;
  existing: boolean;
  onChange: (patch: Partial<Draft>) => void;
}) {
  const options: { kind: CredentialKind; label: string; hint: string }[] = [
    { kind: "none", label: "不需要", hint: "本機 vLLM / Ollama 通常不用金鑰。" },
    {
      kind: "env",
      label: "環境變數",
      hint: "只存變數名稱，**金鑰的值從來不進這個應用**——最安全的一條路。",
    },
    {
      kind: "vault",
      label: "存在這裡",
      hint: "加密後存在本機。方便，但金鑰檔就在旁邊——它防的是檔案外流，不是整台機器被入侵。",
    },
  ];
  const current = options.find((one) => one.kind === draft.kind)!;

  return (
    <Field label="憑證">
      <div className="grid grid-cols-3 gap-1.5">
        {options.map((one) => (
          <button
            key={one.kind}
            type="button"
            onClick={() => onChange({ kind: one.kind })}
            className={cn(
              "rounded-xl px-2 py-2 text-xs transition",
              draft.kind === one.kind
                ? "bg-primary/[0.12] font-medium text-primary ring-1 ring-[hsl(var(--primary))]/30"
                : "bg-surface/50 text-muted-foreground ring-1 ring-[--glass-border] hover:bg-surface/80",
            )}
          >
            {one.label}
          </button>
        ))}
      </div>
      <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
        {current.hint}
      </p>

      {draft.kind === "env" && (
        <input
          value={draft.envName}
          onChange={(e) => onChange({ envName: e.target.value })}
          placeholder="OPENAI_API_KEY"
          className={cn(inputClass, "mt-2 font-mono")}
        />
      )}
      {draft.kind === "vault" && (
        <input
          type="password"
          value={draft.secret}
          onChange={(e) => onChange({ secret: e.target.value })}
          autoComplete="off"
          placeholder={existing ? "留空表示沿用已存的金鑰" : "貼上金鑰"}
          className={cn(inputClass, "mt-2 font-mono")}
        />
      )}
    </Field>
  );
}

function ProbeResult({ result }: { result: ProbeResponse }) {
  return (
    <div
      className={cn(
        "rounded-xl px-3 py-2.5 text-xs leading-relaxed ring-1",
        result.ok
          ? "bg-success/[0.1] ring-[hsl(var(--success))]/25"
          : "bg-destructive/[0.08] ring-[hsl(var(--destructive))]/25",
      )}
    >
      <div
        className={cn(
          "flex items-center gap-1.5 font-medium",
          result.ok ? "text-success" : "text-destructive",
        )}
      >
        {result.ok ? (
          <Check size={13} strokeWidth={2.5} />
        ) : (
          <AlertTriangle size={13} strokeWidth={2} />
        )}
        {result.detail}
      </div>
      {result.warning && (
        <div className="mt-1 text-warning">⚠️ {result.warning}</div>
      )}
      {result.models.length > 0 && (
        <div className="mt-1.5 max-h-24 overflow-auto font-mono text-[11px] text-muted-foreground">
          {result.models.join("、")}
        </div>
      )}
    </div>
  );
}

// ── 小零件 ──────────────────────────────────────────────────────────────

const inputClass =
  "h-9 w-full rounded-xl bg-surface/60 px-3 text-xs outline-none ring-1 ring-[--glass-border] transition placeholder:text-muted-foreground focus:ring-2 focus:ring-[hsl(var(--ring))]/30";

function Field({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div className={className}>
      <div className="mb-1 text-[11px] font-medium text-muted-foreground">{label}</div>
      {children}
    </div>
  );
}

function Toggle({
  label,
  on,
  onToggle,
}: {
  label: string;
  on: boolean;
  onToggle: (on: boolean) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onToggle(!on)}
      className="flex w-full items-center gap-2 text-xs"
    >
      <span
        className={cn(
          "flex h-4 w-4 shrink-0 items-center justify-center rounded-[5px] transition",
          on ? "bg-primary text-primary-foreground" : "bg-surface ring-1 ring-[--glass-border]",
        )}
      >
        {on && <Check size={11} strokeWidth={3} />}
      </span>
      <span className={on ? "" : "text-muted-foreground"}>{label}</span>
    </button>
  );
}

function Row({
  label,
  value,
  mono,
  tone,
}: {
  label: string;
  value: string;
  mono?: boolean;
  tone?: "warning";
}) {
  return (
    <div className="flex gap-3">
      <dt className="w-12 shrink-0 text-muted-foreground">{label}</dt>
      <dd
        className={cn(
          "min-w-0 flex-1 break-all",
          mono && "font-mono",
          tone === "warning" && "text-warning",
        )}
      >
        {value}
      </dd>
    </div>
  );
}

function toDraft(route: RouteInfo): Draft {
  return {
    name: route.name,
    base_url: route.base_url,
    model: route.model,
    kind: route.credential.kind,
    envName: route.credential.kind === "env" ? route.credential.name : "",
    // **永遠是空的。** 後端不會把值送回來，所以沒有東西可以回填。
    secret: "",
    parallel_tool_calls: route.parallel_tool_calls,
    structured_output: route.structured_output,
    reasoning_effort: route.reasoning_effort,
    vision: route.vision,
    context_window: route.context_window ? String(route.context_window) : "",
  };
}
