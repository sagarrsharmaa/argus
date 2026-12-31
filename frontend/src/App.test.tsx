import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { Discovery, ShopState, SystemInfo, Weakness } from "./contract";
import { ApiError, type Api } from "./data/api";
import { RETRY_MS, SILENCE_MS } from "./data/useShop";
import { COLLAPSED, HEALTH, HEALTHY, mockApi, SYSTEM, WATCH, withCase } from "./mockApi";
import { ANNOUNCE_MS } from "./panels/Headline";
import { startVoice, type VoiceCallbacks } from "./panels/voiceSession";

vi.mock("./panels/voiceSession", async (original) => ({
  ...(await original<typeof import("./panels/voiceSession")>()),
  startVoice: vi.fn(),
}));

beforeEach(() => {
  vi.useFakeTimers();
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
    this.dispatchEvent(new Event("close"));
  };
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.mocked(startVoice).mockReset();
});

const settle = (ms = 0) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
async function mount(change: Partial<Api> = {}, state: ShopState | null = HEALTHY) {
  const api = mockApi(change);
  render(<App api={api} />);
  await settle();
  if (state) act(() => api.send(state));
  return api;
}
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const click = (element: HTMLElement) => act(async () => void fireEvent.click(element));
/** Opens the menu and presses something in it. */
const more = async (name: string) => {
  await click(button("More"));
  await click(button(name));
};
const details = () => click(screen.getByText("Show details"));
const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
/** The sentence below the title. */
const says = () => document.querySelector(".say > p:not(.sr-only)")!.textContent;
const orders = () => ({
  all: document.querySelectorAll(".order").length,
  lost: document.querySelectorAll(".order--lost").length,
});

describe("what a stranger sees", () => {
  it("says what this is for, that it is simulated, and what happens now", async () => {
    await mount();
    expect(screen.getByText(/^Online shops can crash on a busy night and stay down\. BLACKBOX breaks a practice shop/)).toBeTruthy();
    expect(screen.getByText("Simulated shop. Nothing real is touched.")).toBeTruthy();
    expect(heading()).toBe("The shop is working.");
    expect(screen.getByText("10 of 10 orders get through")).toBeTruthy();
    expect(orders()).toEqual({ all: 10, lost: 0 });
    expect(document.querySelector("details")!.open).toBe(false);
  });

  it("shows a shop that stays down after the problems end", async () => {
    await mount({}, COLLAPSED);
    expect(heading()).toBe("The two problems are over, but the shop is still stuck. Why?");
    expect(screen.getByText("0 of 10 orders get through")).toBeTruthy();
    expect(orders()).toEqual({ all: 10, lost: 10 });
    await details();
    expect(button(/^Orders/).textContent).toMatch(/Overloaded.*4,000.*the line is full/);
    expect(button(/^Orders/).className).toContain("node--overloaded");
    expect(screen.getByText("1,600 repeats/s")).toBeTruthy();
    expect(screen.getByText("We broke it")).toBeTruthy();
    expect(screen.getByText("It ended")).toBeTruthy();
  });

  it("opens no step before there is something to show in it", async () => {
    await mount();
    const steps = [...document.querySelectorAll<HTMLButtonElement>(".rail button")];
    expect(steps.map((step) => [step.textContent, step.disabled])).toEqual([
      ["Break", false],
      ["Why", true],
      ["Fixes", true],
      ["Approve", true],
      ["Result", true],
    ]);
  });

  it("uses no word outside the details that only an engineer knows", async () => {
    const api = await mount();
    for (const state of [HEALTHY, COLLAPSED]) {
      act(() => api.send(state));
      const page = document.querySelector("main")!.cloneNode(true) as HTMLElement;
      page.querySelector("details")!.remove();
      expect(page.textContent).not.toMatch(/\b(requests?|retr(y|ies)|cache|faults?|circuit breaker|log line|live shop)\b/i);
    }
  });

  it("shows a status it does not know as it is", async () => {
    await mount({}, { ...HEALTHY, services: HEALTHY.services.map((item) => ({ ...item, status: "warming" })) });
    await details();
    expect(button(/^Orders/).textContent).toContain("warming");
    expect(button(/^Orders/).className).toContain("node--unknown");
  });

  it("explains the service that was picked", async () => {
    await mount({}, COLLAPSED);
    await details();
    await click(button(/^Orders/));
    expect(button(/^Orders/).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText(/Puts each order together.*4,000 of 4,000 places in the waiting line are taken/)).toBeTruthy();
    await click(button("Show all"));
    expect(button(/^Orders/).getAttribute("aria-pressed")).toBe("false");
  });
});

