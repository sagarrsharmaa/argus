import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { Case, Proposal, Recovery, ShopState } from "../contract";
import { ApiError, httpApi, type Api } from "../data/api";
import { CASE, COLLAPSED, HEALTHY, mockApi, SYSTEM, WATCH, withCase } from "../mockApi";
import { startVoice } from "../panels/voiceSession";
import { SETTLE_MS } from "./Approve";
import {
  machinesCostMore,
  messageOf,
  phraseOf,
  plainName,
  proofOf,
  rankFixes,
  shortName,
  surprise,
  whyBest,
  type StepId,
} from "./flow";
import { graphLayout, halfLoop } from "./graphLayout";
import { stormsOf, waiting } from "./live";

vi.mock("../panels/voiceSession", async (original) => ({
  ...(await original<typeof import("../panels/voiceSession")>()),
  startVoice: vi.fn(),
}));

beforeEach(() => void vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.mocked(startVoice).mockReset();
});

const settle = (ms = 0) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
async function mount(state: ShopState, change: Partial<Api> = {}) {
  const api = mockApi(change);
  render(<App api={api} />);
  await settle();
  act(() => api.send(state));
  return api;
}
const click = (element: HTMLElement) => act(async () => void fireEvent.click(element));
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const primary = () => [...document.querySelectorAll<HTMLButtonElement>(".btn--primary:not(:disabled)")];
const labels = () => primary().map((item) => item.textContent);
const step = (name: string) =>
  [...document.querySelectorAll<HTMLButtonElement>(".rail button")].find((item) => item.textContent === name)!;
const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
const says = () => document.querySelector(".say")!.textContent;
const picture = () => document.querySelector(".stage")!.textContent;
/** Goes on with the main button, as a person does. */
const goOn = async (...names: string[]) => {
  for (const name of names) await click(button(name));
};
const TO_FIXES = ["See why", "See which fixes work"];
const TO_APPROVAL = [...TO_FIXES, "Decide on this fix"];

const message = (state: ShopState, shown: StepId) => messageOf(state, shown, SYSTEM);
const proposal = (change: Partial<Proposal> = {}): Proposal => ({ ...CASE.proposal!, ...change });
const watch = (change: Partial<Recovery> = {}) => ({
  proposal: proposal({ status: "applied" as const }),
  recovery: { ...WATCH, ...change },
});

/** The case before anything was tested. */
const BLANK: Partial<Case> = {
  summary: "",
  explanation: "",
  steps: [{ id: 1, text: "Reading 9 measurements", detail: "" }],
  hypotheses: [],
  checks: [],
  triggers: [],
  sustaining: [],
  nodes: [],
  edges: [],
  experiments: [],
  tested: 0,
  rejected: 0,
  proposal: null,
};

describe("one next action", () => {
  const states: [string, ShopState, string | undefined][] = [
    ["a healthy shop", HEALTHY, "Break it"],
    ["an incident that nobody looks into", COLLAPSED, "Find out why"],
    ["while it investigates", withCase({ ...BLANK, status: "investigating" }), undefined],
    ["a failed investigation", withCase({ ...BLANK, status: "failed" }), "Try again"],
    ["nothing explained", withCase({ ...BLANK, status: "no_fix" }), "See why"],
    ["no fix that works", withCase({ status: "no_fix", proposal: null }), "See why"],
    ["a fix that waits", withCase(), "See why"],
    ["the watch after a fix", withCase({ status: "watching", ...watch() }), undefined],
    ["no recovery", withCase({ status: "not_recovered", ...watch({ status: "not_recovered" }) }), "Find out why again"],
    [
      "a recovery",
      withCase({ status: "recovered", ...watch({ status: "recovered", actual_s: 1.4 }) }, HEALTHY),
      "Break it again",
    ],
    ["a case that ended by itself", withCase({ ...BLANK, status: "closed" }, HEALTHY), "Break it again"],
    ["a second incident", withCase({ ...BLANK, status: "closed" }), "Find out why"],
  ];

  it.each(states)("%s", async (_name, state, label) => {
    await mount(state);
    expect(labels()).toEqual(label ? [label] : []);
    expect(heading()).not.toBe("");
    if (!label) expect(screen.getByText("Nothing to press now. Just watch.")).toBeTruthy();
  });

  it.each<[string, Partial<Case>, StepId, string | undefined]>([
    ["nothing explained", { ...BLANK, status: "no_fix" }, "why", "Look again"],
    ["no fix that works", { status: "no_fix", proposal: null }, "why", "See what was tried"],
    ["a fix that waits", {}, "why", "See which fixes work"],
    ["a fix that waits", {}, "fixes", "Decide on this fix"],
    ["a stale fix", { proposal: proposal({ status: "stale" }) }, "approve", undefined],
    ["a declined fix", { proposal: proposal({ status: "declined" }) }, "approve", "Test the fixes again"],
    ["an offer that has just run out", { proposal: proposal({ expires_at_s: 99 }) }, "approve", undefined],
    ["an offer that nobody tests again", { proposal: proposal({ status: "expired", expires_at_s: 80 }) }, "approve", "Test the fixes again"],
  ])("%s, on its own step", (_name, found, shown, label) => {
    expect(message(withCase(found), shown).button?.label).toBe(label);
  });

  it("asks for the investigation once, and says why it was refused", async () => {
    const investigate = vi.fn(() => Promise.reject(new ApiError("no_incident", "Customers are being served.", 409)));
    await mount(COLLAPSED, { investigate });
    const ask = button("Find out why");
    await act(async () => {
      fireEvent.click(ask);
      fireEvent.click(ask);
    });
    expect(investigate).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("alert").textContent).toBe("Customers are being served.");
  });

  it("shows the answer when the server waits for the problems to end first", async () => {
    const text = "The problems end in about 10 seconds. If the shop is still in trouble then, I look for the cause.";
    const active_faults = [{ kind: "crash", target: "auth", magnitude: 1, ends_in_s: 40 }];
    const told = (kind: string, t_s: number, words = "") => ({ id: `${kind} ${t_s}`, t_s, kind, text: words });
    const at = (t_s: number, ...events: ShopState["events"]): ShopState => ({
      ...COLLAPSED,
      t_s,
      events: [told("fault", 20), ...events],
      active_faults,
    });
    const failed = { ...BLANK, status: "failed" as const };
    const asked = [told("case", 60), told("wait", 70, text)];
    const api = await mount(withCase(failed, at(70, asked[0]!)));
    expect(labels()).toEqual(["Try again"]);
    act(() => api.send(withCase(failed, at(71, ...asked))));
    expect(says()).toContain(text);
    expect(primary()).toEqual([]);
    expect(phraseOf(withCase(failed, at(71, ...asked)), "break")).toBe("What now?");
    // Without a case yet.
    act(() => api.send(at(71, told("wait", 70, text))));
    expect(says()).toContain(text);
    // The seconds go on, although the event does not change.
    const left = (ends_in_s: number) => ({ ...at(71, ...asked), active_faults: [{ ...active_faults[0]!, ends_in_s }] });
    const later = "If the shop is still in trouble then, I look for the cause.";
    act(() => api.send(withCase(failed, left(14))));
    expect(says()).toContain(`The problems end in about 4 seconds. ${later}`);
    act(() => api.send(withCase(failed, left(4))));
    expect(says()).toContain(`The problems end in a moment. ${later}`);
    const withAFix = { status: "recovered" as const, ...watch({ status: "recovered", actual_s: 0.6 }) };
    expect(waiting(withCase(withAFix, left(14)))?.text).toBe("The problems end in about 4 seconds. Ask me then: is it fixed?");
    // They are over, and it starts by itself. If it did not, the person can ask again.
    const over = (t_s: number) => ({ ...withCase(failed, at(t_s, ...asked, told("fault_end", 110))), active_faults: [] });
    act(() => api.send(over(112)));
    expect(says()).toContain("BLACKBOX looks for the cause in a moment.");
    expect(primary()).toEqual([]);
    act(() => api.send(over(123)));
    expect(labels()).toEqual(["Try again"]);

    const gone = [
      withCase({ ...BLANK, status: "investigating" }, at(71, ...asked)),
      withCase(failed, at(80, ...asked, told("case", 75))),
      { ...HEALTHY, t_s: 80, events: at(80, ...asked).events },
    ];
    for (const state of gone) {
      act(() => api.send(state));
      expect(says()).not.toContain("I look for the cause");
    }

    // Broken again: the promise stands, but not its seconds, and a press can do something now.
    const afterNew = "If the shop is still in trouble when the new problems end, BLACKBOX looks for the cause.";
    act(() => api.send(withCase(failed, at(80, ...asked, told("fault", 75)))));
    expect(says()).toContain(afterNew);
    expect(says()).not.toContain("10 seconds");
    expect(labels()).toEqual(["Try again"]);
    act(() => api.send(at(80, told("wait", 70, text), told("fault", 75))));
    expect(says()).toContain(afterNew);

    // With a fix in place nothing was promised.
    const fixed = { status: "recovered" as const, ...watch({ status: "recovered", actual_s: 0.6 }) };
    const withFix = told("wait", 70, "The problems end in about 10 seconds. Ask me then: is it fixed?");
    for (const events of [[withFix], [withFix, told("fault", 75)], [withFix, told("fault_end", 110)]]) {
      const state = at(112, ...events);
      for (const problems of [active_faults, []]) {
        act(() => api.send(withCase(fixed, { ...state, active_faults: problems })));
        expect(document.body.textContent).not.toMatch(/looks for the cause|I look for/);
      }
    }
  });

  it("says once that no test was needed, when the shop came back during the wait", async () => {
    const told = (kind: string, t_s: number, text = "") => ({ id: `${kind} ${t_s}`, t_s, kind, text });
    const needless = "The shop recovered by itself, so no test is needed.";
    const over = [told("fault", 20), told("wait", 70), told("fault_end", 80), told("case", 88, needless)];
    const well = (...events: ShopState["events"]): ShopState => ({ ...HEALTHY, t_s: 90, events });
    const api = await mount(well(...over));
    expect(heading()).toBe("The shop is working again.");
    expect(says()).toContain(needless);
    expect(labels()).toEqual(["Break it"]);
    act(() => api.send(withCase({ ...BLANK, status: "closed" }, well(...over))));
    expect(says()).toContain(needless);

    // Other news of a case is not the end of a wait, and the next break ends it.
    const [fault, wait, end, last] = over;
    const other = [
      well(...over, told("fault", 89)),
      well(...over, told("discover", 89)),
      well(fault!, end!, last!),
      well(fault!, wait!, end!, told("case", 85), last!),
      withCase({ status: "awaiting_approval" }, well(...over)),
      withCase({ status: "recovered", ...watch({ status: "recovered", actual_s: 0.6 }) }, well(...over)),
      { ...COLLAPSED, events: over },
    ];
    for (const state of other) {
      act(() => api.send(state));
      expect(says()).not.toContain(needless);
    }

    // The server leaves the line out when another message has just told of the recovery.
    const closing = "Customers are served again without a change. The case is closed.";
    act(() => api.send(withCase({ ...BLANK, status: "closed" }, well(fault!, wait!, end!, told("case", 85, closing)))));
    expect(heading()).toBe("The shop came back by itself.");
    expect(labels()).toEqual(["Break it again"]);
    const text = "It did not recover in time. Customers are served again by now.";
    const late = { status: "not_recovered" as const, ...watch({ status: "not_recovered", applied_at_s: 10, text }) };
    act(() => api.send(withCase(late, well(fault!, wait!, end!, told("case", 85, text)))));
    expect(document.body.textContent).toContain("Customers are served normally again.");
    expect(says()).not.toContain("did not recover");
    expect(labels()).toEqual(["Break it again"]);
  });

  it("offers one phrase for where the story is", () => {
    expect(phraseOf(HEALTHY, "break")).toBe("Break it");
    expect(phraseOf(COLLAPSED, "break")).toBe("Save it");
    expect(phraseOf(withCase(), "why")).toBe("What did you find?");
    expect(phraseOf(withCase(), "approve")).toBe("Apply it");
    expect(phraseOf(withCase({ status: "watching", ...watch() }), "prove")).toBe("Is it fixed?");
  });
});

