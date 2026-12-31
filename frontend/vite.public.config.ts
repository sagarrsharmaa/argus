import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

/** The public copy has no voice, so the voice libraries stay out of it. */
const noVoice: Plugin = {
  name: "no-voice",
  enforce: "pre",
  resolveId: (source) => (/\/voiceSession$/.test(source) ? "\0no-voice" : null),
  load: (id) =>
    id === "\0no-voice"
      ? `export const startVoice = async () => { throw new Error("This public copy has no voice."); };`
      : null,
};

/** The page of the public copy. scripts/build-public.mjs runs it and adds the folders and values. */
export default defineConfig({
  envDir: false,
  publicDir: false,
  plugins: [noVoice, react()],
  worker: { format: "es" },
  build: {
    emptyOutDir: true,
    sourcemap: false,
    // Fonts stay files, because the content security policy allows no data: fonts.
    assetsInlineLimit: 0,
  },
});