describe("the spoken headline", () => {
  it("does not repeat a sentence whose numbers changed, and leaves time between two", async () => {
    const api = await mount();
    const said = () => document.querySelector(".say [role=status]")?.textContent;
    /** Sends the same picture twice a second, as the server does. */
    const show = async (change: Partial<ShopState>, ms: number) => {
      for (let passed = 0; passed < ms; passed += 500) {
        act(() => api.send({ ...HEALTHY, ...change }));
        await settle(500);
      }
    };
    const ending = (ends_in_s: number) => ({
      active_faults: [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s }],
    });
    await settle();
    await show({}, ANNOUNCE_MS);
    expect(said()).toMatch(/^The shop is working\./);
    await show(ending(40), ANNOUNCE_MS);
    expect(said()).toContain("in about 10 seconds");
    await show(ending(20), ANNOUNCE_MS * 2);
    expect(document.querySelector(".say")!.textContent).toContain("in about 5 seconds");
    expect(said()).toContain("in about 10 seconds");
    await show({ served_normally: false }, 500);
    expect(said()).toMatch(/^Customers wait too long/);
    await show({}, ANNOUNCE_MS / 2);
    expect(said()).toMatch(/^Customers wait too long/);
    await show({}, ANNOUNCE_MS / 2);
    expect(said()).toMatch(/^The shop is working\./);
  });
});

describe("connection", () => {
  it("says what to do when the server is not there, then connects by itself", async () => {
    let up = false;
    const base = mockApi();
    const api = await mount(
      { system: () => (up ? base.system() : Promise.reject(new ApiError("unreachable", "No.", 0))) },
      null,
    );
    expect(heading()).toBe("The simulated shop is not running.");
    await click(button("More"));
    expect(button("Start over").disabled).toBe(true);
    up = true;
    await settle(RETRY_MS);
    act(() => api.send(HEALTHY));
    expect(heading()).toBe("The shop is working.");
  });

  it("keeps the last picture when the stream breaks, says that it is old, and reconnects", async () => {
    const api = await mount();
    act(() => api.cut());
    expect(heading()).toBe("The live picture stopped.");
    expect(screen.getByText(/as it was at 0:12/)).toBeTruthy();
    expect(screen.getByText("Not connected")).toBeTruthy();
    expect(button("Break it").disabled).toBe(true);
    await settle(RETRY_MS);
    expect(api.connections()).toBe(2);
    act(() => api.send(HEALTHY));
    expect(heading()).toBe("The shop is working.");
  });

  it("notices silence while running, but not while paused", async () => {
    const api = await mount({}, { ...HEALTHY, running: false });
    await settle(SILENCE_MS * 3);
    expect(heading()).toBe("The shop is working.");
    expect(screen.getByText("Paused")).toBeTruthy();
    act(() => api.send(HEALTHY));
    await settle(SILENCE_MS);
    expect(heading()).toBe("The live picture stopped.");
  });
});

