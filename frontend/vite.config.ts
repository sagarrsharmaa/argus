import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

export default defineConfig(({ mode }) => {
  // The public demo: recorded runs copied from public-demo/, and no backend. See docs/DEPLOY.md.
  const recorded = loadEnv(mode, ".", "VITE_").VITE_RECORDED === "1";
  return {
    plugins: [react()],
    ...(recorded && {
      publicDir: "public-demo",
      // Fonts stay files, because the content security policy allows no data: fonts.
      build: { outDir: "dist-public", assetsInlineLimit: 0 },
    }),
    server: {
      host: "127.0.0.1",
      port: 5173,
      strictPort: true,
      proxy: { "/api": "http://127.0.0.1:8000" },
    },
    test: { environment: "jsdom", globals: true },
  };
});
