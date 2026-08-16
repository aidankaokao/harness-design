/**
 * 技能設定：開關內建與安裝的技能。
 *
 * **預設全部關閉，而且那不只是偏好。** 技能的說明會進 system prompt，等於「誰能寫
 * SKILL.md，誰就能對模型下指令」——所以打開是一個明確的動作，畫面要讓那件事看起來
 * 像一個決定，不是一個開關而已。
 */
import { AlertTriangle, FolderOpen, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import type { SkillInfo, SkillProblemInfo } from "@/types/wire";

const SOURCE_LABEL: Record<string, string> = {
  builtin: "內建",
  user: "已安裝",
};

export function SkillSettings() {
  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [problems, setProblems] = useState<SkillProblemInfo[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setSkills(await api.skills());
    setProblems(await api.skillProblems());
  };

  useEffect(() => {
    void load().catch(() => undefined);
  }, []);

  const toggle = async (skill: SkillInfo) => {
    setBusy(skill.name);
    setError(null);
    // 先動畫面再送請求，失敗時整份重載回正確狀態——開關要跟得上手指。
    setSkills((all) =>
      all.map((s) => (s.name === skill.name ? { ...s, enabled: !s.enabled } : s)),
    );
    try {
      await api.toggleSkill(skill.name, !skill.enabled);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      await load().catch(() => undefined);
    } finally {
      setBusy(null);
    }
  };

  const rescan = async () => {
    setBusy("__scan__");
    setError(null);
    try {
      setSkills(await api.refreshSkills());
      setProblems(await api.skillProblems());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const enabled = skills.filter((s) => s.enabled).length;

  return (
    <div className="space-y-4 pb-2">
      <div className="flex items-start justify-between gap-3">
        <p className="text-xs leading-relaxed text-muted-foreground">
          技能是一份寫給模型看的作業指引。打開之後，它的**名稱與說明**會進 system
          prompt，模型判斷用得上時才會載入完整內容。
          <br />
          <span className="text-foreground">預設全部關閉</span>
          ——打開等於允許那份文字對模型下指令，所以只開你看過的。
        </p>
        <button
          type="button"
          onClick={() => void rescan()}
          disabled={busy === "__scan__"}
          className="flex h-8 shrink-0 items-center gap-1.5 rounded-xl bg-surface/70 px-3 text-xs text-muted-foreground transition hover:bg-surface hover:text-foreground disabled:opacity-50"
          title="重新掃描技能目錄"
        >
          {busy === "__scan__" ? (
            <Loader2 size={14} className="animate-spin" />
          ) : (
            <RefreshCw size={14} strokeWidth={1.75} />
          )}
          重新掃描
        </button>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl bg-surface/60 px-3 py-2 text-xs text-[hsl(var(--warning))]">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <div className="section-label">
        技能（{enabled}/{skills.length} 已開啟）
      </div>

      {skills.length === 0 ? (
        <p className="rounded-xl bg-surface/40 px-3 py-6 text-center text-xs text-muted-foreground">
          沒有掃到任何技能。
        </p>
      ) : (
        <ul className="space-y-1.5">
          {skills.map((skill) => (
            <li
              key={skill.name}
              className="flex items-start gap-3 rounded-xl bg-surface/50 px-3 py-2.5 ring-1 ring-[--glass-border]"
            >
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-[13px] font-medium">{skill.name}</span>
                  <span className="rounded-md bg-surface/80 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                    {SOURCE_LABEL[skill.source] ?? skill.source}
                  </span>
                  {skill.has_resources && (
                    // 誠實標出來：這份技能帶了腳本，而 agent 目前碰不到工作區外的檔案。
                    <span
                      className="flex items-center gap-1 text-[10px] text-[hsl(var(--warning))]"
                      title="這份技能帶了隨附檔案，但 agent 目前只看得到工作區裡的檔案"
                    >
                      <FolderOpen size={11} />
                      有隨附檔案
                    </span>
                  )}
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                  {skill.description}
                </p>
              </div>
              <Switch
                on={skill.enabled}
                busy={busy === skill.name}
                onToggle={() => void toggle(skill)}
                label={skill.name}
              />
            </li>
          ))}
        </ul>
      )}

      {problems.length > 0 && (
        <div className="space-y-1.5">
          <div className="section-label text-[hsl(var(--warning))]">
            讀不進來（{problems.length}）
          </div>
          {/* 讀不進來一定要顯示出來：不然症狀是「我放進去了但它沒出現」，最難查。 */}
          {problems.map((problem) => (
            <div
              key={problem.path}
              className="rounded-xl bg-surface/40 px-3 py-2 text-[11px] leading-relaxed"
            >
              <div className="truncate font-mono text-muted-foreground">{problem.path}</div>
              <div className="text-[hsl(var(--warning))]">{problem.reason}</div>
            </div>
          ))}
        </div>
      )}

      <p className="text-[11px] leading-relaxed text-muted-foreground">
        要自己裝技能：把整個資料夾（裡面有 <code className="font-mono">SKILL.md</code>）
        放進狀態目錄的 <code className="font-mono">skills/</code> 底下，再按重新掃描。
        <br />
        放在那裡而不是工作區，是因為工作區是 agent 寫得到的地方。
      </p>
    </div>
  );
}

function Switch({
  on,
  busy,
  onToggle,
  label,
}: {
  on: boolean;
  busy: boolean;
  onToggle: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={`啟用 ${label}`}
      disabled={busy}
      onClick={onToggle}
      className={cn(
        "relative mt-0.5 h-5 w-9 shrink-0 rounded-full transition disabled:opacity-50",
        on ? "bg-primary" : "bg-muted-foreground/25",
      )}
    >
      <span
        className={cn(
          "absolute top-0.5 h-4 w-4 rounded-full bg-white shadow-sm transition-all",
          on ? "left-[18px]" : "left-0.5",
        )}
      />
    </button>
  );
}