describe("the live shop", () => {
  const breaking = (change: Partial<ShopState> = {}) => ({
    ...COLLAPSED,
    phase: "faults_active" as const,
    active_faults: [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s: 42 }],
    ...change,
  });

  it("says when the problems end, in the time that people wait", () => {
    expect(message(breaking(), "break").text).toMatch(/^The problem ends in about 11 seconds\. If the shop does not come back then/);
    const two = [...breaking().active_faults, { kind: "traffic", target: "users", magnitude: 2, ends_in_s: 20 }];
    expect(message(breaking({ active_faults: two }), "break").text).toMatch(/^The problems end in about 11 seconds\./);
  });

  describe("while it is paused", () => {
    const text = "The problems end in about 10 seconds. If the shop is still in trouble then, I look for the cause.";
    const wait = { id: 90, t_s: 90, kind: "wait", text };
    const withWait = (change: Partial<ShopState> = {}) => {
      const state = breaking(change);
      return { ...state, events: [...state.events, wait] };
    };
    const fixed = { status: "recovered" as const, ...watch({ status: "recovered", actual_s: 0.6 }) };
    const late = { status: "not_recovered" as const, ...watch({ status: "not_recovered" }) };
    const soon = { ...COLLAPSED, t_s: 86 };

    it.each<[string, ShopState, RegExp]>([
      ["during a break", breaking(), /The problem ends in about 11 seconds/],
      ["during a wait", withWait(), /If the shop is still in trouble then/],
      ["during a wait that was asked for with the button", withCase({ ...BLANK, status: "failed" }, withWait()), /still in trouble then/],
      ["during a wait with a fix in place", withCase(fixed, withWait()), /with your fix in place/],
      ["during a break with a fix in place", withCase(fixed, breaking()), /with your fix in place/],
      ["right after the problems", soon, /looks for the cause in a moment/],
      ["right after a wait", { ...soon, events: [...soon.events, wait] }, /looks for the cause in a moment/],
      ["while the last orders clear", withCase(fixed, soon), /Clearing the last orders/],
      ["during the check of a fix", withCase({ status: "watching", ...watch() }, HEALTHY), /until every mark is lit/],
      ["when it should get well by itself", withCase({ status: "recovering", proposal: null }), /Watch whether it does/],
      ["during a break after a fix that failed", withCase(late, withWait()), /still in trouble then/],
    ])("%s: says so, promises nothing and offers to go on", async (_name, state, going) => {
      const control = vi.fn(async () => ({}));
      const api = await mount(state, { control });
      expect(says()).toMatch(going);
      act(() => api.send({ ...state, running: false }));
      expect(document.querySelector(".say > p:not(.sr-only)")!.textContent).toBe("The shop is paused.");
      expect(document.querySelector(".go")!.textContent).not.toContain("Nothing to press");
      expect(labels()).toEqual(["Continue"]);
      expect(button("Or say: “Go on”")).toBeTruthy();
      button("Continue").focus();
      await goOn("Continue");
      expect(control.mock.calls).toEqual([["resume"]]);
      act(() => api.send(state));
      // The pressed button is gone, and the keyboard is not lost.
      expect(document.activeElement).not.toBe(document.body);
      expect(says()).toMatch(going);
      expect(labels()).not.toContain("Continue");
    });

    it("leaves what does not need the shop to run", async () => {
      const paused = (state: ShopState) => ({ ...state, running: false });
      expect(message(paused(HEALTHY), "break").button?.label).toBe("Break it");
      expect(message(paused(withCase()), "break").button?.label).toBe("See why");
      const testing = message(paused(withCase({ ...BLANK, status: "investigating" })), "break");
      expect([testing.text, testing.button?.label]).toEqual(["Looking for the cause. Every idea is tested on a copy.", "Continue"]);
      const api = await mount(withCase());
      await goOn(...TO_APPROVAL);
      act(() => api.send(paused(withCase())));
      expect(message(paused(withCase()), "approve").button).toBeUndefined();
      await settle(SETTLE_MS);
      expect(labels()).toEqual(["Approve this change"]);
    });
  });

  it("asks why the shop is still stuck, with the real number of problems", () => {
    expect(message(COLLAPSED, "break").title).toBe("The two problems are over, but the shop is still stuck. Why?");
    const one = { ...COLLAPSED, events: COLLAPSED.events.slice(1), users: { ...COLLAPSED.users, failed_rate: 0.2 } };
    expect(message(one, "break").title).toBe("The problem is over, but the shop is still in trouble. Why?");
  });

  it("waits for the server to start by itself before it offers a button", () => {
    const soon = { ...COLLAPSED, t_s: 86 };
    expect(message(soon, "break").text).toBe("BLACKBOX looks for the cause in a moment.");
    expect(message(soon, "break").button).toBeUndefined();
    expect(message(COLLAPSED, "break").button?.label).toBe("Find out why");
  });

  it("does not call lost orders normal when it shows the picture", async () => {
    await mount(COLLAPSED);
    const label = document.querySelector(".picture svg")!.getAttribute("aria-label")!;
    expect(label).toContain("4,000 waiting. The line is full.");
    expect(label).toContain("0 of 10 orders get through.");
    expect(document.querySelectorAll(".mark-taken")).toHaveLength(40);
  });
});

