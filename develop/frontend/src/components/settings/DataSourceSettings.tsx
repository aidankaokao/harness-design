/**
 * 資料來源設定：使用者自己接自己的資料庫。
 *
 * **為什麼一定要有這一頁**：換一個客戶就換一個資料庫，那是使用者的業務決定，不是部署
 * 決定。用環境變數的話，等於每個客戶都要有人幫他改啟動指令——而桌面版根本沒有啟動指令
 * 可以改。
 *
 * 兩件事在畫面上要看得見：
 *
 * 1. **加之前先測**。填完路徑當場知道連不連得上、裡面有哪些表；不然要等 agent 第一次
 *    查詢才知道路徑打錯，而那時的錯誤訊息是模型轉述的。
 * 2. **設定裡有 ≠ 真的掛上去**。檔案被刪掉、被移進工作區都會讓它掛不上，那個落差要
 *    看得見，不然使用者只會覺得「我明明加了」。
 */
import { AlertTriangle, Check, Database, Loader2, Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import type { DataSourceInfo, DataSourceKind, DataSourceProbe } from "@/types/wire";

export function DataSourceSettings() {
  const [sources, setSources] = useState<DataSourceInfo[]>([]);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = async () => setSources(await api.datasources());

  useEffect(() => {
    void load().catch(() => undefined);
  }, []);

  const remove = async (name: string) => {
    setBusy(name);
    setError(null);
    try {
      await api.deleteDataSource(name);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    // min-w-0：這一整欄要能被壓縮，不然裡面任何一個「不肯縮的東西」都會撐出卷軸。
    <div className="grid min-w-0 gap-3">
      <p className="text-xs leading-relaxed text-muted-foreground">
        模型只能透過 <code>data_query</code> 問問題，
        <strong>不能用 <code>read</code> 把資料庫整個讀走</strong>
        ——查詢是唯讀的，而且資料庫必須放在工作區外面。
      </p>

      {sources.map((source) => (
        <div
          key={source.name}
          className="glass-card flex min-w-0 items-start gap-3 px-4 py-3"
        >
          <span
            className={cn(
              "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full",
              source.mounted ? "bg-primary/15 text-primary" : "bg-amber-500/15 text-amber-600",
            )}
          >
            <Database size={16} strokeWidth={1.75} />
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="font-mono text-sm font-medium">{source.name}</span>
              {!source.mounted && (
                <span className="text-xs text-amber-600">⚠️ {source.problem}</span>
              )}
            </div>
            <div
              className="truncate font-mono text-[11px] text-muted-foreground"
              title={address(source)}
            >
              <span className="mr-1.5 rounded bg-surface/70 px-1 not-italic">
                {KINDS.find((one) => one.id === source.kind)?.label ?? source.kind}
              </span>
              {address(source)}
            </div>
            {source.description && (
              <div className="mt-0.5 text-xs text-muted-foreground">{source.description}</div>
            )}
          </div>
          <button
            type="button"
            onClick={() => void remove(source.name)}
            disabled={busy === source.name}
            title={`刪掉 ${source.name}`}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-muted-foreground transition hover:bg-destructive/10 hover:text-destructive"
          >
            {busy === source.name ? (
              <Loader2 size={15} className="animate-spin" />
            ) : (
              <Trash2 size={15} strokeWidth={1.75} />
            )}
          </button>
        </div>
      ))}

      {sources.length === 0 && !adding && (
        <p className="text-sm text-muted-foreground">
          還沒有資料來源。加一個之後，模型才會有 <code>data_query</code> 這個工具。
        </p>
      )}

      {adding ? (
        <AddForm
          onCancel={() => setAdding(false)}
          onSaved={async () => {
            setAdding(false);
            await load();
          }}
        />
      ) : (
        <button
          type="button"
          onClick={() => setAdding(true)}
          className="flex h-9 items-center gap-2 self-start rounded-xl px-3.5 text-sm text-muted-foreground transition hover:bg-surface/70 hover:text-foreground"
        >
          <Plus size={16} strokeWidth={1.75} />
          加一個資料來源
        </button>
      )}

      {error && (
        <p className="flex items-center gap-1.5 text-xs text-destructive">
          <AlertTriangle size={13} strokeWidth={2} />
          {error}
        </p>
      )}
    </div>
  );
}

/**
 * 每一種資料來源要填什麼。
 *
 * **加一種資料庫 = 這裡多一筆**，畫面自己會長出對的欄位——不必再寫一次表單。
 */
const KINDS: {
  id: DataSourceKind;
  label: string;
  hint: string;
  /** 連線字串的樣板；`null` 表示這一種不用 DSN。 */
  dsn: string | null;
  /** 額外要填的欄位（Influx 的 url / org / bucket）。 */
  options?: { key: string; label: string; hint: string }[];
  /** 憑證欄位的稱呼——「密碼」與「token」對使用者是不同的東西。 */
  secret?: string;
  /** 這一種有什麼要先講的（會顯示在表單裡）。 */
  warning?: string;
}[] = [
  { id: "sqlite", label: "SQLite", hint: "本機的一個 .db 檔", dsn: null },
  {
    id: "postgres",
    label: "PostgreSQL",
    hint: "含 TimescaleDB",
    dsn: "postgresql://使用者@主機:5432/資料庫",
    secret: "密碼",
  },
  {
    id: "mysql",
    label: "MySQL",
    hint: "含 MariaDB",
    dsn: "mysql://使用者@主機:3306/資料庫",
    secret: "密碼",
  },
  {
    id: "mssql",
    label: "SQL Server",
    hint: "純 Python 驅動，不用裝 ODBC",
    dsn: "mssql://使用者@主機:1433/資料庫",
    secret: "密碼",
    // ⚠️ 誠實：MSSQL 沒有 session 級的唯讀開關，所以驅動層防護比其他家弱。
    warning: "SQL Server 沒有連線層的唯讀開關，防護只有語句檢查——**請給唯讀帳號**。",
  },
  {
    id: "influx",
    label: "InfluxDB",
    hint: "時序資料，用 Flux 查",
    dsn: null,
    options: [
      { key: "url", label: "端點", hint: "http://主機:8086" },
      { key: "org", label: "組織（org）", hint: "InfluxDB 的 organization" },
      { key: "bucket", label: "Bucket", hint: "預設要查的 bucket" },
    ],
    secret: "API token",
    warning: "建議給**唯讀 token**。查詢走 Flux，不是 SQL。",
  },
  {
    id: "mongo",
    label: "MongoDB",
    hint: "文件資料庫，查詢是 JSON",
    dsn: "mongodb://使用者@主機:27017/資料庫",
    secret: "密碼",
    warning: "欄位是**抽樣推斷**的，不保證完整；只支援 find（沒有 aggregate）。",
  },
];

/** 這個來源「在哪裡」，一句話。 */
function address(source: DataSourceInfo): string {
  if (source.kind === "sqlite") return source.path;
  if (source.kind === "influx") {
    return `${source.options.url ?? ""} / ${source.options.org ?? ""} / ${source.options.bucket ?? ""}`;
  }
  return source.dsn;
}

function AddForm({ onCancel, onSaved }: { onCancel: () => void; onSaved: () => void }) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<DataSourceKind>("sqlite");
  const [path, setPath] = useState("");
  const [dsn, setDsn] = useState("");
  const [options, setOptions] = useState<Record<string, string>>({});
  const [password, setPassword] = useState("");
  const [description, setDescription] = useState("");
  const spec = KINDS.find((one) => one.id === kind) ?? KINDS[0];
  const [probe, setProbe] = useState<DataSourceProbe | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ⚠️ 密碼**只往伺服器走**：填了就送、送完就從畫面上的狀態消失的那一份也不再讀回來。
  const body = () => ({
    kind,
    path,
    dsn,
    options,
    description,
    credential: password
      ? { kind: "vault" as const, name: "", value: password }
      : { kind: "none" as const, name: "" },
  });

  const test = async () => {
    setBusy(true);
    setError(null);
    try {
      setProbe(await api.probeDataSource(body()));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.putDataSource(name, body());
      onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  // 這一種該填的都填了嗎。**用 spec 算**，不要為每一種寫一次判斷。
  const filled =
    kind === "sqlite"
      ? Boolean(path)
      : Boolean(spec.dsn ? dsn : true) &&
        (spec.options ?? []).every((one) => (options[one.key] ?? "").trim());
  const ready = Boolean(name) && filled;

  return (
    <div className="glass-card grid min-w-0 gap-2.5 px-4 py-3">
      <div className="grid min-w-0 gap-1">
        <span className="text-xs font-medium">種類</span>
        <div className="flex flex-wrap gap-1.5">
          {KINDS.map((one) => (
            <button
              key={one.id}
              type="button"
              onClick={() => {
                setKind(one.id);
                // 換一種就清掉上一種填的東西——留著只會在送出時變成一堆用不到的欄位，
                // 而且使用者看不到它們還在。
                setProbe(null);
                setDsn("");
                setPath("");
                setOptions({});
                setPassword("");
              }}
              title={one.hint}
              className={cn(
                "h-8 flex-1 basis-[30%] rounded-xl px-2 text-xs transition",
                kind === one.id
                  ? "bg-surface/85 font-medium text-primary shadow-sm ring-1 ring-[hsl(var(--primary))]/15"
                  : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
              )}
            >
              {one.label}
            </button>
          ))}
        </div>
      </div>

      <Field
        label="名稱"
        hint="模型會用這個名字選資料來源，只能用英數字、底線與連字號"
        value={name}
        onChange={setName}
        mono
      />
      {spec.warning && (
        <p className="rounded-xl bg-warning/[0.1] px-3 py-2 text-[11px] leading-relaxed ring-1 ring-[hsl(var(--warning))]/25">
          ⚠️ {spec.warning}
        </p>
      )}

      {kind === "sqlite" && (
        <Field
          label="資料庫路徑"
          hint="SQLite 檔案的絕對路徑。⚠️ 不能放在工作區裡面"
          value={path}
          onChange={setPath}
          mono
        />
      )}
      {spec.dsn && (
        <Field
          label="連線字串"
          hint={`${spec.dsn} ——⚠️ 不要把密碼寫在這裡`}
          value={dsn}
          onChange={setDsn}
          mono
        />
      )}
      {(spec.options ?? []).map((option) => (
        <Field
          key={option.key}
          label={option.label}
          hint={option.hint}
          value={options[option.key] ?? ""}
          onChange={(value) => setOptions((all) => ({ ...all, [option.key]: value }))}
          mono
        />
      ))}
      {spec.secret && (
        <Field
          label={spec.secret}
          hint="存進加密保管庫，不會進設定檔，也不會再回到這個畫面"
          value={password}
          onChange={setPassword}
          secret
        />
      )}
      <Field
        label="說明"
        hint="一句話，會寫進工具描述給模型看（例如「產線的生產與品質紀錄」）"
        value={description}
        onChange={setDescription}
      />

      {probe && (
        <p
          className={cn(
            "text-xs",
            probe.ok ? "text-primary" : "text-destructive",
          )}
        >
          {probe.ok ? <Check size={12} className="mr-1 inline" /> : "✗ "}
          {probe.detail}
          {probe.tables.length > 0 && (
            <span className="text-muted-foreground">：{probe.tables.join("、")}</span>
          )}
        </p>
      )}
      {error && <p className="text-xs text-destructive">{error}</p>}

      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => void test()}
          disabled={!filled || busy}
          className="h-9 rounded-xl px-3.5 text-sm text-muted-foreground transition hover:bg-surface/70 hover:text-foreground disabled:opacity-50"
        >
          測試連線
        </button>
        <button
          type="button"
          onClick={() => void save()}
          disabled={!ready || busy}
          className="h-9 rounded-xl bg-primary px-4 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-50"
        >
          {busy ? <Loader2 size={15} className="animate-spin" /> : "加入"}
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="h-9 rounded-xl px-3 text-sm text-muted-foreground transition hover:text-foreground"
        >
          取消
        </button>
      </div>
    </div>
  );
}

function Field({
  label,
  hint,
  value,
  onChange,
  mono,
  secret,
}: {
  label: string;
  hint: string;
  value: string;
  onChange: (value: string) => void;
  mono?: boolean;
  secret?: boolean;
}) {
  return (
    <label className="grid min-w-0 gap-1">
      <span className="text-xs font-medium">{label}</span>
      <input
        type={secret ? "password" : "text"}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        // ⚠️ `w-full min-w-0` 不是裝飾。少了它，`<input>` 會用瀏覽器給的**內在寬度**
        // （大約 20 個字元），而 grid / flex 的項目預設 `min-width: auto`——那個內在
        // 寬度會頂著容器不讓它縮，整頁就多出一條左右卷軸。專案既有的 `inputClass`
        // 一直都有這兩個，是我這一頁自己重寫時漏掉的。
        className={cn(
          "h-9 w-full min-w-0 rounded-xl border border-[--glass-border] bg-surface/60 px-3 text-sm outline-none transition focus:ring-2 focus:ring-[hsl(var(--primary))]/30",
          mono && "font-mono text-xs",
        )}
      />
      <span className="text-[11px] text-muted-foreground">{hint}</span>
    </label>
  );
}
