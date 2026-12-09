import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.API_PROXY_TARGET || "http://localhost:8000";
  const proxy = { target, changeOrigin: true };

  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
      // Forwarded as-is, no path rewriting.
      proxy: {
        "/health": proxy,
        "/api": proxy,
      },
    },
  };
});
