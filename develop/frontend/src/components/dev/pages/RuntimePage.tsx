/**
 * 執行期資訊：這個後端**現在實際**掛了什麼。
 *
 * 跟開發進度頁分開的理由：進度是「我們打算做什麼」（寫死的），這一頁是「它現在是什麼」
 * （從 `/api/info` 來的）。兩者不同步的時候，那個落差本身就是要看的東西。
 */
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { useSession } from "@/stores/session";
import type { SkillInfo } from "@/types/wire";
import { DevSection } from "../DevPanel";

export function RuntimePage() {
  const info = useSession((s) => s.info);
  const [skills, setSkills] = useState<SkillInfo[] | null>(null);

  useEffect(() => {
    void api
      .skills()
      .then(setSkills)
      .catch(() => setSkills([]));
  }, []);

  if (!info) return <p className="text-sm text-muted-foreground">還沒拿到後端資訊。</p>;

  const enabled = (skills ?? []).filter((s) => s.enabled);

  return (
    <>
      <DevSection title="這個後端">
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
          <Row label="工作區" value={info.workspace} mono />
          <Row label="使用中的路由" value={`${info.provider} / ${info.model}`} />
          <Row label="權限模式" value={info.permission_mode} />
          <Row
            label="沙箱（bash）"
            value={info.sandbox || "⚠️ 沒有——只有工作區邊界與憑證過濾"}
          />
          <Row label="已註冊路由" value={info.routes.map((r) => r.name).join("、") || "（無）"} />
        </dl>
      </DevSection>

      <DevSection title={`模型看得到的工具（${info.tools.length}）`}>
        <div className="flex flex-wrap gap-1.5">
          {info.tools.map((tool) => (
            <span
              key={tool}
              className="rounded-lg bg-surface/70 px-2.5 py-1 font-mono text-xs"
            >
              {tool}
            </span>
          ))}
        </div>
        <p className="mt-2 text-xs text-muted-foreground">
          沒出現在這裡的能力就是**不存在**（例如 <code>web_search</code> 預設鎖住、
          <code>notify</code> 只在排程 job 的白名單裡）——不是存在但會失敗。
        </p>
      </DevSection>

      <DevSection title={`技能（開著 ${enabled.length} / 共 ${skills?.length ?? 0}）`}>
        {skills === null ? (
          <p className="text-sm text-muted-foreground">讀取中…</p>
        ) : skills.length === 0 ? (
          <p className="text-sm text-muted-foreground">一個都沒有。</p>
        ) : (
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {skills.map((skill) => (
              <li
                key={skill.name}
                className="flex items-start gap-2 rounded-xl px-2.5 py-2 hover:bg-surface/50"
              >
                <span
                  className={
                    skill.enabled
                      ? "mt-1.5 h-2 w-2 shrink-0 rounded-full bg-primary"
                      : "mt-1.5 h-2 w-2 shrink-0 rounded-full bg-muted-foreground/40"
                  }
                />
                <span className="min-w-0">
                  <span className="block truncate text-sm">{skill.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {skill.source} ／ {skill.description}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </DevSection>
    </>
  );
}

function Row({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={mono ? "truncate font-mono text-xs" : "truncate text-sm"} title={value}>
        {value}
      </dd>
    </div>
  );
}
