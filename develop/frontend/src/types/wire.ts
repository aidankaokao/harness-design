/**
 * 跟後端 `harness_core/app/wire.py` 對應的型別。
 *
 * **卡片是固定的六種**——UI 只認識這幾種，不認識工具。加一個用既有卡片的新工具，
 * 這個檔案一行都不用改。
 */

// ── 呈現意圖（伺服器端算好送來的）────────────────────────────────────

export type FileLocation = { path: string; line: number | null };
export type FileDiff = { path: string; old_text: string | null; new_text: string };
export type ReadFileLine = { number: number; text: string };

export type GenericCall = {
  card: "generic";
  title: string;
  kind: string;
  raw_input: unknown;
  locations: FileLocation[];
};
export type TerminalCall = {
  card: "terminal";
  title: string;
  description: string | null;
  cwd: string | null;
};
export type DiffCall = {
  card: "diff";
  title: string;
  diffs: FileDiff[];
  locations: FileLocation[];
};
export type ToolCallView = GenericCall | TerminalCall | DiffCall;

export type GenericResult = {
  card: "generic";
  title: string | null;
  content: string | null;
};
export type TerminalResult = {
  card: "terminal";
  title: string | null;
  output: string | null;
  exit_code: number | null;
  signal: string | null;
};
export type DiffResult = { card: "diff"; diffs: FileDiff[]; title: string | null };
export type SearchResult = {
  card: "search";
  shape: "matches" | "paths";
  truncated: boolean;
  total: number;
  title: string | null;
};
export type ReadResult = {
  card: "read";
  path: string;
  offset: number;
  lines: ReadFileLine[];
  total_lines: number;
  lang: string | null;
  title: string | null;
  content: string | null;
};
export type WebResult = {
  card: "web";
  kind: "search" | "fetch";
  url: string | null;
  status_code: number | null;
  truncated: boolean;
  title: string | null;
};
export type ToolResultView =
  | GenericResult
  | TerminalResult
  | DiffResult
  | SearchResult
  | ReadResult
  | WebResult;

// ── SSE 的一格 ──────────────────────────────────────────────────────

export type SessionEventFrame = {
  kind: "session";
  seq: number;
  type: string;
  time: number;
  data: any;
  view: ToolCallView | ToolResultView | null;
};
export type StatusFrame = { kind: "status"; status: "idle" | "running" };
export type ApprovalFrame = {
  kind: "approval";
  id: string;
  tool: string;
  arguments: any;
  reason: string | null;
};
export type ApprovalResolvedFrame = { kind: "approval-resolved"; id: string };

/**
 * 人可以給的三種答案。
 *
 * 一個三值欄位，不是 `granted` + `always` 兩個布林——後者拼得出「永遠拒絕」這個
 * 沒有實作的組合，前者讓它根本無法被表達。
 */
export type ApprovalDecision = "once" | "always" | "deny";
export type ErrorFrame = { kind: "error"; message: string };

export type Frame =
  | SessionEventFrame
  | StatusFrame
  | ApprovalFrame
  | ApprovalResolvedFrame
  | ErrorFrame;

// ── REST ────────────────────────────────────────────────────────────

export type CredentialKind = "none" | "env" | "vault";

/** ⚠️ 後端回來的憑證。**這個型別裝不下金鑰**，只有來源、名字與「解析得出來嗎」。 */
export type CredentialOut = {
  kind: CredentialKind;
  name: string;
  resolved: boolean;
};

/** 送出去的憑證。**唯一會帶著金鑰值的型別，而且只往一個方向走。** */
export type CredentialIn = {
  kind: CredentialKind;
  name: string;
  /** `vault` 模式要設定的新值；不填表示沿用已存的那個。 */
  value?: string | null;
};

export type Capabilities = {
  parallel_tool_calls: boolean;
  structured_output: boolean;
  reasoning_effort: boolean;
  vision: boolean;
  context_window: number | null;
};

export type RouteInfo = Capabilities & {
  name: string;
  base_url: string;
  model: string;
  credential: CredentialOut;
  active: boolean;
};

export type RouteInput = Capabilities & {
  base_url: string;
  model: string;
  credential: CredentialIn;
};

export type ProbeResponse = {
  ok: boolean;
  detail: string;
  models: string[];
  warning: string;
};

export type RoutePreset = {
  name: string;
  base_url: string;
  api_key_env: string | null;
};

/** 一個已註冊的資料來源。`mounted` 是「真的掛上去了」，不是「設定裡有」。 */
export type DataSourceKind =
  | "sqlite"
  | "postgres"
  | "mysql"
  | "mssql"
  | "influx"
  | "mongo";
export type DataSourceInfo = {
  name: string;
  kind: DataSourceKind;
  path: string;
  dsn: string;
  options: Record<string, string>;
  credential: CredentialOut;
  description: string;
  mounted: boolean;
  problem: string;
};
export type DataSourceInput = {
  kind: DataSourceKind;
  path?: string;
  dsn?: string;
  options?: Record<string, string>;
  /** ⚠️ 值只往伺服器走，回應裡永遠沒有它。 */
  credential?: CredentialIn;
  description?: string;
};
export type DataSourceProbe = { ok: boolean; detail: string; tables: string[] };

export type AssistantReply = { text: string; model: string };

export type AppInfo = {
  workspace: string;
  provider: string;
  model: string;
  permission_mode: string;
  tools: string[];
  routes: RouteInfo[];
  /** `bash` 實際跑在哪一套隔離底下；空字串表示沒有沙箱。 */
  sandbox: string;
};
export type SessionSummary = {
  id: string;
  status: "idle" | "running";
  events: number;
  /** 自動命名的結果；還沒命名時是 `null`，UI 退回顯示 id。 */
  title: string | null;
  /** 已載入後端記憶體。`false` 表示只存在持久層，點開才會 hydrate。 */
  active: boolean;
  updated_at: number;
};

/** 設定頁上的一列技能。**不含正文**——正文是給模型的指引，可能很長。 */
export interface SkillInfo {
  name: string;
  description: string;
  when_to_use: string;
  source: string;
  enabled: boolean;
  /** 目錄裡有隨附檔案。目前 agent 拿不到它們——純指引的技能才完全可用。 */
  has_resources: boolean;
}

/** 一份讀不進來的技能。看得到才查得動——不然症狀是「它就是沒出現」。 */
export interface SkillProblemInfo {
  path: string;
  reason: string;
}
