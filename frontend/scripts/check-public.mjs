/**
 * Fails if the public build holds anything that must stay private. Run by `make public`.
 * It names the file and the rule, and never prints what it found, because that could be a secret.
 *
 * Usage: node scripts/check-public.mjs [folder]
 */
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { homedir, userInfo } from "node:os";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parseEnv } from "node:util";
import { MODULES, OUT, pythonFiles, sha256 } from "./build-public.mjs";

const FRONTEND = fileURLToPath(new URL("..", import.meta.url));
const ROOT = join(FRONTEND, "..");

/** Everything the build is meant to contain, besides py/. A source map or a log is refused. */
const EXPECTED = [
  /^(index\.html|vercel\.json|blackbox\.json|licences\.txt)$/,
  /^assets\/[\w.-]+\.(js|css|woff2?)$/,
];
const NEEDED = ["index.html", "vercel.json", "blackbox.json", "licences.txt"];
/** Files of our own. Those in py/ are other people's and must be unchanged instead. */
const TEXT = /^[^/]+$|^assets\/.*\.(js|css)$/;
/** Names its authors with their addresses. Private values are looked for in it all the same. */
const NOTICES = "licences.txt";
const HOSTING = "vercel.json";

/** These choose how the server runs. They are no secrets, and values like "4" are everywhere. */
const HARMLESS_SETTINGS = new Set(["BLACKBOX_PROVIDER", "BLACKBOX_MODEL", "BLACKBOX_SPEED", "BLACKBOX_PORT"]);

/** What the keys of common services look like: GitHub, GitLab, AWS, Google, Slack, npm, Hugging Face. */
const TOKEN = new RegExp(
  "(?<![A-Za-z0-9])(" +
    [
      "gh[a-z]_[A-Za-z0-9]{16,}",
      "github_pat_\\w{16,}",
      "glpat-[\\w-]{16,}",
      "A[KS]IA[A-Z0-9]{16}",
      "AIza[\\w-]{30,}",
      "xox[a-z]-[\\w-]{10,}",
      "npm_[A-Za-z0-9]{30,}",
      "hf_[A-Za-z0-9]{30,}",
      "eyJ[\\w-]{10,}\\.eyJ[\\w-]{10,}", // a signed login token (JWT)
    ].join("|") +
    ")",
);

/** [rule, pattern] */
const KEYS = [
  ["access token", TOKEN],
  ["private key", /BEGIN [A-Z ]*PRIVATE KEY/],
];
const PATTERNS = [
  ...KEYS,
  ["secret key prefix", /\b[sp]k[_-][A-Za-z0-9]/],
  ["home folder path", /\/Users\/|\/home\/\w|[A-Z]:\\+Users\\/],
  ["email address", /[\w.+-]+@[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}/],
  ["source map", /sourceMappingURL=/],
  ["voice library", /pipecat|getUserMedia/i],
];
// react.dev is in React's error texts, w3.org names XML formats and vercel.json names its schema.
// None of them is ever requested.
const KNOWN_ADDRESSES = ["https://react.dev/", "http://www.w3.org/", "https://openapi.vercel.sh/"];

const listFiles = (folder) =>
  readdirSync(folder, { recursive: true })
    .map((name) => join(folder, name))
    .filter((path) => statSync(path).isFile());

function gitSetting(name) {
  try {
    return execFileSync("git", ["config", name], { cwd: ROOT, encoding: "utf8" }).trim();
  } catch {
    return ""; // no git, or not set
  }
}

