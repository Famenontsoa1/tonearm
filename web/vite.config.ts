import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The Python server (src/tonearm/server/, `tonearm web`) serves the API. In development Vite
// forwards /api to it (no changeOrigin: the server refuses cross-origin requests). 8710 is the server's default port.
const api = process.env.TONEARM_API ?? "http://127.0.0.1:8710";

export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": api } },
  build: { outDir: "dist", assetsInlineLimit: 0 },
});
