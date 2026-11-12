import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

export default defineConfig({
  plugins: [react()],
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
  resolve: {
    dedupe: ["react", "react-dom"],
  },
  build: {
    outDir: "../traderharness/codex/ui/dist",
    emptyOutDir: true,
    cssCodeSplit: false,
    sourcemap: false,
    lib: {
      entry: path.resolve(__dirname, "src/codex/main.tsx"),
      name: "TraderHarnessCodexUI",
      formats: ["iife"],
      fileName: () => "widget.js",
      cssFileName: "style",
    },
  },
});
