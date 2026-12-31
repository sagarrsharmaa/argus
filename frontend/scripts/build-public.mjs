/**
 * Builds the public copy of BLACKBOX into dist-public: static files, no server. Run by
 * `make public`, which then checks the folder with check-public.mjs. Nothing is uploaded.
 *
 * PUBLIC_VIDEO_URL (optional) adds a link to a video of the full version.
 */
import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "vite";

const FRONTEND = fileURLToPath(new URL("..", import.meta.url));
const SOURCE = join(FRONTEND, "../backend/blackbox");
const PYODIDE = join(FRONTEND, "node_modules/pyodide");
const CACHE = join(FRONTEND, "node_modules/.cache/blackbox-public");
const PAGE = join(FRONTEND, "public-demo");
export const OUT =join(FRONTEND, "dist-public");

/** The only Python files that are published. browser.py replaces discover.py. */
export const MODULES = [
  "__init__", "browser", "case", "casework", "catalog", "checks", "config", "engine", "evidence",
  "fixes", "flagship", "investigator", "lab", "live", "llm", "metrics", "recorder", "runtime",
  "schemas", "score", "settings",
].map((name) => `${name}.py`);
const REPLACED = ["discover.py"];

/** From the npm package, whose content pnpm-lock.yaml pins. */
const CORE = ["pyodide.mjs", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"];
/** What pydantic needs. These are not in the npm package, and PyPI has other builds of them. */
const PACKAGES = ["pydantic", "pydantic-core", "typing-extensions", "typing-inspection", "annotated-types"];

export const sha256 = (content) => createHash("sha256").update(content).digest("hex");

/** File name and expected SHA-256 of everything in py/. */
export function pythonFiles() {
  const lock = JSON.parse(readFileSync(join(PYODIDE, "pyodide-lock.json"), "utf8"));
  return new Map([
    ...CORE.map((name) => [name, sha256(readFileSync(join(PYODIDE, name)))]),
    ...PACKAGES.map((name) => [lock.packages[name].file_name, lock.packages[name].sha256]),
  ]);
}

/** The path of a file that has exactly this hash. A wheel is downloaded once and then kept. */
async function fetched(name, hash, version) {
  if (CORE.includes(name)) return join(PYODIDE, name);
  const path = join(CACHE, name);
  if (existsSync(path) && sha256(readFileSync(path)) === hash) return path;
  const url = `https://cdn.jsdelivr.net/pyodide/v${version}/full/${name}`;
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url} answered with status ${response.status}`);
  const content = Buffer.from(await response.arrayBuffer());
  if (sha256(content) !== hash) throw new Error(`${name} does not have the hash in pyodide-lock.json`);
  mkdirSync(CACHE, { recursive: true });
  writeFileSync(path, content);
  return path;
}

/** Refuses an import of a module that is not published, which would only fail in the browser. */
export function checkImports(sources) {
  for (const [name, text] of Object.entries(sources)) {
    const imported = [...text.matchAll(/^\s*(?:from|import) blackbox\.(\w+)/gm)].map((found) => found[1]);
    for (const [, names] of text.matchAll(/^\s*from blackbox import (.+)$/gm)) {
      imported.push(...names.split(",").map((part) => part.trim().split(" ")[0]));
    }
    for (const file of imported.map((module) => `${module}.py`)) {
      if (!(file in sources) && !REPLACED.includes(file)) {
        throw new Error(`${name} imports ${file}, which is not in the list of published modules`);
      }
    }
  }
}

function videoUrl() {
  const text = process.env.PUBLIC_VIDEO_URL?.trim();
  if (!text) return "";
  const url = new URL(text);
  if (url.protocol !== "https:") throw new Error("PUBLIC_VIDEO_URL must start with https://");
  return url.href;
}

async function main() {
  const { version } = JSON.parse(readFileSync(join(PYODIDE, "package.json"), "utf8"));
  const python = [];
  for (const [name, hash] of pythonFiles()) python.push([name, await fetched(name, hash, version)]);
  const sources = Object.fromEntries(MODULES.map((name) => [name, readFileSync(join(SOURCE, name), "utf8")]));
  checkImports(sources);
  const shop = JSON.stringify(sources);

  // The two scripts are imported and not fetched, so the page cannot count them.
  const counted = python.filter(([name]) => !/\.m?js$/.test(name)).map(([, path]) => readFileSync(path).length);
  const bytes = counted.reduce((sum, size) => sum + size, Buffer.byteLength(shop));
  await build({
    configFile: join(FRONTEND, "vite.public.config.ts"),
    root: PAGE,
    define: {
      "import.meta.env.VITE_DOWNLOAD_BYTES": JSON.stringify(String(bytes)),
      "import.meta.env.VITE_VIDEO_URL": JSON.stringify(videoUrl()),
    },
    build: { outDir: OUT },
  });

  mkdirSync(join(OUT, "py"));
  for (const [name, path] of python) copyFileSync(path, join(OUT, "py", name));
  writeFileSync(join(OUT, "blackbox.json"), shop);
  for (const name of ["vercel.json", "licences.txt"]) copyFileSync(join(PAGE, name), join(OUT, name));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main();
