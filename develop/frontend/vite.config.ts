// Vite 設定 — React + TS，@ 別名，dev proxy 到後端，子路徑 build 支援。
// 見 reference/frontend/frontend-backend-integration.md §2、§6。
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

export default defineConfig({
  base: process.env.VITE_BASE_PATH || "/",
  plugins: [react()],
  resolve: {
    alias: { "@": path.resolve(__dirname, "./src") },
  },
  server: {
    port: 5173,
    proxy: {
      // 前端一律打同源 /api；開發期由這裡轉給 harness 的 HTTP 伺服器。
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
        // SSE 必要：不緩衝，否則逐字輸出會被卡到 turn 結束才一次吐出來。
        configure: (proxy) => {
          proxy.on("proxyRes", (res) => {
            res.headers["cache-control"] = "no-cache, no-transform";
          });
        },
      },
    },
  },
});