describe("controls", () => {
  it("runs the scenario, pauses and starts over", async () => {
    const send = vi.fn(async () => ({}));
    const control = vi.fn(async () => ({}));
    const api = await mount({ break: send, control });
    await click(button("Break it"));
    expect(send).toHaveBeenCalledWith({ scenario: "retry_storm" });
    await more("Pause");
    act(() => api.send({ ...HEALTHY, running: false }));
    await more("Continue");
    await more("Start over");
    expect(control.mock.calls).toEqual([["pause"], ["resume"], ["reset"]]);
  });

  it("opens and closes the menu by keyboard, and gives the focus back", async () => {
    await mount();
    expect(screen.queryByRole("button", { name: "Start over" })).toBeNull();
    await click(button("More"));
    expect(button("More").getAttribute("aria-expanded")).toBe("true");
    button("Start over").focus();
    fireEvent.keyDown(button("Start over"), { key: "Escape" });
    expect(screen.queryByRole("button", { name: "Start over" })).toBeNull();
    expect(document.activeElement).toBe(button("More"));
  });

  it("offers single problems that really keep the shop down, and only those that this shop has", async () => {
    const send = vi.fn(async () => ({}));
    const system: SystemInfo = {
      ...SYSTEM,
      faults: SYSTEM.faults.map((fault) =>
        fault.kind === "crash" ? { ...fault, targets: ["auth", "payments"] } : fault,
      ),
    };
    await mount({ break: send, system: async () => system });
    await more("Payments crashes");
    expect(send).toHaveBeenLastCalledWith({ faults: [{ kind: "crash", target: "payments", magnitude: 1, duration_s: 60 }] });
    await click(button("More"));
    expect(screen.queryByRole("button", { name: "The database gets slow" })).toBeNull();
    await click(button("Three small problems at once"));
    expect(send).toHaveBeenLastCalledWith({ scenario: "retry_storm" });
  });

  it("explains a refusal", async () => {
    await mount({
      break: () => Promise.reject(new ApiError("faults_active", "The shop is being broken already.", 409)),
    });
    await click(button("Break it"));
    expect(screen.getByRole("alert").textContent).toBe(
      "The shop is being broken already. Press Start over to begin again.",
    );
  });

  it("offers no second break while the first one lasts", async () => {
    await mount({}, {
      ...HEALTHY,
      phase: "faults_active",
      active_faults: [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s: 42 }],
    });
    expect(screen.queryByRole("button", { name: "Break it" })).toBeNull();
    // 42 seconds of shop time, which runs four times as fast.
    expect(screen.getByText(/The problem ends in about 11 seconds/, { selector: ".say > p:not(.sr-only)" })).toBeTruthy();
    await click(button("More"));
    expect(button("Three small problems at once").disabled).toBe(true);
    expect(button("Build your own").disabled).toBe(true);
    expect(document.querySelector(".tag")?.textContent).toBe("Slowness 0:42");
  });

  it("sends up to three chosen faults, and stays open when the server says no", async () => {
    const send = vi.fn<Api["break"]>().mockRejectedValueOnce(new ApiError("invalid_request", "Not that one.", 422));
    await mount({ break: send });
    await more("Build your own");
    expect(screen.getByText(/Small problems alone often do nothing/)).toBeTruthy();
    // A browser makes the page behind the dialog inert. jsdom does not, so this looks inside it.
    const dialog = () => within(screen.getByRole("dialog"));
    const breakIt = () => dialog().getByRole<HTMLButtonElement>("button", { name: "Break it" });
    expect(breakIt().disabled).toBe(true);
    for (const name of [/Rush/, /Slowness/, /Crash/]) await click(screen.getByRole("checkbox", { name }));
    expect(screen.getByRole<HTMLInputElement>("checkbox", { name: /Errors/ }).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Where: Slowness"), { target: { value: "orders->redis" } });
    expect(screen.getByRole("option", { name: "Orders to Cache" })).toBeTruthy();
    await click(breakIt());
    expect(dialog().getByRole("alert").textContent).toBe("Not that one.");
    send.mockResolvedValueOnce({});
    await click(breakIt());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(send).toHaveBeenLastCalledWith({
      faults: [
        { kind: "traffic", target: "users", magnitude: 2, duration_s: 60 },
        { kind: "latency", target: "orders->redis", magnitude: 100, duration_s: 60 },
        { kind: "crash", target: "auth", magnitude: 1, duration_s: 60 },
      ],
    });
  });
});