/** Private values as [rule, value]. Read from every .env file, this process and this computer. */
export function privateValues(folders = [ROOT, FRONTEND]) {
  const values = [];
  const names = new Set();
  for (const folder of folders) {
    for (const file of readdirSync(folder)) {
      if (!/^\.env(\.|$)/.test(file)) continue;
      for (const [name, value] of Object.entries(parseEnv(readFileSync(join(folder, file), "utf8")))) {
        names.add(name);
        // .env.example is public and only says which names to look for.
        if (file !== ".env.example") values.push([name, value]);
      }
    }
  }
  for (const name of names) values.push([name, process.env[name] ?? ""]);
  return [
    ...values
      .filter(([name]) => !HARMLESS_SETTINGS.has(name))
      .map(([name, value]) => [`value of ${name}`, value.trim()]),
    ["home folder path", homedir()],
    ["user name", userInfo().username],
    ["name in git", gitSetting("user.name")],
    ["email in git", gitSetting("user.email")],
  ].filter(([, value]) => value !== "");
}

/**
 * `python` maps the name of every file in py/ to its hash. `video` is the one link allowed.
 * `hosting` is the content that vercel.json must have.
 */
export function checkFolder(
  folder,
  {
    secrets = privateValues(),
    python = pythonFiles(),
    video = "",
    hosting = readFileSync(join(FRONTEND, "public-demo", HOSTING)),
  } = {},
) {
  const problems = [];
  const files = listFiles(folder);
  const addresses = video ? [...KNOWN_ADDRESSES, video] : KNOWN_ADDRESSES;
  for (const path of files) {
    const name = relative(folder, path).split(sep).join("/");
    const content = readFileSync(path);
    const hash = name.startsWith("py/") ? python.get(name.slice(3)) : undefined;
    if (!hash && !EXPECTED.some((pattern) => pattern.test(name))) problems.push(`${name}: unexpected file`);
    if (hash && sha256(content) !== hash) problems.push(`${name}: not the original file`);
    for (const [rule, value] of secrets) if (content.includes(value)) problems.push(`${name}: ${rule}`);
    if (!TEXT.test(name)) continue;
    const text = content.toString("utf8");
    const patterns = name === NOTICES ? KEYS : PATTERNS;
    for (const [rule, pattern] of patterns) if (pattern.test(text)) problems.push(`${name}: ${rule}`);
    if (name === NOTICES) continue;
    const found = text.match(/(https?|wss?):\/\/[^\s"'`<>\\]+/g) ?? [];
    if (!found.every((address) => addresses.some((known) => address.startsWith(known)))) {
      problems.push(`${name}: outside address`);
    }
  }
  for (const needed of [...NEEDED, ...[...python.keys()].map((name) => `py/${name}`)]) {
    if (!existsSync(join(folder, needed))) problems.push(`${needed}: missing`);
  }
  // It holds the security headers.
  if (existsSync(join(folder, HOSTING)) && !readFileSync(join(folder, HOSTING)).equals(hosting)) {
    problems.push(`${HOSTING}: not the same as public-demo/${HOSTING}`);
  }
  if (existsSync(join(folder, NOTICES))) {
    // A new version of a package can come with another licence, so somebody has to look.
    const notices = readFileSync(join(folder, NOTICES), "utf8");
    for (const wheel of [...python.keys()].filter((name) => name.endsWith(".whl"))) {
      const [name, version] = wheel.split("-");
      const title = `${name.replaceAll("_", "-")} ${version}`;
      if (!notices.includes(title)) problems.push(`${NOTICES}: nothing about ${title}`);
    }
  }
  if (existsSync(join(folder, "blackbox.json"))) {
    const modules = Object.keys(JSON.parse(readFileSync(join(folder, "blackbox.json"), "utf8")));
    for (const name of modules) if (!MODULES.includes(name)) problems.push(`blackbox.json: unexpected ${name}`);
  }
  return { problems, checked: files.length };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { problems, checked } = checkFolder(process.argv[2] ?? OUT, { video: process.env.PUBLIC_VIDEO_URL?.trim() });
  if (problems.length > 0) {
    console.error(`The public build is NOT safe to publish:\n${problems.map((line) => `  ${line}`).join("\n")}`);
    process.exit(1);
  }
  console.log(`Leak check passed: ${checked} files.`);
}
