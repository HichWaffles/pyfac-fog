// `npm run dev` (in the ui container, see ui/README.md): the pages with hot reload, the APIs from a running host.
// Builds go through build.mjs, one single-file page at a time.
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const host = process.env.HOST_DASHBOARD || "http://127.0.0.1:7901";

export default defineConfig({
  root: "pages",
  plugins: [react()],
  server: { host: "0.0.0.0", port: 5173, proxy: { "/api": host } },
});
