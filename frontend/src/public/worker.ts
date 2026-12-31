/** Runs the Python shop of this tab. `backend/blackbox/browser.py` is the other side of it. */
import type { loadPyodide as LoadPyodide } from "pyodide";

export interface ToWorker {
  id: number;
  name: string;
  /** JSON, exactly as the server would get it. */
  body: string;
  proposal: string;
}

export type FromWorker =
  | { type: "progress"; loaded: number }
  | { type: "ready" }
  | { type: "state"; state: string }
  | { type: "reply"; id: number; reply: string }
  /** The shop did not start, or it ended. The reason is in the console. */
  | { type: "failed" };

interface Shop {
  answer(name: string, body: string, proposal: string): string;
}

/** The page's TypeScript setup knows windows, not workers. This is all that is used of one. */
const scope = self as unknown as {
  location: Location;
  fetch: typeof fetch;
  postMessage(message: FromWorker): void;
  onmessage: ((event: MessageEvent<ToWorker>) => void) | null;
};

const PYTHON = new URL("/py/", scope.location.href).href;
const SOURCE = "/shop";
const REPORT_BYTES = 100_000;

const fail = (cause: unknown) => {
  console.error("BLACKBOX stopped:", cause);
  scope.postMessage({ type: "failed" });
};

/**
 * Pyodide fetches its files itself, so this is the only place where they can be counted. It also
 * waits for ever when one of them is missing, so that is told from here.
 */
function watchDownloads(): void {
  const plain = scope.fetch.bind(scope);
  let loaded = 0;
  let reported = 0;
  scope.fetch = async (...request) => {
    let response: Response;
    try {
      response = await plain(...request);
      if (!response.ok) throw new Error(`a file could not be loaded (status ${response.status})`);
    } catch (error) {
      fail(error);
      throw error;
    }
    if (!response.body) return response;
    const counter = new TransformStream<Uint8Array<ArrayBuffer>, Uint8Array<ArrayBuffer>>({
      transform(chunk, out) {
        loaded += chunk.byteLength;
        if (loaded - reported >= REPORT_BYTES) {
          reported = loaded;
          scope.postMessage({ type: "progress", loaded });
        }
        out.enqueue(chunk);
      },
    });
    return new Response(response.body.pipeThrough(counter), response);
  };
}

async function start(): Promise<Shop> {
  watchDownloads();
  const [{ loadPyodide }, source] = await Promise.all([
    import(/* @vite-ignore */ `${PYTHON}pyodide.mjs`) as Promise<{ loadPyodide: typeof LoadPyodide }>,
    fetch(new URL("/blackbox.json", scope.location.href)),
  ]);
  const modules = (await source.json()) as Record<string, string>;
  const python = await loadPyodide({ indexURL: PYTHON, packages: ["pydantic"] });
  python.FS.mkdirTree(`${SOURCE}/blackbox`);
  for (const [name, text] of Object.entries(modules)) python.FS.writeFile(`${SOURCE}/blackbox/${name}`, text);
  python.runPython(`import sys; sys.path.insert(0, "${SOURCE}")`);
  const send = (state: string) => scope.postMessage({ type: "state", state });
  return python.pyimport("blackbox.browser").start(send, () => fail("the simulation ended"));
}

const started = start();
started.then(() => scope.postMessage({ type: "ready" }), fail);

scope.onmessage = async ({ data }) => {
  let shop: Shop;
  try {
    shop = await started;
  } catch {
    return; // the page was told already
  }
  try {
    scope.postMessage({ type: "reply", id: data.id, reply: shop.answer(data.name, data.body, data.proposal) });
  } catch (error) {
    fail(error); // browser.py answers every error of its own, so Python itself is broken
  }
};
