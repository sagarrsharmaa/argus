// @vitest-environment node
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { checkImports, sha256 } from "./build-public.mjs";
import { checkFolder, privateValues } from "./check-public.mjs";

const SECRETS = [["value of SOME_KEY", "hunter2-hunter2"]];
const PYTHON = new Map([["pyodide.mjs", sha256("original")]]);
const VIDEO = "https://video.example/watch";
let folder;
const put = (name, content) => {
  mkdirSync(dirname(join(folder, name)), { recursive: true });
  writeFileSync(join(folder, name), content);
};
const OPTIONS = { secrets: SECRETS, python: PYTHON, video: VIDEO };
const problems = () => checkFolder(folder, { ...OPTIONS, hosting: Buffer.from("{}") }).problems;

beforeEach(() => {
  folder = mkdtempSync(join(tmpdir(), "blackbox-check-"));
  for (const name of ["index.html", "vercel.json", "blackbox.json"]) put(name, "{}");
  put("py/pyodide.mjs", "original");
  put("licences.txt", "typing-extensions 4.15.0, by someone@example.com, https://example.com");
});
afterEach(() => rmSync(folder, { recursive: true }));

it("passes a clean folder, and words that only look like a problem", () => {
  put("assets/index-a1.js", `const task_id = risk_out; // https://react.dev/errors/1 ${VIDEO}`);
  put("blackbox.json", JSON.stringify({ "llm.py": "import anthropic" }));
  expect(problems()).toEqual([]);
});

it.each([
  ["assets/a.js", "x='hunter2-hunter2'", "value of SOME_KEY"],
  ["assets/a.woff2", "hunter2-hunter2", "value of SOME_KEY"],
  ["assets/a.js", "x='sk_abc123'", "secret key prefix"],
  ["assets/a.js", "/Users/someone/x", "home folder path"],
  ["index.html", "someone@example.com", "email address"],
  ["assets/a.js", "fetch('https://example.com')", "outside address"],
  ["assets/a.js", "new WebSocket('wss://example.com')", "outside address"],
  ["assets/a.js", "//# sourceMappingURL=data:x", "source map"],
  ["assets/a.js", "navigator.mediaDevices.getUserMedia()", "voice library"],
  ["assets/a.js.map", "{}", "unexpected file"],
  ["py/other.whl", "{}", "unexpected file"],
  ["py/pyodide.mjs", "changed", "not the original file"],
  [".env", "A=1", "unexpected file"],
])("refuses %s holding %s", (name, content, rule) => {
  put(name, content);
  expect(problems()).toEqual([`${name}: ${rule}`]);
});

// Put together here, so that no scanner takes this file for a leak.
it.each([
  ["ghp_", "a1B2".repeat(9)],
  ["github_pat_", "a1B2_".repeat(8)],
  ["glpat-", "a1B2-".repeat(4)],
  ["AKIA", "A1B2".repeat(4)],
  ["ASIA", "A1B2".repeat(4)],
  ["AIza", "a1B2-".repeat(7)],
  ["xoxb-", "123456789012-abcdef"],
  ["npm_", "a1B2".repeat(9)],
  ["hf_", "a1B2".repeat(9)],
  ["eyJ", `${"a1B2".repeat(4)}.eyJ${"a1B2".repeat(4)}.x`],
])("refuses a token that starts with %s, wherever it is", (start, rest) => {
  for (const name of ["assets/a.js", "licences.txt"]) put(name, `x="${start}${rest}"`);
  put("blackbox.json", JSON.stringify({ "llm.py": `KEY = "${start}${rest}"` }));
  const files = ["assets/a.js", "blackbox.json", "licences.txt"];
  expect(problems().sort()).toEqual(files.map((name) => `${name}: access token`));
});

it("refuses security headers that are not the ones in public-demo", () => {
  put("vercel.json", '{"headers": []}');
  const changed = "vercel.json: not the same as public-demo/vercel.json";
  expect(problems()).toEqual([changed]);
  expect(checkFolder(folder, OPTIONS).problems).toEqual([changed]);
  put("vercel.json", readFileSync(new URL("../public-demo/vercel.json", import.meta.url)));
  expect(checkFolder(folder, OPTIONS).problems).toEqual([]);
});

it("refuses a Python module that is not on the list", () => {
  put("blackbox.json", JSON.stringify({ "voice.py": "" }));
  expect(problems()).toEqual(["blackbox.json: unexpected voice.py"]);
});

it("refuses a build without its security headers or its Python files", () => {
  rmSync(join(folder, "vercel.json"));
  rmSync(join(folder, "py/pyodide.mjs"));
  expect(problems()).toEqual(["vercel.json: missing", "py/pyodide.mjs: missing"]);
});

it("asks for the licence of every version of a package, and looks for secrets there too", () => {
  const python = new Map(["4.15.0", "4.16.0"].map((version) => [`typing_extensions-${version}-py3-none-any.whl`, "x"]));
  const found = checkFolder(folder, { secrets: [], python }).problems;
  expect(found.filter((line) => line.startsWith("licences"))).toEqual(["licences.txt: nothing about typing-extensions 4.16.0"]);
  put("licences.txt", "hunter2-hunter2");
  expect(problems()).toEqual(["licences.txt: value of SOME_KEY"]);
});

it("looks for every value of an .env file, but not for harmless settings or empty ones", () => {
  put(".env", "A_KEY=abc-123\nEMPTY=\nBLACKBOX_SPEED=4\n");
  const values = privateValues([folder]).filter(([rule]) => rule.startsWith("value of"));
  expect(values).toEqual([["value of A_KEY", "abc-123"]]);
});

it("refuses an import that would only fail in the browser", () => {
  const files = { "browser.py": "", "runtime.py": "from blackbox import browser\nfrom blackbox.discover import Search\n" };
  expect(() => checkImports(files)).not.toThrow();
  files["runtime.py"] += "from blackbox.voice import x\n";
  expect(() => checkImports(files)).toThrow("runtime.py imports voice.py");
  expect(() => checkImports({ "a.py": "from blackbox import api as b" })).toThrow("a.py imports api.py");
});
