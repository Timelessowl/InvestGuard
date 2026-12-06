import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// Login from API_PROXY_TARGET goes to the API as Basic auth, so the browser needs no login.
function apiProxy(raw: string) {
  const url = new URL(raw);
  const auth = url.username ? `${decodeURIComponent(url.username)}:${decodeURIComponent(url.password)}` : "";
  url.username = "";
  url.password = "";
  return { target: url.href.replace(/\/$/, ""), changeOrigin: true, ...(auth && { auth }) };
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const proxy = {
    "/api": apiProxy(env.API_PROXY_TARGET || "http://127.0.0.1:18473"),
    // Umami tracker for local runs; in Docker nginx does the same.
    ...(env.UMAMI_PROXY_TARGET && {
      "/stats": { target: env.UMAMI_PROXY_TARGET, changeOrigin: true, rewrite: (path: string) => path.replace(/^\/stats/, "") },
    }),
  };
  return {
    plugins: [react()],
    server: { port: 5173, strictPort: true, proxy },
    preview: { port: 4173, strictPort: true, proxy },
  };
});
