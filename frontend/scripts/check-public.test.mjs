// @vitest-environment node
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { checkFolder } from "./check-public.mjs";

const SECRETS = [["value of SOME_KEY", "hunter2-hunter2"]];
let folder;
const put = (name, content) => {
  mkdirSync(dirname(join(folder, name)), { recursive: true });
  writeFileSync(join(folder, name), content);
};
const problems = () => checkFolder(folder, SECRETS).problems;

beforeEach(() => {
  folder = mkdtempSync(join(tmpdir(), "argus-check-"));
  for (const name of ["index.html", "vercel.json", "data/index.json", "data/evaluation.json"]) put(name, "{}");
});
afterEach(() => rmSync(folder, { recursive: true }));

it("passes a clean folder, and words that only look like a key", () => {
  put("assets/index-a1.js", "const task_id = risk_out; // https://react.dev/errors/1");
  expect(problems()).toEqual([]);
});

it.each([
  ["assets/a.js", "x='hunter2-hunter2'", "value of SOME_KEY"],
  ["assets/a.woff2", "hunter2-hunter2", "value of SOME_KEY"],
  ["assets/a.js", "x='sk_abc123'", "secret key prefix"],
  ["data/runs/a.json", "/Users/someone/x", "home folder path"],
  ["data/runs/a.json", "someone@example.com", "email address"],
  ["assets/a.js", "fetch('/api/health')", "server call"],
  ["assets/a.js", "fetch('https://example.com')", "outside address"],
  ["assets/a.js", "CORTEX_URL", "voice service"],
  ["data/runs/a.json", "flow=From-Botnet-V43", "dataset label"],
  ["data/incidents/a.json", "Botnet", "dataset label"],
  ["data/audit.jsonl", "{}", "unexpected file"],
  ["assets/a.js.map", "{}", "unexpected file"],
])("refuses %s holding %s", (name, content, rule) => {
  put(name, content);
  expect(problems()).toEqual([`${name}: ${rule}`]);
});

it("refuses a build without its recordings or its security headers", () => {
  rmSync(join(folder, "vercel.json"));
  rmSync(join(folder, "data/index.json"));
  expect(problems()).toEqual(["vercel.json: missing", "data/index.json: missing"]);
});
