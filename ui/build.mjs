// Builds each page on its own into one self-contained HTML file (scripts and styles inlined): dist/<page>.html.
// The servers (host/server.py, pyfac_fog/control.py) serve a page as a single file, with no asset routes, and the
// laptop page's CSP allows inline code only. A single-file build can't share chunks, hence one build per page.
//   node build.mjs                  every page
//   node build.mjs status           some
import { build } from "vite";
import react from "@vitejs/plugin-react";
import { viteSingleFile } from "vite-plugin-singlefile";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

const here = fileURLToPath(new URL(".", import.meta.url));
const all = ["dashboard", "admin", "join", "status"];
const pages = process.argv.slice(2).length ? process.argv.slice(2) : all;

for (const page of pages) {
  if (!all.includes(page)) throw new Error(`unknown page ${page}: one of ${all.join(", ")}`);
  await build({
    configFile: false,
    root: resolve(here, "pages"),
    base: "./",
    logLevel: "warn",
    plugins: [react(), viteSingleFile({ removeViteModuleLoader: true })],
    css: { postcss: resolve(here, "postcss.config.js") },
    build: {
      outDir: resolve(here, "dist"),
      emptyOutDir: false,
      rollupOptions: { input: resolve(here, "pages", `${page}.html`) },
    },
  });
  console.log(`dist/${page}.html`);
}
