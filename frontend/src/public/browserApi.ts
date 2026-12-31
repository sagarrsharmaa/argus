import type { BreakRequest, ControlAction, Health, Proposal, ShopState, SystemInfo } from "../contract";
import { ApiError, type Api } from "../data/api";
import type { FromWorker, ToWorker } from "./worker";

/** loading: `loaded` bytes have arrived. failed: it never ran. stopped: it ran and then ended. */
export type Boot =
  | { status: "loading"; loaded: number }
  | { status: "ready" }
  | { status: "failed" }
  | { status: "stopped" };

/** Less than the silence after which useShop gives up. A long calculation sends nothing meanwhile. */
export const REPEAT_MS = 2000;
/** This many repeats without a word from a running shop, two minutes, mean that it is dead. */
export const MAX_REPEATS = 60;
/** Every bit of progress starts it again. Python itself needs 20 seconds to start in Firefox. */
export const START_SILENCE_MS = 120_000;
/** After this long out of sight nobody is watching, so offers that run out are not tested again. */
export const HIDDEN_MS = 60_000;

interface Waiting {
  resolve(body: unknown): void;
  reject(error: ApiError): void;
}

/** The server's API, answered by the shop in this tab. `onBoot` is told how starting it goes. */
export function browserApi(worker: Worker, onBoot: (boot: Boot) => void): Api {
  const waiting = new Map<number, Waiting>();
  let last: ShopState | null = null;
  let listener: ((state: ShopState) => void) | null = null;
  let sent = 0;
  let repeats = 0;
  let ready = false;
  let over = false;

  const gone = () => new ApiError("unreachable", "The shop in this tab has stopped.", 0);
  const end = () => {
    if (over) return;
    over = true;
    clearTimeout(starting);
    clearTimeout(hiding);
    document.removeEventListener("visibilitychange", look);
    worker.terminate();
    for (const { reject } of waiting.values()) reject(gone());
    waiting.clear();
    onBoot({ status: ready ? "stopped" : "failed" });
  };

  let starting = setTimeout(end, START_SILENCE_MS);

  worker.onerror = end;
  worker.onmessage = ({ data }: MessageEvent<FromWorker>) => {
    if (over) return;
    repeats = 0;
    switch (data.type) {
      case "progress":
        clearTimeout(starting);
        starting = setTimeout(end, START_SILENCE_MS);
        onBoot({ status: "loading", loaded: data.loaded });
        break;
      case "ready":
        clearTimeout(starting);
        ready = true;
        onBoot({ status: "ready" });
        break;
      case "state":
        last = JSON.parse(data.state) as ShopState;
        listener?.(last);
        break;
      case "reply": {
        const caller = waiting.get(data.id);
        waiting.delete(data.id);
        const { status, body } = JSON.parse(data.reply);
        if (status === 200) caller?.resolve(body);
        else caller?.reject(new ApiError(body.error.code, body.error.message, status));
        break;
      }
      case "failed":
        end();
    }
  };

  const call = <T>(name: string, body: unknown = {}, proposal = "") =>
    new Promise<T>((resolve, reject) => {
      if (over) return reject(gone());
      sent += 1;
      waiting.set(sent, { resolve: resolve as Waiting["resolve"], reject });
      worker.postMessage({ id: sent, name, body: JSON.stringify(body), proposal } satisfies ToWorker);
    });

  let hiding: ReturnType<typeof setTimeout> | undefined;
  let watched = true;
  const watch = (now: boolean) => {
    if (now === watched) return;
    watched = now;
    call(now ? "shown" : "hidden").catch(() => {}); // it only fails if the shop is gone, which is told
  };
  const look = () => {
    clearTimeout(hiding);
    if (document.hidden) hiding = setTimeout(() => watch(false), HIDDEN_MS);
    else watch(true);
  };
  document.addEventListener("visibilitychange", look);
  look();

  const api = {
    health: () => call<Health>("health"),
    system: () => call<SystemInfo>("system"),
    control: (action: ControlAction) => call("control", { action }),
    break: (request: BreakRequest) => call("break", request),
    investigate: () => call("investigate"),
    /** Always refused, in words for the person who asked: a tab has no processes to search with. */
    discover: (action: "start" | "stop") => call("discover", { action }),
    decide: (decision: "approve" | "decline", { id, run_id, revision }: Proposal) =>
      call(decision, { run_id, revision }, id),
    stream(onState: (state: ShopState) => void) {
      listener = onState;
      if (last) onState(last);
      const repeat = setInterval(() => {
        if (over || !last) return;
        repeats += 1;
        // A paused shop has nothing to say. Counting repeats, not time, survives a closed laptop.
        if (last.running && repeats > MAX_REPEATS) end();
        else onState(last);
      }, REPEAT_MS);
      return () => {
        clearInterval(repeat);
        if (listener === onState) listener = null;
      };
    },
  };
  return api;
}
