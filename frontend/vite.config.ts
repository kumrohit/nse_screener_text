import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Built into ../web/app (served by FastAPI at /app). OUT_DIR overrides
// it when building from a scratch copy. `npm run dev` proxies the API to
// the running screener on :8601.
export default defineConfig({
  base: "/app/",
  plugins: [react(), tailwindcss()],
  build: {
    outDir: process.env.OUT_DIR ?? "../web/app",
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
  },
  server: { proxy: { "/api": "http://127.0.0.1:8601" } },
});