describe("voice", () => {
  const callbacks = () => vi.mocked(startVoice).mock.calls[0]![1] as VoiceCallbacks;
  const talk = () => button(/^Or say/);

  it("says where the audio goes before the call, and starts nothing by itself", async () => {
    await mount();
    const notice = /Starts a voice call\. The audio goes to Voqalize in India, which keeps a transcript\. Don’t say anything private\./;
    expect(screen.getByText(notice)).toBeTruthy();
    expect(document.getElementById(talk().getAttribute("aria-describedby")!)!.textContent).toMatch(notice);
    expect(talk().textContent).toBe("Or say: “Break it”");
    expect(startVoice).not.toHaveBeenCalled();
  });

  it("shows the call, what was said last, and the services it talks about", async () => {
    vi.mocked(startVoice).mockResolvedValue({ stop: async () => {} });
    await mount();
    await details();
    await click(talk());
    expect(screen.getByText("Listening. Say something.")).toBeTruthy();
    act(() => {
      callbacks().onLine("you", "What's happening?");
      callbacks().onLine("blackbox", "The shop works.");
      callbacks().onLine("blackbox", "Say break it.");
      callbacks().onSpeaking(true);
      callbacks().onFocus(["orders", "no-such-service"]);
    });
    const lines = within(screen.getByRole("list", { name: "What was said last" })).getAllByRole("listitem");
    expect(lines.map((line) => line.textContent)).toEqual(["You What's happening?", "BLACKBOX Say break it."]);
    expect(screen.getByText("BLACKBOX is speaking.")).toBeTruthy();
    expect(button(/^Orders/).getAttribute("aria-pressed")).toBe("true");
    const signal = vi.mocked(startVoice).mock.calls[0]![2];
    await click(button("End call"));
    expect(signal.aborted).toBe(true);
    expect(screen.getByText("The call has ended.")).toBeTruthy();
  });

  it("explains a blocked microphone and can be tried again", async () => {
    vi.mocked(startVoice).mockImplementation(async (_audio, on) => {
      on.onError("The browser blocked the microphone.");
      return { stop: async () => {} };
    });
    await mount();
    await click(talk());
    expect(screen.getByRole("alert").textContent).toBe("The browser blocked the microphone.");
    expect(talk().disabled).toBe(false);
  });

  it("is not there when not set up, and says so in the menu without names of settings", async () => {
    await mount({
      health: async () => ({
        ...HEALTH,
        ai: { ai: false, model: null, label: "Fixed rules" },
        voice: { configured: false, reason: "SECRET_KEY is empty" },
      }),
    });
    expect(screen.queryByRole("button", { name: /^Or say/ })).toBeNull();
    expect(document.querySelector("main")!.textContent).not.toMatch(/microphone|voice/i);
    expect(screen.getByText("Voice is not set up here.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("SECRET_KEY");
    expect(screen.getByText(/No AI model is connected/)).toBeTruthy();
  });

  it.each([
    ["This public copy has no voice.", "This public copy has no voice."],
    ["not configured: VOQALIZE_API_KEY is empty", "Voice is not set up here."],
    ["Set VOICE_KEY first.", "Voice is not set up here."],
  ])("writes the reason %s as %s", async (reason, text) => {
    await mount({ health: async () => ({ ...HEALTH, voice: { configured: false, reason } }) });
    expect(screen.getByText(text)).toBeTruthy();
  });
});

describe("a hidden weakness", () => {
  const faults = [
    { kind: "traffic", target: "users", magnitude: 1.3, duration_s: 60 },
    { kind: "latency", target: "orders", magnitude: 50, duration_s: 60 },
    { kind: "capacity", target: "payments", magnitude: 0.3, duration_s: 60 },
  ];
  const SENTENCE = "Each of these is harmless alone. Together they take the shop down, and it stays down.";
  const weakness: Weakness = {
    faults,
    parts: ["A rush of customers.", "Orders got slower.", "Payments lost 30% of its workers."],
    text: "In the longest test, 91% of orders failed.",
    failed_pct: 91,
    still_down_at: 0.8,
    variations_down: 7,
    variations: 8,
    checked: "confirmed",
    others: 90,
    ran: false,
  };
  const SEARCHING: Discovery = {
    id: 1,
    status: "searching",
    tested: 1240,
    total: 3963,
    text: "Tested 1,240 of 3,963 combinations.",
    also_known: false,
    result: null,
  };
  const FOUND: Discovery = { ...SEARCHING, status: "found", tested: 3963, text: SENTENCE, also_known: true, result: weakness };
  const NONE: Discovery = {
    ...SEARCHING,
    status: "none",
    tested: 3963,
    text: "Tested 3,963 combinations. None of them kept the shop down. 172 still hurt customers for a while. In the worst one, 42% of orders failed.",
  };
  const event = (kind: string, t_s: number) => ({ id: `${kind} ${t_s}`, t_s, kind, text: "" });
  const searched = (discovery: Discovery | null, change: Partial<ShopState> = {}): ShopState => ({
    ...HEALTHY,
    events: [event("discover", 5), event("discover", 9)],
    discovery,
    ...change,
  });
  const recovered = (events: ShopState["events"], discovery: Discovery) =>
    withCase(
      { status: "recovered", recovery: { ...WATCH, status: "recovered", applied_at_s: 50, actual_s: 0.7 } },
      searched(discovery, { events, t_s: 100, headline: "The fix worked. The shop is selling again." }),
    );
  const find = () => screen.queryByRole<HTMLButtonElement>("button", { name: "Find a hidden weakness" });

  it("can be searched from the start, quietly", async () => {
    const discover = vi.fn(async () => ({}));
    await mount({ discover }, searched(null, { events: [] }));
    expect(find()!.className).toBe("link");
    expect(document.querySelector(".go__main")!.textContent).toBe("Break it");
    await click(find()!);
    expect(discover.mock.calls).toEqual([["start"]]);
  });

  it("is offered only where it can work", async () => {
    const api = await mount({}, searched(null));
    act(() => api.send({ ...COLLAPSED, discovery: null }));
    expect(find()).toBeNull();
    act(() => api.send(searched(null, { active_faults: [{ kind: "crash", target: "auth", magnitude: 1, ends_in_s: 9 }] })));
    expect(find()).toBeNull();
    // An older server.
    act(() => api.send(HEALTHY));
    expect(find()).toBeNull();
    cleanup();
    // The public copy.
    await mount({ canDiscover: undefined }, searched(null));
    expect(find()).toBeNull();
  });

  it("shows the real progress, and can be stopped", async () => {
    const discover = vi.fn(async () => ({}));
    const api = await mount({ discover }, searched(SEARCHING));
    const bar = screen.getByRole<HTMLProgressElement>("progressbar");
    expect([bar.value, bar.max]).toEqual([1240, 3963]);
    expect(heading()).toBe("Looking for a hidden weakness.");
    expect(says()).toBe("Tested 1,240 of 3,963 combinations. All on copies of the shop.");
    await click(button("Stop"));
    expect(discover.mock.calls).toEqual([["stop"]]);
    act(() => api.send(searched({ ...SEARCHING, status: "stopped", text: "Stopped. The shop was not touched." })));
    expect(screen.getByText("Stopped. The shop was not touched.")).toBeTruthy();
    expect(button("Search again")).toBeTruthy();
  });

  it("tells what was found, and runs exactly that on the shop", async () => {
    const send = vi.fn<Api["break"]>(async () => ({}));
    const api = await mount({ break: send }, searched(FOUND));
    expect(heading()).toBe("A hidden weakness was found.");
    expect(document.querySelector(".say")!.textContent).toContain(SENTENCE);
    const chips = [...document.querySelectorAll(".chips li")].map((item) => item.textContent);
    expect(chips).toEqual(["Rush of customers", "Slow Orders", "Fewer workers at Payments"]);
    const page = document.body.textContent!;
    expect(page).toMatch(/at 1\.5 times its strength\. So was each pair of them\./);
    expect(page).toContain("it stayed down in 7 of 8 tests. 80% of the strength is enough.");
    expect(page).toContain("90 other combinations also kept the shop down.");
    expect(page).not.toMatch(/\bsafe\b|AI found/i);
    expect(document.querySelectorAll(".btn--primary")).toHaveLength(1);
    await click(button("Run it on the shop"));
    expect(send.mock.calls).toEqual([[{ faults }]]);

    // "Again" then means the same problems, until something else was run.
    const ran = { ...FOUND, result: { ...weakness, ran: true } };
    const run = weakness.parts.map((text) => ({ ...event("fault", 20), id: text, text }));
    act(() => api.send(recovered([event("discover", 9), ...run, event("fix", 50)], ran)));
    expect(heading()).toBe("Your fix worked. The shop is selling again.");
    await click(button("Break it again"));
    expect(send).toHaveBeenLastCalledWith({ faults });
    // Also after another search, which found nothing.
    act(() => api.send(recovered([event("fix", 50), event("discover", 55)], NONE)));
    await click(button("Break it again"));
    expect(send).toHaveBeenLastCalledWith({ faults });
    const second = [event("fix", 50), ...run.map((item) => ({ ...item, t_s: 58 }))];
    const active_faults = [{ kind: "traffic", target: "users", magnitude: 1.3, ends_in_s: 20 }];
    act(() => api.send({ ...recovered(second, NONE), active_faults }));
    expect(heading()).toBe("Same problems, with your fix in place.");
    expect(document.querySelector(".compare")).toBeNull();
    act(() => api.send(recovered([event("fix", 50), event("fault", 60), event("planted", 60)], ran)));
    await click(button("Break it again"));
    expect(send).toHaveBeenLastCalledWith({ scenario: "retry_storm" });
  });

  it("does not bring up a result from before the fix", async () => {
    const api = await mount({}, recovered([event("discover", 9), event("fix", 50)], FOUND));
    expect(heading()).toBe("Your fix worked. The shop is selling again.");
    expect(document.body.textContent).not.toContain(SENTENCE);
    expect(find()).toBeTruthy();
    // Nor one from before the shop was last broken.
    act(() => api.send(recovered([event("fix", 50), event("discover", 60), event("fault", 70)], NONE)));
    expect(heading()).toBe("The shop came back by itself.");
  });

  it("says as good news that nothing was found, and not that the shop is safe", async () => {
    const searchedAgain = [event("fix", 50), event("discover", 70)];
    const api = await mount({}, recovered(searchedAgain, NONE));
    expect(heading()).toBe("No hidden weakness found.");
    expect(says()).toBe(
      "BLACKBOX tried 3,963 combinations and the shop came back every time. 172 still hurt customers for a while; in the worst, 42% of orders failed.",
    );
    expect(document.body.textContent).not.toMatch(/\bsafe\b/i);
    const cut =
      "Time ran out after 3,261 of 3,963 combinations. None of them kept the shop down so far. 142 still hurt customers, because the shop got slow.";
    act(() => api.send(recovered(searchedAgain, { ...NONE, tested: 3261, text: cut })));
    expect(heading()).toBe("No hidden weakness found so far.");
    // Not all of these had come back when their test ended.
    expect(says()).toBe(
      "BLACKBOX tried 3,261 combinations and none of them kept the shop down. 142 still hurt customers. It stopped before trying all 3,963.",
    );
  });

  it("keeps the words of the server when a search did not end well", async () => {
    const text = "Tested 3,963 combinations. 2 new ones kept the shop down, but none passed every check.";
    const api = await mount({}, searched({ ...NONE, text }));
    expect(heading()).toBe("The search is over.");
    expect(says()).toBe(text);
    expect(document.body.textContent).not.toContain("not combined");
    act(() => api.send(searched({ ...NONE, text, problems: 31, left_out: 2 })));
    expect(document.body.textContent).toContain("2 of the 31 problems on the list were not combined");
  });

  it("works for two problems, and compares the same two before and after the fix", async () => {
    const two = { ...weakness, faults: faults.slice(0, 2), parts: weakness.parts.slice(0, 2) };
    const api = await mount({}, searched({ ...FOUND, result: two }));
    expect(document.querySelectorAll(".chips li")).toHaveLength(2);
    expect(document.body.textContent).not.toContain("each pair");
    const at = (t_s: number, parts = two.parts) => parts.map((text) => ({ ...event("fault", t_s), id: `${text}${t_s}`, text }));
    const t_s = Array.from({ length: 101 }, (_, t) => t);
    const failed_rps = t_s.map((t) => (t >= 20 && t < 50 ? 800 : t >= 60 && t < 80 ? 160 : 0));
    const history = { t_s, failed_rps, ok_rps: failed_rps.map((rps) => 800 - rps), latency_ms: t_s.map(() => 190) };
    const ran = { ...FOUND, result: { ...two, ran: true } };
    const after = (second: ShopState["events"]) => ({
      ...recovered([event("discover", 9), ...at(20), event("fix", 50), ...second], ran),
      history,
    });
    act(() => api.send(after(at(60))));
    expect(heading()).toBe("This time the shop came back by itself.");
    const rows = [...document.querySelectorAll(".compare section")].map((row) => row.textContent);
    expect(rows[0]).toContain("10 of 10 orders failed, and it stayed down.");
    expect(rows[1]).toContain("2 of 10 orders failed at the worst moment, and it came back by itself.");
    expect(document.body.textContent).toContain("Try a different problem under More, or find a hidden weakness.");
    // Only one of the two is not the same.
    act(() => api.send({ ...after(at(60, two.parts.slice(1))), run_id: "test-2" }));
    expect(document.querySelector(".compare")).toBeNull();
  });

  it("says why it cannot start", async () => {
    const discover = () => Promise.reject(new ApiError("shop_busy", "The shop must be healthy first.", 409));
    await mount({ discover }, searched(null));
    await click(find()!);
    expect(screen.getByRole("alert").textContent).toBe("The shop must be healthy first.");
  });
});