describe("find why", () => {
  it("shows in the details what it is doing, and nothing that only an AI said", async () => {
    await mount(withCase({ ...BLANK, status: "investigating", strategy: "Look outside first." }));
    expect(says()).toContain("Looking for the cause. Every idea is tested on a copy.");
    expect(screen.queryByText("Look outside first.")).toBeNull();
    expect(screen.getByText("Reading 9 measurements")).toBeTruthy();
    expect(step("Why").disabled).toBe(true);
  });

  it("gives the answer in the present only while it is true", () => {
    const now = message(withCase(), "why");
    expect(now.title).toBe("Asking again and again keeps the shop stuck.");
    expect(now.text).toMatch(/^What started it is over\. But Front door asks Orders again/);
    const active_faults = [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s: 42 }];
    expect(message(withCase({}, { ...COLLAPSED, active_faults }), "why").text).not.toContain("over");
    expect(message(withCase({}, HEALTHY), "why").title).toBe("Asking again and again kept the shop stuck.");
  });

  it("uses the server's words when what keeps it down is something else, or nothing is proved", () => {
    const other = { summary: "Slow Database started it. What keeps it down: a full pool. Best tested fix: X.", sustaining: [] };
    expect(message(withCase(other), "why")).toMatchObject({
      title: "Slow Database started it.",
      text: "What keeps it down: a full pool.",
    });
    expect(message(withCase(other, HEALTHY), "why").text).toBe("What kept it down: a full pool.");
    const open = { ...BLANK, status: "no_fix" as const, summary: "I could not explain this." };
    expect(message(withCase(open), "why")).toMatchObject({ title: "The cause is not proved.", text: "I could not explain this." });
  });

  it("draws the loop only while calls are repeated", async () => {
    const api = await mount(withCase());
    await goOn("See why");
    expect(document.querySelectorAll(".loop-arrow")).toHaveLength(1);
    expect(picture()).toContain("asks 2,400 times");
    act(() => api.send(withCase({}, HEALTHY)));
    expect(document.querySelectorAll(".loop-arrow")).toHaveLength(0);
  });

  it("names what started it, and how it was proved", async () => {
    const calm = {
      ...CASE.experiments[5]!,
      id: "X20",
      holds: true,
      changes: [{ kind: "retry_policy", target: "gateway->orders", changes: { attempts: 1 }, text: "" }],
    };
    const checks = CASE.checks.map((check) => (check.hypothesis_id === "H4" ? { ...check, experiment_ids: ["X20"] } : check));
    const api = await mount(withCase());
    await goOn("See why");
    expect(picture()).toContain("Started it, now over:Rush of customersSlow CacheLost messages to Payments");
    expect(picture()).toContain("Four causes proved by experiment. One warning turned out to be wrong.");
    act(() => api.send(withCase({ experiments: [...CASE.experiments, calm], checks })));
    expect(picture()).toContain("Proved on a copy: when Front door stopped asking again, the shop came back.");
  });

  it("gives a verdict with a reason and a source for each cause, apart for each question", async () => {
    await mount(withCase());
    await goOn("See why");
    const items = (name: string) => within(screen.getByRole("list", { name, hidden: true })).getAllByRole("listitem", { hidden: true });
    const began = items("What started it");
    expect(began).toHaveLength(4);
    expect(items("What keeps it stuck")).toHaveLength(1);
    expect(began.filter((cause) => cause.textContent!.includes("Proved"))).toHaveLength(3);
    expect(began[0]!.textContent).toContain("Suggested by AI");
    expect(began[0]!.textContent).toContain("Without the extra customers, these failures do not happen.");
    expect(began.some((cause) => cause.textContent!.includes("Suggested by fixed rules"))).toBe(true);
  });

  it("rejects the log line as a claim", async () => {
    await mount(withCase());
    await goOn("See why");
    const claim = screen.getByText("Database became slow").closest("li")!;
    expect(claim.textContent).toContain("Ruled out");
    expect(claim.textContent).toContain("A claim, not proof");
    expect(claim.textContent).toContain("From a log line");
    expect(screen.getAllByText("A claim, not proof")).toHaveLength(1);
  });

  it("does not contradict itself when one cause was tested in both roles", async () => {
    const [first] = CASE.hypotheses;
    const hypotheses = [...CASE.hypotheses, { ...first!, id: "H9", role: "sustaining" as const }];
    const checks = [...CASE.checks, { ...CASE.checks[4]!, id: "C9", hypothesis_id: "H9", reason: "not_what_keeps_it_down" }];
    await mount(withCase({ hypotheses, checks }));
    await goOn("See why");
    const verdictIn = (name: string) =>
      within(screen.getByRole("list", { name, hidden: true })).getByText(first!.text).closest("li")!.textContent;
    expect(verdictIn("What started it")).toContain("Proved.");
    expect(verdictIn("What keeps it stuck")).toContain("Ruled out.");
  });

  it("says when the tests did not settle a cause", async () => {
    const checks = CASE.checks.map((check, i) => (i === 0 ? { ...check, status: "unverified" as const } : check));
    await mount(withCase({ checks }));
    await goOn("See why");
    expect(screen.getByText("More customers than usual").closest("li")!.textContent).toContain("Not settled.");
  });

  it("does not call a cause ruled out when it was there but not needed", async () => {
    const rejected = (reason: string) =>
      CASE.checks.map((check, i) => (i === 1 ? { ...check, status: "rejected" as const, reason } : check));
    const cause = () => screen.getByText("Cache became slow").closest("li")!;
    // The server's own count includes it.
    const api = await mount(withCase({ checks: rejected("not_needed"), rejected: 2 }));
    await goOn("See why");
    expect(cause().textContent).toContain("Not needed.");
    expect(cause().className).toBe("cause cause--not_needed");
    expect(screen.getByText(/Possible causes: 5 tested, 1 ruled out/)).toBeTruthy();

    act(() => api.send(withCase({ checks: rejected("a_newer_reason"), rejected: 2 })));
    expect(cause().textContent).toContain("Ruled out.");
    expect(screen.getByText(/Possible causes: 5 tested, 2 ruled out/)).toBeTruthy();
  });

  it("says who had the ideas, and that tests gave the verdicts", async () => {
    const api = await mount(withCase());
    await goOn("See why");
    // An older server does not name them, so the new ones are counted.
    expect(screen.getByText("AI suggested 3 suspects. Tests proved 4 causes and ruled out 1.")).toBeTruthy();
    act(() => api.send(withCase({ ai_named: ["H1", "H2", "H3", "H4", "H5"] })));
    expect(screen.getByText("AI suggested 5 suspects. Tests proved 4 causes and ruled out 1.")).toBeTruthy();
    act(() => api.send(withCase({ ai_named: [] })));
    expect(screen.getByText("AI suggested no suspects. Tests proved 4 causes and ruled out 1.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/AI (found|proved)|second opinion/i);
    const text = "The AI then suggested 5 suspects: 4 were already proven, 1 was new and ruled out";
    act(() => api.send(withCase({ steps: [...CASE.steps, { id: 99, text, detail: "" }] })));
    expect(screen.getByText(`${text}.`)).toBeTruthy();
    const ai = { ai: false, model: null, label: "Fixed rules" };
    act(() => api.send(withCase({ ai })));
    expect(screen.getByText("Found by fixed rules and tests, without AI.")).toBeTruthy();
  });

  it("says which part a log message wrongly blamed", () => {
    const database = { name: "postgres", label: "Database", kind: "database", plain: "Database: keeps the records" };
    const system = { ...SYSTEM, services: [...SYSTEM.services, database] };
    expect(proofOf(CASE, system)).toBe("Four causes proved by experiment. A log message blamed the database. That was wrong.");
    const checks = CASE.checks.filter(({ hypothesis_id }) => hypothesis_id !== "H5");
    expect(proofOf({ ...CASE, checks }, system)).toBe("Four causes proved by experiment.");
  });

  it("does not pretend to know", async () => {
    await mount(withCase({ ...BLANK, status: "no_fix", summary: "I could not explain this." }));
    await goOn("See why");
    expect(heading()).toBe("The cause is not proved.");
    expect(screen.getAllByText("I could not explain this.").length).toBeGreaterThan(0);
    expect(step("Fixes").disabled).toBe(true);
    expect(picture()).not.toMatch(/proved|AI suggested/i);
  });

  it("says truthfully where the explanation comes from", async () => {
    const api = await mount(withCase({ explanation: "It filled up.", explanation_by: "ai" }));
    await goOn("See why");
    const detail = () => document.querySelector(".chain__detail")!.textContent;
    expect(detail()).toContain("Built from the test results, and the AI chose which ones to show. It filled up.");
    act(() => api.send(withCase({ explanation: "It filled up.", explanation_by: "rules" })));
    expect(detail()).toContain("Built from the test results. It filled up.");
    expect(document.body.textContent).not.toMatch(/AI's words/);
  });

  it("shows no percentage of confidence", async () => {
    await mount(withCase());
    await goOn("See why");
    expect(document.querySelector("main")!.textContent).not.toMatch(/confiden|certain|likel/i);
  });
});

describe("the chain of events", () => {
  it("is solid when proved, dashed when only in order, and has a real loop", async () => {
    await mount(withCase());
    await goOn("See why");
    expect(document.querySelectorAll(".chain__edge")).toHaveLength(CASE.edges.length);
    expect(document.querySelectorAll(".chain__edge--order")).toHaveLength(1);
    expect(document.querySelectorAll(".chain__edge--loop")).toHaveLength(2);
    expect(screen.getByText(/Front door to Customers/).textContent).toContain("Only the order in time");
  });

  it("shows the measurement behind a node on click and on focus", async () => {
    await mount(withCase());
    await goOn("See why");
    await click(screen.getByText("Show details"));
    const chain = within(screen.getByRole("group", { name: "Chain of events" }));
    const detail = () => document.querySelector(".chain__detail")!.textContent;
    await click(chain.getByRole("button", { name: /Slow cache/ }));
    expect(detail()).toContain("Cache took 101 ms for its own work, normally 1 ms.");
    act(() => chain.getByRole("button", { name: /Repeated requests/ }).focus());
    expect(detail()).toContain("67% of the calls to Orders are repeats.");
  });

  it("marks what the voice talks about", async () => {
    vi.mocked(startVoice).mockResolvedValue({ stop: async () => {} });
    await mount(withCase());
    await goOn("See why");
    await click(button(/^Or say/));
    act(() => vi.mocked(startVoice).mock.calls[0]![1].onFocus(["orders"]));
    expect([...document.querySelectorAll(".event.is-picked b")].map((item) => item.textContent)).toEqual(["Orders"]);
  });

  it.each([false, true])("puts causes before effects without overlaps (tall: %s)", (tall) => {
    const { boxes, width, height } = graphLayout(CASE.nodes, CASE.edges, tall);
    const at = (id: string) => (tall ? boxes[id]!.y : boxes[id]!.x);
    for (const edge of CASE.edges.filter((item) => !item.loop)) expect(at(edge.source)).toBeLessThan(at(edge.target));
    const all = Object.values(boxes);
    expect(all).toHaveLength(CASE.nodes.length);
    all.forEach((a, i) => {
      expect(a.x >= 0 && a.y >= 0 && a.x + a.width <= width && a.y + a.height <= height).toBe(true);
      for (const b of all.slice(i + 1)) {
        expect(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y).toBe(true);
      }
    });
    expect(halfLoop(boxes.N4!, boxes.N6!, tall)).not.toBe(halfLoop(boxes.N6!, boxes.N4!, tall));
  });

  it("lets no arrow skip a column, where it would run behind a box", () => {
    const service = { ...CASE.nodes[3]!, id: "N8", target: "redis", label: "Cache" };
    const link = CASE.edges[1]!;
    const edges = [
      ...CASE.edges.filter((edge) => edge !== link),
      { ...link, source: "N2", target: "N8" },
      { ...link, source: "N8", target: "N4" },
    ];
    const { boxes } = graphLayout([...CASE.nodes, service], edges, false);
    const columns = [...new Set(Object.values(boxes).map((box) => box.x))].sort((a, b) => a - b);
    for (const edge of edges.filter((item) => !item.loop)) {
      expect(columns.indexOf(boxes[edge.target]!.x) - columns.indexOf(boxes[edge.source]!.x)).toBe(1);
    }
  });

  it("ends when the links form a circle", () => {
    const circle = [...CASE.edges, { ...CASE.edges[5]!, source: "N5", target: "N4" }];
    expect(Object.keys(graphLayout(CASE.nodes, circle, false).boxes)).toHaveLength(CASE.nodes.length);
  });
});

describe("test fixes", () => {
  it("shows one shop for each copy, with the counts and the best one apart", async () => {
    await mount(withCase());
    await goOn(...TO_FIXES);
    expect(heading()).toBe("A shorter waiting line brings the shop back.");
    expect(says()).toContain("4 fixes were tried, each on its own copy of the broken shop. 3 worked.");
    const best = screen.getByRole("region", { name: "Best of those tried" }).textContent;
    expect(best).toContain("Shorten the line at Orders");
    expect(best).toContain("1% of orders failed on the copy");
    expect(best).toContain("With a short line, an answer comes before Front door gives up and asks again.");
    const others = within(screen.getByRole("list", { name: "The other copies" })).getAllByRole("listitem");
    expect(others.map((item) => item.getAttribute("aria-label"))).toEqual([
      "Add 1 machine to Orders: Stays down",
      "Add 2 machines to Orders: Works",
      "Allow repeats for at most 10% of requests: Works",
      "No change: Stays down",
    ]);
    expect(labels()).toEqual(["Decide on this fix"]);
  });

  it("lists every try with its numbers in the details, failures included", async () => {
    await mount(withCase());
    await goOn(...TO_FIXES);
    await click(screen.getByText("Show details"));
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows).toHaveLength(5);
    expect(rows[0]!.textContent).toContain("100%");
    expect(rows[1]!.textContent).toContain("Shorten the line at Orders");
    expect(rows[1]!.textContent).toContain("Works after 1.1 seconds");
    expect(rows.filter((row) => row.textContent!.includes("Best of those tried"))).toEqual([rows[1]]);
    expect(screen.getByText(/all for the same \d+ seconds of shop time/)).toBeTruthy();
    expect(screen.getByText(new RegExp(CASE.proposal!.why.slice(0, 40)))).toBeTruthy();
    expect(screen.getByText(/“Add 1 machine to Orders” does nothing\. As many orders fail/)).toBeTruthy();
    expect(screen.getByText("More machines also work.")).toBeTruthy();
  });

  it("points out that one more machine does nothing, but only when that is so", () => {
    expect(surprise(CASE)?.name).toBe("Add 1 machine to Orders");
    const experiments = CASE.experiments.filter((item) => item.purpose !== "fix" || item.holds);
    expect(surprise({ ...CASE, experiments })).toBeNull();
  });

  it("says that more machines cost more only when they also work", () => {
    expect(machinesCostMore(CASE)).toBe(true);
    expect(machinesCostMore({ ...CASE, experiments: CASE.experiments.filter(({ id }) => id !== "X10") })).toBe(false);
  });

  it("names another kind of fix without a claim about the line", () => {
    const [change] = CASE.proposal!.changes;
    const changes = [{ ...change!, kind: "scale_out", changes: { replicas: 6 } }];
    expect(message(withCase({ proposal: proposal({ changes }) }), "fixes").title).toBe("This fix did best.");
    const experiments = CASE.experiments.map((item) => ({ ...item, holds: false }));
    const none = message(withCase({ status: "no_fix", proposal: null, experiments }), "fixes");
    expect(none.title).toBe("No fix brought the shop back.");
    expect(none.text).toContain("None worked.");
  });

  it("writes the names of fixes in plain words", () => {
    const plain = (name: string) => plainName({ ...CASE.experiments[0]!, name });
    expect(
      [
        "Stop calls from Front door to Orders for a while when most of them fail (circuit breaker)",
        "Allow repeated calls from Front door to Orders for at most 10% of requests",
        "Wait 1,000 ms before repeating a call from Front door to Orders",
        "Try calls from Front door to Orders 1 time instead of 3",
        "Allow 100 instead of 50 connections per machine from Orders to Payments",
        "Let in at most 600 requests a second at Front door",
        "Run 6 instead of 4 machines at Orders; Try calls from Front door to Orders 2 times instead of 3",
        "Something new",
      ].map(plain),
    ).toEqual([
      "Front door stops asking Orders for a while when most tries fail",
      "Front door may ask Orders again for at most 10% of its tries",
      "Front door waits 1,000 ms before it asks Orders again",
      "Front door asks Orders 1 time instead of 3",
      "Each machine at Orders may ask Payments for 100 things at once instead of 50",
      "Let in at most 600 orders a second at Front door",
      "Run 6 instead of 4 machines at Orders; Front door asks Orders 2 times instead of 3",
      "Something new",
    ]);
  });

  it("writes them short below the pictures", () => {
    const short = (name: string) => shortName({ ...CASE.experiments[0]!, name });
    expect(
      [
        "Stop calls from Front door to Orders for a while when most of them fail (circuit breaker)",
        "Allow repeated calls from Front door to Orders for at most 10% of requests",
        "Wait 1,000 ms before repeating a call from Front door to Orders",
        "Try calls from Front door to Orders 1 time instead of 3",
        "Try calls from Front door to Orders 2 times instead of 3",
        "Allow 40 instead of 20 connections per machine from Orders to Database",
        "Let in at most 600 requests a second at Front door",
        "Run 8 instead of 4 machines at Orders; Shorten the line at Orders from 1,000 to 100 per machine",
        "Undo the changed settings at Orders",
        "Something new",
      ].map(short),
    ).toEqual([
      "Stop asking while it fails",
      "Ask again at most 10% of the time",
      "Wait 1,000 ms, then ask again",
      "Ask once, not 3 times",
      "Ask 2 times, not 3",
      "40 connections, not 20",
      "At most 600 orders a second",
      "8 machines, not 4 + shorter waiting line",
      "Undo the changed settings",
      "Something new",
    ]);
  });

  it("says why the offer is the best only when the numbers say so", () => {
    expect(whyBest(CASE)).toBe("among the fewest failed orders, and only one setting to change");
    const change = (id: string, cost: number, failed_pct: number) =>
      CASE.experiments.map((item) => (item.id === id ? { ...item, cost, outcome: { ...item.outcome, failed_pct } } : item));
    expect(whyBest({ ...CASE, experiments: change("X7", 3, 1) })).toBe("");
    expect(whyBest({ ...CASE, experiments: change("X7", 1, 5) })).toBe("");
  });

  it("puts what works before what does not", () => {
    expect(rankFixes(CASE).map((fix) => fix.id)).toEqual(["X7", "X10", "X8", "X9"]);
  });
});

describe("you approve", () => {
  async function open(change: Partial<Case> = {}, api: Partial<Api> = {}) {
    const mounted = await mount(withCase(), api);
    await goOn(...TO_APPROVAL);
    if (Object.keys(change).length > 0) act(() => mounted.send(withCase(change)));
    return mounted;
  }
  /** The main button, once it can be pressed. */
  const decision = () => document.querySelector<HTMLButtonElement>(".go__main:not(:disabled)");
  /** The change in the exact words of the offer. */
  const offered = () => document.querySelector(".approve__change p")!.textContent;

  it("says exactly what changes, what to expect and the downside, and waits for a deliberate click", async () => {
    await open();
    expect(offered()).toBe(CASE.proposal!.text);
    expect(document.querySelector(".approve__change")!.textContent).toContain("4 machines, so 4,000 to 400 in total.");
    expect(picture()).toContain("On a copy, this brought the shop back. 1% of orders failed there, against 100% without a change.");
    expect(picture()).toContain(CASE.proposal!.risk);
    expect(picture()).toContain("Now: at most 4,000 wait");
    expect(picture()).toContain("After: at most 400 wait");
    expect(screen.getByText("In the simulated shop only. No real shop is touched.")).toBeTruthy();
    expect(screen.getByText(/This offer lasts 4:00 more/)).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
    expect(decision()).toBeNull();
    await settle(SETTLE_MS);
    expect(decision()?.textContent).toBe("Approve this change");
  });

  it("sends one approval however often it is pressed, and stays off afterwards", async () => {
    const decide = vi.fn(async () => ({}));
    await open({}, { decide });
    await settle(SETTLE_MS);
    const press = decision()!;
    await act(async () => {
      fireEvent.click(press);
      fireEvent.click(press);
    });
    expect(decide.mock.calls).toEqual([["approve", CASE.proposal]]);
    expect(press.disabled).toBe(true);
    expect(button("Not now").disabled).toBe(true);
    expect(screen.getByText("Your answer is in.")).toBeTruthy();
  });

  it("sends the offer that is on the screen, also when it was tested again meanwhile", async () => {
    const decide = vi.fn(async () => ({}));
    const newer = proposal({ id: "P-2", revision: 2, text: "Something newer" });
    await open({ revision: 2, proposal: newer }, { decide });
    expect(offered()).toBe("Something newer");
    await settle(SETTLE_MS);
    await click(decision()!);
    expect(decide.mock.calls).toEqual([["approve", newer]]);
  });

  it("sends the run and the revision that were on the screen", async () => {
    const send = vi.fn(async (_path: string, _init: RequestInit) => new Response("{}"));
    vi.stubGlobal("fetch", send);
    await httpApi.decide("decline", proposal());
    expect(send.mock.calls[0]![0]).toBe("/api/proposals/P-1/decline");
    expect(JSON.parse(send.mock.calls[0]![1].body as string)).toEqual({ run_id: "ab12cd34-1", revision: 1 });
  });

  it("shows a refusal, and lets the person decide again", async () => {
    await open({}, { decide: () => Promise.reject(new ApiError("stale_proposal", "The shop has changed.", 409)) });
    await settle(SETTLE_MS);
    await click(decision()!);
    expect(screen.getByRole("alert").textContent).toBe("The shop changed, so BLACKBOX is testing the fix again.");
    expect(decision()).toBeTruthy();
  });

  it("shows any other refusal in the words of the server", async () => {
    await open({}, { decide: () => Promise.reject(new ApiError("unreachable", "The simulator did not answer.", 0)) });
    await settle(SETTLE_MS);
    await click(decision()!);
    expect(screen.getByRole("alert").textContent).toBe("The simulator did not answer.");
  });

  it("explains a refusal until the new offer is there, and says that it is new", async () => {
    const note = () => document.querySelector(".go__note")!.textContent;
    const api = await open({}, { decide: () => Promise.reject(new ApiError("stale_proposal", "Old.", 409)) });
    expect(note()).toBe("");
    await settle(SETTLE_MS);
    await click(decision()!);
    for (const change of [
      { proposal: proposal({ status: "stale" }) },
      { status: "investigating" as const, proposal: proposal({ status: "stale" }) },
      { status: "investigating" as const, proposal: null },
    ]) {
      act(() => api.send(withCase(change)));
      expect(note()).toBe("The shop changed, so BLACKBOX is testing the fix again.");
    }
    act(() => api.send(withCase({ revision: 2, proposal: proposal({ id: "P-2", revision: 2 }) })));
    expect(note()).toBe("This is a new offer. The fix was tested again on the shop as it is now.");
    expect(screen.queryByRole("alert")).toBeNull();
    // It cannot be approved by a click that was meant for the old one.
    expect(decision()).toBeNull();
    await settle(SETTLE_MS);
    expect(decision()).toBeTruthy();
    // If it is not needed any more, nothing is being tested.
    act(() => api.send(withCase({ status: "closed", proposal: proposal({ status: "stale" }) }, HEALTHY)));
    expect(note()).toBe("");
  });

  it("does not move or start afresh when the AI adds its second opinion to the same offer", async () => {
    const rules = { ai: { ai: false, model: null, label: "Fixed rules" }, ai_named: [] };
    const decide = vi.fn(async () => ({}));
    const api = await mount(withCase(rules), { decide });
    await goOn(...TO_APPROVAL);
    await settle(SETTLE_MS);
    const press = decision()!;
    press.focus();
    act(() => api.send(withCase({ ai_named: ["H1", "H2"] })));
    expect(decision()).toBe(press);
    expect(document.activeElement).toBe(press);
    expect(document.querySelector(".go__note")!.textContent).toBe("");
    await click(press);
    expect(decide.mock.calls).toEqual([["approve", CASE.proposal]]);
  });

  it("starts afresh for a new revision", async () => {
    const api = await open();
    await settle(SETTLE_MS);
    expect(decision()).toBeTruthy();
    act(() => api.send(withCase({ revision: 2, proposal: proposal({ revision: 2 }) })));
    expect(decision()).toBeNull();
    await settle(SETTLE_MS);
    expect(decision()).toBeTruthy();
  });

  it.each([
    [{ status: "stale" as const }, /^Checking the fix again\./],
    [{ status: "expired" as const }, /^Checking the fix again\./],
    [{ expires_at_s: 90 }, /^Checking the fix again\./],
    [{ status: "declined" as const }, /^You said not now\./],
  ])("cannot be approved when %o", async (change, text) => {
    await open({ proposal: proposal(change) });
    await settle(SETTLE_MS);
    expect(screen.queryByRole("button", { name: "Not now" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Approve this change" })).toBeNull();
    expect(says()).toMatch(text);
  });

  it("stays here while the fix is checked again, and takes the new offer", async () => {
    const api = await open();
    act(() => api.send(withCase({ proposal: proposal({ status: "expired", expires_at_s: 99 }) })));
    expect(heading()).toBe("Checking the fix again.");
    act(() => api.send(withCase({ status: "investigating", proposal: proposal({ status: "stale" }) })));
    expect(heading()).toBe("Checking the fix again.");
    act(() => api.send(withCase({ status: "investigating", proposal: null })));
    expect(heading()).toBe("Checking the fix again.");
    act(() => api.send(withCase({ revision: 2, proposal: proposal({ id: "P-2", revision: 2 }) })));
    expect(heading()).toBe("May BLACKBOX make this change?");
    expect(step("Approve").getAttribute("aria-current")).toBe("step");
  });
});

describe("prove it", () => {
  it("lights one mark for each healthy second", async () => {
    await mount(withCase({ status: "watching", ...watch() }, { ...HEALTHY, t_s: 110 }));
    expect(heading()).toBe("Is the shop back?");
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("8");
    expect(document.querySelectorAll(".ticks i")).toHaveLength(20);
    expect(document.querySelectorAll(".ticks .is-lit")).toHaveLength(8);
    expect(screen.getByText(/So far it is 8, with 50 seconds left/)).toBeTruthy();
    expect(picture()).toContain("predicted: within seconds. Measured: not yet.");
  });

  it("puts the measured recovery next to the predicted one, then runs the same storm again", async () => {
    const send = vi.fn(async () => ({}));
    const recovered = watch({ status: "recovered", actual_s: 1.4, text: "Orders are back." });
    const api = await mount(withCase({ status: "recovered", ...recovered }, { ...HEALTHY, headline: "The shop is healthy again." }), {
      break: send,
    });
    // The server withholds the credit when something else may have brought the shop back.
    expect(heading()).toBe("It recovered after your fix.");
    const headline = "The fix worked. The shop is selling again.";
    act(() => api.send(withCase({ status: "recovered", ...recovered }, { ...HEALTHY, headline })));
    expect(heading()).toBe("Your fix worked. The shop is selling again.");
    expect(picture()).toContain("back within seconds, as predicted.");
    expect(screen.getByText(/after 1\.1 seconds\. Measured here: 1\.4 seconds/)).toBeTruthy();
    await goOn("Break it again");
    expect(send).toHaveBeenCalledWith({ scenario: "retry_storm" });
    const active_faults = [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s: 42 }];
    act(() => api.send(withCase({ status: "recovered", ...recovered }, { ...HEALTHY, active_faults })));
    expect(says()).toMatch(/Some orders may still fail/);
    expect(primary()).toEqual([]);
  });

  it("says plainly that it did not recover", async () => {
    await mount(withCase({ status: "not_recovered", ...watch({ status: "not_recovered", text: "34% of orders still fail." }) }));
    expect(says()).toMatch(
      /It did not recover in time.*not served normally in the time allowed. Customers have trouble now/,
    );
    expect(picture()).toContain("Measured: not in time");
  });

  /** The shop as it goes on after the change at 100: bad until `bad`, then well until `now`. */
  const goingOn = (bad: number, now: number, faults: number[] = [], preset = false): ShopState => {
    const t_s = Array.from({ length: now + 1 }, (_, t) => t);
    const failed = t_s.map((t) => (t >= 30 && t < bad ? 160 : 0));
    return {
      ...HEALTHY,
      t_s: now,
      headline: "The faults are gone and the shop is healthy again.",
      history: { t_s, ok_rps: failed.map((rps) => 800 - rps), failed_rps: failed, latency_ms: t_s.map(() => 190) },
      events: faults.flatMap((at, id) => [
        { id: 3 * id, t_s: at, kind: "fault", text: "Broken." },
        ...(preset ? [{ id: 3 * id + 1, t_s: at, kind: "planted", text: "Not true." }] : []),
        ...(at + 5 <= now ? [{ id: 3 * id + 2, t_s: at + 5, kind: "fault_end", text: "Over." }] : []),
      ]),
    };
  };
  const notRecovered = {
    status: "not_recovered" as const,
    ...watch({ status: "not_recovered", text: "It did not recover. 15.7% of requests still fail." }),
  };
  const recovered = { status: "recovered" as const, ...watch({ status: "recovered", actual_s: 0.6, text: "Recovered." }) };

  it("does not say that it is down while the shop is healthy", async () => {
    await mount(withCase(notRecovered, goingOn(175, 200, [30])));
    expect(says()).toMatch(/It recovered late.*took longer than the check allows. Customers are served normally again/);
    expect(picture()).toContain("Measured: too late");
    expect(document.body.textContent).not.toMatch(/did not recover|15\.7%/);
    // "Find out why" would be refused now, because nobody suffers.
    expect(labels()).toEqual(["Break it again"]);
  });

  it("takes the server's time for a late recovery, also when the next storm runs", async () => {
    const text = "It recovered late, 75 seconds after the change. The limit was 60 seconds.";
    const late = { status: "not_recovered" as const, ...watch({ status: "not_recovered", actual_s: 75, text }) };
    const api = await mount(withCase(late, goingOn(175, 200, [30])));
    expect(heading()).toBe("It recovered late.");
    expect(picture()).toContain("Measured: after 75 seconds of shop time.");
    const sick = { ...goingOn(999, 230, [30, 210]), users: COLLAPSED.users, served_normally: false };
    act(() => api.send(withCase(late, sick)));
    expect(says()).toMatch(/It had recovered. This is new trouble.*came back, but late.*have trouble again/);
    expect(document.body.textContent).not.toMatch(/did not recover/);
  });

  it("says that a recovery is over when the next storm hurts, and afterwards what was measured", async () => {
    const active_faults = [{ kind: "traffic", target: "users", magnitude: 1.3, ends_in_s: 12 }];
    const users = { ok_rps: 640, failed_rps: 160, failed_rate: 0.2, latency_ms: 726 };
    const storm = { ...goingOn(999, 200, [30, 150]), users, served_normally: false };
    const api = await mount(withCase(recovered, { ...storm, active_faults }));
    expect(says()).toMatch(/New problems, with your fix in place\. *Some customers cannot order right now/);
    expect(document.body.textContent).not.toMatch(/fix worked|selling again/);
    act(() => api.send(withCase(recovered, storm)));
    expect(says()).toMatch(/It had recovered. This is new trouble/);

    act(() => api.send(withCase(recovered, goingOn(170, 200, [30, 150]))));
    expect(heading()).toBe("The shop came back by itself.");
    expect(says()).toContain("Up to 2 in 10 orders failed while it was broken.");
  });

  describe("the same storm again", () => {
    // Everything fails in the first storm and a fifth of it in the second one.
    const story = (now: number, faults = [30, 150], preset = true) => {
      const state = goingOn(170, now, faults, preset);
      state.history.failed_rps = state.history.t_s.map((t) => (t >= 30 && t < 100 ? 800 : t >= 150 && t < 170 ? 160 : 0));
      state.history.ok_rps = state.history.failed_rps.map((rps) => 800 - rps);
      return state;
    };
    const sick = { users: { ok_rps: 640, failed_rps: 160, failed_rate: 0.2, latency_ms: 726 }, served_normally: false };
    const active_faults = [{ kind: "traffic", target: "users", magnitude: 1.3, ends_in_s: 12 }];
    const rows = () => [...document.querySelectorAll(".compare section")].map((row) => row.textContent);

    it("is put next to the first one while it runs, and when it is over", async () => {
      const api = await mount(withCase(recovered, { ...story(160), ...sick, active_faults }));
      expect(heading()).toBe("Same problems, with your fix in place.");
      expect(rows()).toEqual([
        "First time10 of 10 orders failed, and it stayed down.",
        "Same problems, with your fix2 of 10 orders failed at the worst moment so far.",
      ]);
      act(() => api.send(withCase(recovered, story(200))));
      expect(heading()).toBe("This time the shop came back by itself.");
      expect(rows()[1]).toBe("Same problems, with your fix2 of 10 orders failed at the worst moment, and it came back by itself.");
      expect(document.querySelectorAll(".compare .order--lost")).toHaveLength(12);
    });

    it("asks whether the shop comes back while the last orders clear, and speaks of new trouble only if it lasts", async () => {
      const ended = (now: number): ShopState => {
        const state = { ...story(now), ...sick };
        return { ...state, events: [...state.events, { id: 99, t_s: 170, kind: "fault_end", text: "It is over." }] };
      };
      const api = await mount(withCase(recovered, ended(171)));
      expect(says()).toMatch(/^The problems are over\. Is the shop coming back\?Clearing the last orders\./);
      expect(primary()).toEqual([]);
      expect(phraseOf(withCase(recovered, ended(171)), "prove")).toBe("What now?");
      // The comparison stays, without a claim about how it ends.
      expect(rows()[1]).toBe("Same problems, with your fix2 of 10 orders failed at the worst moment so far.");
      expect(document.body.textContent).not.toContain("whole story");
      // The list of problems is empty a moment before the server writes that they ended.
      act(() => api.send(withCase(recovered, { ...story(152), ...sick })));
      expect(heading()).toBe("The problems are over. Is the shop coming back?");
      act(() => api.send(withCase(recovered, ended(183))));
      expect(heading()).toBe("It had recovered. This is new trouble.");
      act(() => api.send(withCase(recovered, story(200))));
      expect(document.body.textContent).toContain("That’s the whole story. Try a different problem under More.");
    });

    it("keeps what was seen when the server has forgotten it", async () => {
      const api = await mount(withCase(recovered, story(200)));
      const later = story(500);
      const from = (values: number[]) => values.slice(380);
      const { t_s, ok_rps, failed_rps, latency_ms } = later.history;
      later.history = { t_s: from(t_s), ok_rps: from(ok_rps), failed_rps: from(failed_rps), latency_ms: from(latency_ms) };
      later.events = later.events.slice(2);
      act(() => api.send(withCase(recovered, later)));
      expect(rows()[0]).toContain("10 of 10 orders failed");
      expect(rows()[1]).toContain("2 of 10 orders failed");
    });

    it("gives the fix no credit when the comparison is not fair or shows nothing", () => {
      const shown = (found: Partial<Case>, state: ShopState) => messageOf(withCase(found, state), "prove", SYSTEM).title;
      expect(shown(recovered, story(200))).toBe("This time the shop came back by itself.");
      const neutral = "The shop came back by itself.";
      expect(shown(recovered, story(200, [30, 150], false))).toBe(neutral);
      const idleWell = CASE.experiments.map((item) => (item.id === "X5" ? { ...item, holds: true } : item));
      expect(shown({ ...recovered, experiments: idleWell }, story(200))).toBe(neutral);
      const asBad = story(200);
      asBad.history.failed_rps = asBad.history.t_s.map((t) => (t >= 30 && t < 170 ? 800 : 0));
      asBad.history.ok_rps = asBad.history.failed_rps.map((rps) => 800 - rps);
      expect(shown(recovered, asBad)).toBe(neutral);
    });

    it("does not guess the worst moment of a storm whose start was not seen", () => {
      const late = story(200);
      late.history = { t_s: [160, 200], ok_rps: [800, 800], failed_rps: [0, 0], latency_ms: [190, 190] };
      expect(stormsOf([], late).map(({ worst }) => worst)).toEqual([null, null]);
      expect(messageOf(withCase(recovered, late), "prove", SYSTEM).text).toBe("Nothing was changed this time.");
    });
  });

  it("gives no time for a late recovery after another storm", async () => {
    await mount(withCase(notRecovered, goingOn(260, 290, [30, 200])));
    expect(says()).toContain("That took longer than the check allows. Customers are served normally again.");
    expect(picture()).toContain("Measured: too late");
  });

  it("does not blame the fix when the shop was broken again during the check", async () => {
    const api = await mount(withCase(notRecovered, goingOn(175, 200, [30, 110])));
    expect(says()).toMatch(/You broke it again.*says nothing about your fix.*Customers are served normally again/);
    expect(picture()).toContain("Measured: not known");
    expect(document.body.textContent).not.toMatch(/did not recover|15\.7%|not enough/);
    expect(labels()).toEqual(["Break it again"]);

    const active_faults = [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s: 42 }];
    const sick = { ...goingOn(999, 130, [30, 110]), users: COLLAPSED.users, served_normally: false };
    act(() => api.send(withCase({ status: "watching", ...watch() }, { ...sick, active_faults })));
    expect(heading()).toBe("You broke it again.");
    act(() => api.send(withCase(notRecovered, sick)));
    expect(labels()).toEqual(["Find out why again"]);
  });

  it("does not call a long slowdown normal", async () => {
    const slow: ShopState = {
      ...goingOn(0, 300, [30]),
      users: { ...HEALTHY.users, latency_ms: 451 },
      served_normally: false,
      headline: "The shop is slow.",
    };
    slow.history.latency_ms = slow.history.t_s.map(() => 451); // Nothing better is in the recorded time.
    const text = "It did not recover. Customers wait 451 ms.";
    const outcome = { status: "not_recovered" as const, ...watch({ status: "not_recovered", text }) };
    const api = await mount(withCase(outcome, slow));
    expect(says()).toMatch(/It did not recover in time.*Customers have trouble now/);
    expect(picture()).toContain("10 of 10 orders get through, slowly");
    expect(document.body.textContent).not.toMatch(/recovered late|normally again|cannot order/);
    expect(labels()).toEqual(["Find out why again"]);

    act(() => api.send(slow));
    expect(heading()).toBe("The problem is over, but the shop is still in trouble. Why?");
    expect(message({ ...slow, t_s: 32 }, "break").button).toBeUndefined();
  });

  it("does not claim that the shop is well when the server does not say so", async () => {
    const silent = (state: ShopState): ShopState => ({ ...state, served_normally: undefined, headline: "" });
    const claim = /recovered late|normally again|served again|by itself|shop is back|is working|selling again|still have trouble/i;
    const api = await mount(withCase(notRecovered, silent(goingOn(175, 200, [30]))));
    expect(heading()).toBe("It did not recover in time.");
    for (const state of [
      withCase(notRecovered, silent(goingOn(175, 200, [30]))),
      withCase(notRecovered, silent(goingOn(175, 200, [30, 110]))),
      withCase({ ...BLANK, status: "closed" }, silent(goingOn(170, 200, [30, 150]))),
      withCase(recovered, silent(goingOn(170, 200, [30, 150]))),
    ]) {
      act(() => api.send(state));
      expect(document.body.textContent).not.toMatch(claim);
      expect(labels()).toEqual(["Break it again"]);
    }
    // Failed orders need no normal wait to compare with, so they still count.
    act(() => api.send(withCase(notRecovered, silent({ ...goingOn(999, 230, [30]), users: COLLAPSED.users }))));
    expect(labels()).toEqual(["Find out why again"]);
  });

  it("offers no investigation before customers have suffered long enough for one", () => {
    const at = (now: number) => ({ ...goingOn(999, now), users: COLLAPSED.users, served_normally: false });
    expect(message(at(32), "break").button).toBeUndefined();
    expect(message(at(40), "break").button?.label).toBe("Find out why");
  });

  it("says what was measured in the second storm, not that the shop is safe now", async () => {
    const api = await mount(withCase(recovered, goingOn(170, 200, [30, 150])));
    const measured = "Up to 2 in 10 orders failed while it was broken.";
    expect(says()).toContain(measured);
    act(() => api.send(withCase({ ...BLANK, status: "closed" }, goingOn(170, 200, [30, 150]))));
    expect(says()).toContain(measured);
    expect(document.body.textContent).not.toMatch(/safe|cannot break|can't break|never again/i);
  });

  describe("never contradicts the live shop", () => {
    const outcome = (status: "recovered" | "not_recovered", text: string, actual_s: number | null = null) => ({
      status,
      ...watch({ status, text, actual_s }),
    });
    const again = "It did not recover in time. Customers are served again by now.";
    const noAnswer = { ...BLANK, hypotheses: CASE.hypotheses, status: "no_fix" as const, summary: "I could not explain this." };
    const cases: [string, Partial<Case> | null][] = [
      ["no case", null],
      ["investigating", { ...BLANK, status: "investigating" }],
      ["investigating again", { status: "investigating" }],
      ["failed", { status: "failed" }],
      ["recovering", { status: "recovering", proposal: null }],
      ["not explained", noAnswer],
      ["no fix", { status: "no_fix", proposal: null }],
      ["offered", {}],
      ["stale", { proposal: proposal({ status: "stale" }) }],
      ["expired", { proposal: proposal({ status: "expired" }) }],
      ["declined", { proposal: proposal({ status: "declined" }) }],
      ["closed", { status: "closed", proposal: proposal({ status: "stale" }) }],
      ["closed without an answer", { ...BLANK, status: "closed" }],
      ["watching", { status: "watching", ...watch() }],
      ["recovered", outcome("recovered", "Recovered. Customers have been fine for 20 seconds.", 0.6)],
      ["not recovered", outcome("not_recovered", "It did not recover. 15.7% of requests still fail.")],
      ["not recovered, then served", outcome("not_recovered", again)],
      ["late", outcome("not_recovered", "It recovered late, 75 seconds after the change. The limit was 60 seconds.", 75)],
    ];
    const well =
      /(are|being) served|normally again|been fine|shop is back|got well|(came back|recovered) by itself|shop is working|still works|selling again|fix worked|(?<!had )recovered\.|was not needed|shop came back without/i;
    // As a title this is the last word. "It recovered late, 75 seconds after the change" is history.
    const late = /recovered late(?!,)|took longer than/i;
    const unwell =
      /cannot order|wait too long|have trouble|trouble again|new trouble|is wrong|requests still fail|kept waiting|still stuck|still in trouble|keeps the shop stuck|coming back\?|clearing the last/i;
    const some = { ok_rps: 640, failed_rps: 160, failed_rate: 0.2, latency_ms: 726 };
    const slow = { ...HEALTHY.users, latency_ms: 451 };
    const lives: [string, Partial<ShopState>, RegExp[]][] = [
      ["served", { served_normally: true }, [unwell]],
      ["some orders fail", { served_normally: false, users: some }, [well, late]],
      ["all orders fail", { served_normally: false, users: COLLAPSED.users }, [well, late]],
      ["slow", { served_normally: false, users: slow }, [well, late]],
      ["not said, few fail", { served_normally: undefined }, [well, unwell]],
      ["not said, some fail", { served_normally: undefined, users: some }, [well, late]],
    ];
    const active_faults = [{ kind: "crash", target: "auth", magnitude: 1, ends_in_s: 42 }];
    // Broken only before the change, during its check, and after it.
    const storms = [[30], [30, 110], [30, 190]];

    it.each(cases.flatMap(([name, found]) => lives.map((live) => [name, live[0], found, live] as const)))(
      "%s, %s",
      async (_name, _live, found, [, live, forbidden]) => {
        // The person has opened every step before, so that each one can be looked at.
        const api = await mount(withCase());
        await goOn(...TO_APPROVAL);
        for (const faults of storms) {
          for (const preset of [false, true]) {
            for (const moment of ["over", "breaking", "just over"]) {
              for (const now of [192, 230]) {
                const past = goingOn(live.users?.failed_rate ? 999 : 175, now, faults, preset);
                if (moment === "just over") past.events.push({ id: 99, t_s: now - 1, kind: "fault_end", text: "It is over." });
                const breaking = moment === "breaking" ? active_faults : [];
                const state = { ...past, headline: "", ...live, active_faults: breaking };
                act(() => api.send(found ? withCase(found, state) : state));
                for (const item of document.querySelectorAll<HTMLButtonElement>(".rail button:not(:disabled)")) {
                  fireEvent.click(item);
                  // What a screen reader said last stays for some seconds. It is the title that was there then.
                  const spoken = document.querySelector(".say [role=status]")!.textContent!;
                  const page = document.body.textContent!.replace(spoken, "");
                  for (const claim of forbidden) expect(page).not.toMatch(claim);
                  // The last orders of the problems are not new trouble.
                  if (moment === "just over") expect(page).not.toMatch(/new trouble|trouble again/);
                }
              }
            }
          }
        }
      },
    );
  });

  it("survives a state that it does not know", async () => {
    const unknown = { status: "superseded", ...watch({ status: "superseded" as never, text: "Something newer happened." }) };
    await mount(withCase(unknown as never, goingOn(100, 130)));
    expect(says()).toContain("Something newer happened.");
    expect(document.body.textContent).not.toContain("undefined");
    expect(primary()).toHaveLength(1);
  });

  it("moves the focus to the result after an approval, but not away from something else", async () => {
    const api = await mount(withCase());
    await goOn(...TO_APPROVAL);
    await settle(SETTLE_MS);
    const press = document.querySelector<HTMLButtonElement>(".go__main")!;
    press.focus();
    await click(press);
    act(() => api.send(withCase({ status: "watching", ...watch() })));
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));

    button("More").focus();
    act(() => api.send(withCase(recovered, HEALTHY)));
    expect(document.activeElement).toBe(button("More"));
  });
});

describe("moving through the story", () => {
  it("opens one step at a time, and only when the person asks for it", async () => {
    const api = await mount(withCase({ ...BLANK, status: "investigating" }));
    act(() => api.send(withCase()));
    const open = () => [...document.querySelectorAll(".rail button:not(:disabled)")].map((item) => item.textContent);
    expect(open()).toEqual(["Break"]);
    expect(step("Break").getAttribute("aria-current")).toBe("step");
    await goOn("See why");
    expect(open()).toEqual(["Break", "Why"]);
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
    await goOn("See which fixes work", "Decide on this fix");
    expect(open()).toEqual(["Break", "Why", "Fixes", "Approve"]);
  });

  it("keeps the step a person opened until the shop is changed", async () => {
    const api = await mount(withCase());
    await goOn(...TO_FIXES);
    act(() => api.send(withCase({ revision: 2 }, { ...COLLAPSED, t_s: 101 })));
    expect(step("Fixes").getAttribute("aria-current")).toBe("step");
    act(() => api.send(withCase({ status: "watching", ...watch() })));
    expect(step("Result").getAttribute("aria-current")).toBe("step");
  });

  it("goes back to the start after a reset in the middle of it", async () => {
    const api = await mount(withCase());
    await goOn(...TO_APPROVAL);
    act(() => api.send({ ...HEALTHY, run_id: "test-2" }));
    expect(step("Break").getAttribute("aria-current")).toBe("step");
    expect(document.querySelectorAll(".rail button:not(:disabled)")).toHaveLength(1);
    expect(screen.queryByText("Not now")).toBeNull();
    expect(labels()).toEqual(["Break it"]);
  });

  it("closes the details when another step is opened", async () => {
    await mount(withCase());
    await click(screen.getByText("Show details"));
    expect(document.querySelector("details")!.open).toBe(true);
    await goOn("See why");
    expect(document.querySelector("details")!.open).toBe(false);
  });

  it("shows the live shop when the incident ended by itself", async () => {
    const api = await mount(withCase());
    await goOn(...TO_APPROVAL);
    act(() => api.send(withCase({ status: "closed", proposal: proposal({ status: "stale" }) }, HEALTHY)));
    expect(heading()).toBe("This was not needed.");
    await click(step("Break"));
    expect(heading()).toBe("The shop came back by itself.");
    const active_faults = [{ kind: "latency", target: "redis", magnitude: 100, ends_in_s: 42 }];
    expect(message(withCase({ status: "closed" }, { ...HEALTHY, active_faults }), "break").button).toBeUndefined();
  });

  it("tests the same fixes again after a no, and offers the new one afresh", async () => {
    const api = await mount(withCase());
    await goOn(...TO_APPROVAL);
    act(() => api.send(withCase({ proposal: proposal({ status: "declined" }) })));
    expect(labels()).toEqual(["Test the fixes again"]);
    act(() => api.send(withCase({ status: "investigating", proposal: proposal({ status: "declined" }) })));
    expect(heading()).toBe("Checking the fix again.");
    act(() => api.send(withCase({ revision: 2, proposal: proposal({ id: "P-2", revision: 2 }) })));
    await settle(SETTLE_MS);
    expect(labels()).toEqual(["Approve this change"]);
  });

  it("does not carry a refusal over to the next offer", async () => {
    const decide = () => Promise.reject(new ApiError("stale_proposal", "The shop has changed.", 409));
    const api = await mount(withCase(), { decide });
    await goOn(...TO_APPROVAL);
    await settle(SETTLE_MS);
    await click(document.querySelector<HTMLButtonElement>(".go__main")!);
    expect(screen.getByRole("alert")).toBeTruthy();
    act(() => api.send(withCase({ revision: 2, proposal: proposal({ id: "P-2", revision: 2 }) })));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
