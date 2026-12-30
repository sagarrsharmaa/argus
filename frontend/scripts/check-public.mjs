/**
 * Fails if the public build holds anything that must stay private. Run by `pnpm build:public`.
 * It names the file and the rule, and never prints what it found, because that could be a secret.
 *
 * Usage: node scripts/check-public.mjs [folder]
 */
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { homedir, userInfo } from "node:os";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parseEnv } from "node:util";

const FRONTEND = fileURLToPath(new URL("..", import.meta.url));
const ROOT = join(FRONTEND, "..");
const TEXT = /\.(html|js|css|json)$/;

/** Everything the build is meant to contain. A source map, a log or a capture file is refused. */
const EXPECTED = [
  /^index\.html$/,
  /^vercel\.json$/,
  /^assets\/[\w.-]+\.(js|css|woff2?)$/,
  /^data\/(index|evaluation)\.json$/,
  /^data\/(incidents|runs)\/[\w-]+\.json$/,
];

/** These two choose the model, and the page names the model on purpose. */
const PUBLISHED_SETTINGS = new Set(["ARGUS_PROVIDER", "ARGUS_MODEL"]);

/** [rule, pattern, files it applies to] */
const PATTERNS = [
  ["secret key prefix", /\b[sp]k[_-][A-Za-z0-9]/, TEXT],
  ["home folder path", /\/Users\/|\/home\/\w/, TEXT],
  ["email address", /[\w.+-]+@[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}/, TEXT],
  ["voice service", /cortex|voqalize|pipecat|getUserMedia/i, TEXT],
  ["server call", /\/api\//, TEXT],
  ["fixture data", /FIXTURE:|"fixture":true/, TEXT],
  ["dataset label", /flow=(From|To|Background|Normal)|(From|To)-(Botnet|Normal|Background)/, TEXT],
  ["dataset label", /Botnet|Normal|Background/, /^data\/incidents\//],
  // react.dev is in React's error texts and w3.org names XML formats. Neither is ever requested.
  ["outside address", /https?:\/\/(?!react\.dev\/|www\.w3\.org\/)/, /\.(html|js|css)$/],
];

function listFiles(folder) {
  return readdirSync(folder, { recursive: true })
    .map((name) => join(folder, name))
    .filter((path) => statSync(path).isFile());
}

/** Private values as [rule, value]. Read from every .env file and from this process. */
function privateValues() {
  const values = [];
  const names = new Set();
  for (const folder of [ROOT, FRONTEND]) {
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
      .filter(([name, value]) => value.trim() !== "" && !PUBLISHED_SETTINGS.has(name))
      .map(([name, value]) => [`value of ${name}`, value.trim()]),
    ["home folder path", homedir()],
    ["user name", userInfo().username],
  ];
}

export function checkFolder(folder, secrets = privateValues()) {
  const problems = [];
  const files = listFiles(folder);
  for (const path of files) {
    const name = relative(folder, path).split(sep).join("/");
    if (!EXPECTED.some((pattern) => pattern.test(name))) problems.push(`${name}: unexpected file`);
    const content = readFileSync(path);
    const text = content.toString("utf8");
    for (const [rule, value] of secrets) if (content.includes(value)) problems.push(`${name}: ${rule}`);
    for (const [rule, pattern, applies] of PATTERNS) {
      if (applies.test(name) && pattern.test(text)) problems.push(`${name}: ${rule}`);
    }
  }
  for (const needed of ["index.html", "vercel.json", "data/index.json", "data/evaluation.json"]) {
    if (!existsSync(join(folder, needed))) problems.push(`${needed}: missing`);
  }
  return { problems, checked: files.length };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { problems, checked } = checkFolder(process.argv[2] ?? join(FRONTEND, "dist-public"));
  if (problems.length > 0) {
    console.error(`The public build is NOT safe to publish:\n${problems.map((line) => `  ${line}`).join("\n")}`);
    process.exit(1);
  }
  console.log(`Leak check passed: ${checked} files.`);
}
