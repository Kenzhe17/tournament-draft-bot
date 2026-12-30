// Post-build step for the FastAPI presence service integration.
//
// The app is built with vite base "/" so the TanStack prerenderer (vite
// preview) can fetch the SPA shell. FastAPI serves the editor under /editor,
// so every absolute "/assets/..." URL emitted into HTML/CSS/JS is rewritten
// to "/editor/assets/..." here, before the files are copied to
// presence/web/editor.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const PUBLIC_DIR = fileURLToPath(new URL("../.output/public", import.meta.url));
const TEXT_EXTENSIONS = new Set([".html", ".css", ".js", ".mjs"]);
// "/assets/" not already preceded by "/editor" (idempotent).
const ASSET_URL = /(?<!\/editor)\/assets\//g;

function* walk(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) yield* walk(path);
    else yield path;
  }
}

let rewritten = 0;
for (const file of walk(PUBLIC_DIR)) {
  if (!TEXT_EXTENSIONS.has(file.slice(file.lastIndexOf(".")))) continue;
  const before = readFileSync(file, "utf8");
  const after = before.replace(ASSET_URL, "/editor/assets/");
  if (after !== before) {
    writeFileSync(file, after);
    rewritten++;
    console.log(`rewrote asset base: ${file}`);
  }
}
console.log(`postbuild: ${rewritten} file(s) updated`);
