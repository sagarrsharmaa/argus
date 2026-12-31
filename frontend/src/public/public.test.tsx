import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ShopState } from "../contract";
import { SILENCE_MS } from "../data/useShop";
import { CASE, HEALTH, HEALTHY, SYSTEM } from "../mockApi";
import { browserApi, HIDDEN_MS, MAX_REPEATS, REPEAT_MS, START_SILENCE_MS, type Boot } from "./browserApi";
import type { FromWorker, ToWorker } from "./worker";

class FakeWorker {
  static last: FakeWorker;
  onmessage: ((event: MessageEvent<FromWorker>) => void) | null = null;
  onerror: (() => void) | null = null;
  sent: ToWorker[] = [];
  terminate = vi.fn();
  constructor() {
    FakeWorker.last = this;
  }
  postMessage(message: ToWorker) {
    this.sent.push(message);
  }
  say(data: FromWorker) {
    this.onmessage?.({ data } as MessageEvent<FromWorker>);
  }
  state(state: ShopState) {
    this.say({ type: "state", state: JSON.stringify(state) });
  }
  reply(status: number, body: unknown) {
    this.say({ type: "reply", id: this.sent.at(-1)!.id, reply: JSON.stringify({ status, body }) });
  }
}

const connect = () => {
  const worker = new FakeWorker();
  const boots: Boot[] = [];
  return { worker, boots, api: browserApi(worker as unknown as Worker, (boot) => boots.push(boot)) };
};

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("sends a decision for exactly the offer on the screen", async () => {
  const { worker, api } = connect();
  const answer = api.decide("approve", CASE.proposal!);
  const { id, run_id, revision } = CASE.proposal!;
  expect(worker.sent).toEqual([
    { id: 1, name: "approve", body: JSON.stringify({ run_id, revision }), proposal: id },
  ]);
  worker.reply(200, {});
  await expect(answer).resolves.toEqual({});
});

it("turns a refusal into the same error as the server's", async () => {
  const { worker, api } = connect();
  const answer = api.investigate();
  worker.reply(409, { error: { code: "no_incident", message: "Nothing to find." } });
  await expect(answer).rejects.toMatchObject({
    name: "ApiError", code: "no_incident", message: "Nothing to find.", status: 409,
  });
});

it("repeats the last state before the page gives up on it, until it is stopped", () => {
  const { worker, api } = connect();
  const onState = vi.fn();
  worker.state(HEALTHY);
  const stop = api.stream(onState, () => {});
  expect(REPEAT_MS).toBeLessThan(SILENCE_MS);
  expect(onState).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(REPEAT_MS * 3);
  expect(onState).toHaveBeenCalledTimes(4);
  expect(onState).toHaveBeenLastCalledWith(HEALTHY);
  stop();
  vi.advanceTimersByTime(REPEAT_MS * 3);
  worker.state(HEALTHY);
  expect(onState).toHaveBeenCalledTimes(4);
});

it("does not show a dead shop as a live one", async () => {
  const { worker, boots, api } = connect();
  worker.say({ type: "ready" });
  worker.state(HEALTHY);
  const onState = vi.fn();
  api.stream(onState, () => {});
  const waiting = api.control("pause");
  vi.advanceTimersByTime(REPEAT_MS * (MAX_REPEATS + 1));
  expect(boots).toEqual([{ status: "ready" }, { status: "stopped" }]);
  expect(worker.terminate).toHaveBeenCalledOnce();
  await expect(waiting).rejects.toMatchObject({ code: "unreachable" });
  await expect(api.investigate()).rejects.toMatchObject({ code: "unreachable" });
});

it("lets a paused shop be silent for as long as it likes", () => {
  const { worker, boots, api } = connect();
  worker.say({ type: "ready" });
  worker.state({ ...HEALTHY, running: false });
  api.stream(() => {}, () => {});
  vi.advanceTimersByTime(REPEAT_MS * MAX_REPEATS * 3);
  expect(boots).toEqual([{ status: "ready" }]);
});

it("tells once that the worker did not start", () => {
  const { worker, boots } = connect();
  worker.onerror?.();
  worker.say({ type: "failed" });
  expect(boots).toEqual([{ status: "failed" }]);
});

it("counts as watching until the tab was hidden for long", () => {
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const { worker } = connect();
  worker.say({ type: "ready" });
  const names = () => worker.sent.map(({ name }) => name);
  const turn = (now: boolean) => {
    hidden.mockReturnValue(now);
    document.dispatchEvent(new Event("visibilitychange"));
  };
  turn(true);
  vi.advanceTimersByTime(HIDDEN_MS - 1);
  turn(false);
  vi.advanceTimersByTime(HIDDEN_MS);
  expect(names()).toEqual([]);
  turn(true);
  vi.advanceTimersByTime(HIDDEN_MS);
  expect(names()).toEqual(["hidden"]);
  turn(false);
  expect(names()).toEqual(["hidden", "shown"]);
  hidden.mockRestore();
});

it("gives up on a start that says nothing for long, but not on a slow one", () => {
  const { worker, boots } = connect();
  vi.advanceTimersByTime(START_SILENCE_MS - 1);
  worker.say({ type: "progress", loaded: 5 });
  vi.advanceTimersByTime(START_SILENCE_MS - 1);
  expect(boots).toEqual([{ status: "loading", loaded: 5 }]);
  vi.advanceTimersByTime(1);
  expect(boots.at(-1)).toEqual({ status: "failed" });

  const other = connect();
  other.worker.say({ type: "ready" });
  vi.advanceTimersByTime(START_SILENCE_MS * 2);
  expect(other.boots).toEqual([{ status: "ready" }]);
});

const open = async () => {
  vi.resetModules();
  vi.stubGlobal("Worker", FakeWorker);
  document.body.innerHTML = '<div id="root"></div>';
  await act(() => import("./main"));
  return FakeWorker.last;
};
const NOTE = /Public copy: your own practice shop, running in this tab. Fixed rules, no AI, no voice./;

it("shows how the loading goes, and then the shop", async () => {
  vi.useRealTimers();
  const worker = await open();
  screen.getByText(NOTE);
  screen.getByRole("progressbar");
  act(() => worker.state(HEALTHY));
  act(() => worker.say({ type: "ready" }));
  expect(worker.sent.map(({ name }) => name).slice(0, 2)).toEqual(["system", "health"]);
  await act(async () => {
    for (const { id, name } of worker.sent) {
      const body = name === "system" ? SYSTEM : HEALTH;
      worker.say({ type: "reply", id, reply: JSON.stringify({ status: 200, body }) });
    }
  });
  expect(screen.queryByRole("progressbar")).toBeNull();
  screen.getByText("Simulated shop. Nothing real is touched.");
  screen.getByText(NOTE);
});

it("says that it could not start, without a hint about a server", async () => {
  vi.useRealTimers();
  const worker = await open();
  act(() => worker.say({ type: "failed" }));
  expect(screen.getByRole("alert").textContent).toMatch(/could not start in this browser/);
  screen.getByRole("button", { name: "Try again" });
  screen.getByText(NOTE);
  expect(document.body.textContent).not.toMatch(/server/i);
});
