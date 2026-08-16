/**
 * 薄 API client。
 *
 * 一律打**同源相對路徑** `/api/...`——開發期由 Vite proxy 轉、正式期由 nginx 反代，
 * 程式不分環境，也不需要 CORS。見 frontend-backend-integration.md §5。
 */
import type {
  ApprovalDecision,
  AppInfo,
  AssistantReply,
  DataSourceInfo,
  DataSourceInput,
  DataSourceProbe,
  ProbeResponse,
  RouteInfo,
  RouteInput,
  RoutePreset,
  SessionSummary,
  SkillInfo,
  SkillProblemInfo,
} from "@/types/wire";

const BASE = import.meta.env.BASE_URL.replace(/\/$/, "");

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    // FastAPI 的錯誤慣例是 { detail: "..." }
    let msg = `HTTP ${res.status}`;
    try {
      msg = (await res.json()).detail ?? msg;
    } catch {
      /* 非 JSON 回應 */
    }
    throw new Error(msg);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

export const api = {
  info: () => request<AppInfo>("/api/info"),
  listSessions: () => request<SessionSummary[]>("/api/sessions"),
  createSession: (id?: string) =>
    request<SessionSummary>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ id: id ?? null }),
    }),
  // ── LLM 路由 ──
  // ⚠️ 只有 putRoute / probeRoute 會夾帶金鑰，而且只往伺服器送。回來的東西沒有值。
  presets: () => request<RoutePreset[]>("/api/llm/presets"),
  routes: () => request<RouteInfo[]>("/api/llm/routes"),
  putRoute: (name: string, body: RouteInput) =>
    request<RouteInfo>(`/api/llm/routes/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteRoute: (name: string) =>
    request<void>(`/api/llm/routes/${encodeURIComponent(name)}`, { method: "DELETE" }),
  activateRoute: (name: string) =>
    request<void>(`/api/llm/routes/${encodeURIComponent(name)}/activate`, {
      method: "POST",
    }),
  probeRoute: (body: Pick<RouteInput, "base_url" | "model" | "credential">) =>
    request<ProbeResponse>("/api/llm/probe", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // ── 助手 ──
  // ⚠️ 說明條目由前端送過去，**答案的來源只有一處**——兩邊各存一份遲早會分岔。
  askAssistant: (question: string, help: { question: string; answer: string }[]) =>
    request<AssistantReply>("/api/assistant/ask", {
      method: "POST",
      body: JSON.stringify({ question, help }),
    }),

  // ── 資料來源 ──
  datasources: () => request<DataSourceInfo[]>("/api/datasources"),
  putDataSource: (name: string, body: DataSourceInput) =>
    request<DataSourceInfo>(`/api/datasources/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteDataSource: (name: string) =>
    request<void>(`/api/datasources/${encodeURIComponent(name)}`, { method: "DELETE" }),
  probeDataSource: (body: DataSourceInput) =>
    request<DataSourceProbe>("/api/datasources/probe", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // ── 技能 ──
  skills: () => request<SkillInfo[]>("/api/skills"),
  skillProblems: () => request<SkillProblemInfo[]>("/api/skills/problems"),
  refreshSkills: () => request<SkillInfo[]>("/api/skills/refresh", { method: "POST" }),
  toggleSkill: (name: string, enabled: boolean) =>
    request<void>(`/api/skills/${encodeURIComponent(name)}`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),

  exportUrl: (sessionId: string) => `${BASE}/api/sessions/${sessionId}/export`,
  deleteSession: (sessionId: string) =>
    request<void>(`/api/sessions/${sessionId}`, { method: "DELETE" }),
  send: (sessionId: string, text: string) =>
    request<{ message_id: string }>(`/api/sessions/${sessionId}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  cancel: (sessionId: string) =>
    request<void>(`/api/sessions/${sessionId}/cancel`, { method: "POST" }),
  answerApproval: (approvalId: string, decision: ApprovalDecision) =>
    request<void>(`/api/approvals/${approvalId}`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),
  eventsUrl: (sessionId: string, after: number) =>
    `${BASE}/api/sessions/${sessionId}/events?after=${after}`,
};
