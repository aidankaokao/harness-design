/**
 * 現在能不能問問題？
 *
 * **這是「要動手的地方」需要的答案，不是角落裡的一顆燈。** 一顆綠燈只在壞掉時才有
 * 資訊，而壞掉時一顆點根本不夠——使用者需要知道壞在哪、以及要做什麼才會好。
 *
 * 純函數，所以測得動，也不必擔心它跟畫面上其他狀態不同步。
 */
import type { AppInfo } from "@/types/wire";

export type Readiness =
  | { level: "ok" }
  | {
      /** ``blocked``：送出去也沒用，輸入框鎖起來。``warning``：送得出去，只是看不到。 */
      level: "blocked" | "warning";
      title: string;
      detail: string;
      /** 這個問題是不是「重試一次就可能好」——決定要不要給重試鈕。 */
      retryable?: boolean;
    };

/**
 * 判斷現在能不能開始一輪對話。
 *
 * 順序是**從最根本的問題往外報**：連不上後端就別談路由設不設定，那只會讓人去修錯的
 * 東西。
 *
 * :param info: `/api/info` 的結果；`null` 表示還沒拿到。
 * :param connected: SSE 通著沒有。
 * :param watching: 現在**應該**要有一條串流。還沒選對話時是 `false`——那時沒連線是
 *     正常狀態，報「串流中斷」只會嚇人。
 */
export function readiness(
  info: AppInfo | null,
  connected: boolean,
  watching = true,
): Readiness {
  if (info === null) {
    return {
      level: "blocked",
      title: "還沒連上後端",
      detail: "確認 harness_core.app.server 有在跑，然後重試。",
      retryable: true,
    };
  }

  const active = info.routes.find((route) => route.active);
  if (active === undefined) {
    return {
      level: "blocked",
      title: "還沒有設定 LLM",
      detail: "到設定 → LLM 註冊一個路由，測試連線通過之後就能開始對話。",
    };
  }

  // 需要憑證卻解析不出來 → 第一次請求就會 401。**在送出前講，不要等模型回一個
  // 看不懂的錯。** 本機服務（vLLM / Ollama）選「不需要」，不會走到這裡。
  const { kind, name, resolved } = active.credential;
  if (kind !== "none" && !resolved) {
    return {
      level: "blocked",
      title: `路由 ${active.name} 的憑證拿不到`,
      detail:
        kind === "env"
          ? `環境變數 ${name} 在後端行程裡是空的。先 source 你的金鑰檔再重啟後端，或到設定改成直接存金鑰。`
          : "保管庫裡找不到這個路由的金鑰。到設定 → LLM 重新填一次。",
    };
  }

  if (watching && !connected) {
    // 送得出去（POST 跟 SSE 是兩條路），而且重連會用 ?after=lastSeq 補回來，
    // 所以**不鎖輸入框**——只是先講清楚現在看不到即時進度。
    return {
      level: "warning",
      title: "事件串流中斷",
      detail: "正在自動重連。這段期間送出的訊息不會遺失，但看不到即時進度。",
    };
  }

  return { level: "ok" };
}
