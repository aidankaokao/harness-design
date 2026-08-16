/**
 * 版面：外層 h-screen overflow-hidden，只有對話區捲動。
 * 見 reference/frontend/frontend-style-glass-wave.md §3。
 *
 * **側邊欄與輸入框是懸浮卡片**，所以外層要留 padding、元件之間要留 gap——沒有這圈
 * 空隙就看不到背景，陰影也就無處可落，卡片會退回成貼死的方框。
 */
import { X } from "lucide-react";
import { useEffect, useState } from "react";

import { ApprovalDialog } from "@/components/ApprovalDialog";
import { Assistant } from "@/components/Assistant";
import { Composer } from "@/components/Composer";
import { Conversation } from "@/components/Conversation";
import { DevMenu } from "@/components/dev/DevMenu";
import { DevPanel } from "@/components/dev/DevPanel";
import { UnlockDialog } from "@/components/dev/UnlockDialog";
import { Header } from "@/components/Header";
import { SessionPicker } from "@/components/SessionPicker";
import { SettingsDialog } from "@/components/SettingsDialog";
import { Sidebar } from "@/components/Sidebar";
import { WaveBackground } from "@/components/WaveBackground";
import { useSession } from "@/stores/session";
import { useUi } from "@/stores/ui";

export default function App() {
  const [collapsed, setCollapsed] = useState(false);
  const boot = useSession((s) => s.boot);
  const currentId = useSession((s) => s.currentId);
  const error = useSession((s) => s.error);
  const dismissError = useSession((s) => s.dismissError);
  const openSettings = useUi((s) => s.openSettings);

  useEffect(() => {
    void boot();
  }, [boot]);

  return (
    <>
      <WaveBackground />
      <div className="flex h-screen gap-3 overflow-hidden p-3">
        <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((v) => !v)} />
        {/* relative：輸入框用絕對定位浮在對話區上方，對話從它底下捲過去。 */}
        <div className="relative flex min-w-0 flex-1 flex-col">
          <Header />
          {/* 開發者選單浮在對話區右上角——它蓋在應用上，不屬於這場對話。 */}
          <DevMenu />
          <main className="flex-1 overflow-auto px-3 pt-1">
            {/* 還沒選對話時主畫面是選單，輸入框整個不出現——沒有目標可以送。 */}
            {currentId === null ? <SessionPicker /> : <Conversation />}
          </main>
          {currentId !== null && <Composer />}
          {/* 助手浮在對話區右下角。它**不是對話的一部分**——它講的是這個應用的狀態。 */}
          <Assistant onGo={(to) => to.kind === "settings" && openSettings(to.tab)} />
        </div>
      </div>

      <ApprovalDialog />
      <SettingsDialog />
      <UnlockDialog />
      <DevPanel />

      {error && (
        // text-white 不是漏改的：底色是飽和紅，深淺色兩邊都該用白字。
        <div className="fixed bottom-4 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-xl bg-destructive px-4 py-2.5 text-sm text-white shadow-lg">
          <span>{error}</span>
          <button type="button" onClick={dismissError} title="關閉">
            <X size={16} strokeWidth={2} />
          </button>
        </div>
      )}
    </>
  );
}
