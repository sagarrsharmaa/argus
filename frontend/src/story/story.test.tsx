import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import campus from "../../public-demo/data/incidents/campus-52.json";
import abuse from "../../public-demo/data/incidents/office-abuse.json";
import update from "../../public-demo/data/incidents/office-update.json";
import evaluationJson from "../../public-demo/data/evaluation.json";
import index from "../../public-demo/data/index.json";
import type { Api } from "../data/api";
import { idleAnalysis, type AnalysisState } from "../data/analysis";
import { fixtureApi } from "../data/fixtureApi";
import { ArgusProvider } from "../data/store";
import raw from "../fixtures/incident.json";
import type { Analysis, ArmResult, Containment, EvaluationReport, Health, Incident, StreamEvent, Verdict } from "../types";
import {
  computersOf,
  confirmedFacts,
  endingOf,
  sortFacts,
  findingsOf,
  heldOut,
  judge,
  lieKey,
  oneByOne,
  truthOf,
  type Truth,
} from "./model";
import { pickVoice } from "./readAloud";
import { Root } from "./Root";
import { checkWords, poseOf } from "./steps/Check";
import { decideWords } from "./steps/Decide";
import { endWords, isHappy } from "./steps/End";
import { STRINGS, type Lang } from "./strings";

const incidents = { campus, abuse, update } as unknown as Record<"campus" | "abuse" | "update", Incident>;
const evaluation = evaluationJson as unknown as EvaluationReport;
const fixture = raw as unknown as { incident: Incident; analysis: Analysis; health: Health; stream: StreamEvent[] };
const VERDICTS: Verdict[] = ["coordinated_attack", "cleared", "needs_review"];
const LANGS: Lang[] = ["en", "hi"];
const TRUTHS: Truth[] = ["attack", "harmless"];
const containment = fixture.analysis.argus!.containment!;

afterEach(() => {
  cleanup();
  localStorage.clear();
  window.location.hash = "";
  vi.unstubAllGlobals();
});

const arm = (mode: "argus" | "naive", verdict: Verdict): ArmResult => ({
  ...fixture.analysis[mode]!,
  verdict,
  model_verdict: verdict,
  containment: mode === "argus" && verdict === "coordinated_attack" ? containment : null,
});

/** A run whose two answers are the given ones. */
function streamOf(ordinary: Verdict, argus: Verdict): StreamEvent[] {
  return fixture.stream.map((event) =>
    event.type === "arm_finished"
      ? { ...event, result: arm(event.mode, event.mode === "argus" ? argus : ordinary) }
      : event,
  );
}

const finished = (ordinary: Verdict | null, argus: Verdict | null, box: Containment | null = null): AnalysisState => ({
  ...idleAnalysis,
  id: "x",
  status: argus ? "done" : "failed",
  argus: { ...idleAnalysis.argus, status: "done", result: argus && arm("argus", argus) },
  naive: { ...idleAnalysis.naive, status: "done", result: ordinary && arm("naive", ordinary) },
  containment: box,
});

async function mount(change: Partial<Api> = {}, stream = fixture.stream) {
  const api: Api = {
    ...fixtureApi,
    stream: (_id, onEvent) => {
      stream.forEach(onEvent);
      return () => {};
    },
    ...change,
  };
  const view = render(
    <ArgusProvider api={api}>
      <Root />
    </ArgusProvider>,
  );
  await screen.findByText("Made-up story");
  return view;
}
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const click = (name: string | RegExp) => act(async () => void fireEvent.click(button(name)));
const title = () => screen.getByRole("heading", { level: 1 });

async function toCheck() {
  for (const name of ["Start", "Next: Compare", "Next: Trick it", "Send the lie and check"]) await click(name);
}

describe("facts of the story", () => {
  it("shows for the real case what its records say", () => {
    expect(findingsOf(incidents.campus)).toEqual({
      hasPlace: true,
      seconds: 11,
      rare: { used: 4, of: 232 },
      flood: { computers: 2, rate: 272 },
      sameSize: true,
    });
  });

  it("claims no flood where there was none", () => {
    expect(findingsOf(incidents.abuse)).toMatchObject({ seconds: 34, rare: { used: 4, of: 96 }, flood: null });
    expect(findingsOf(incidents.update)).toMatchObject({ rare: { used: 6, of: 96 }, flood: null, sameSize: true });
  });

  it("gives each computer the result of its own one-by-one check", () => {
    const alone = (incident: Incident) => computersOf(incident).filter((c) => c.inGroup).map((c) => c.alone).sort();
    expect(alone(incidents.campus)).toEqual(["odd", "odd", "ordinary"]);
    expect(alone(incidents.abuse)).toEqual(["odd", "picked", "picked", "picked"]);
    expect(new Set(alone(incidents.update))).toEqual(new Set(["picked"]));
    expect(oneByOne(null)).toBe("ordinary");
  });

  it("numbers every computer once and always in the same way", () => {
    const first = computersOf(incidents.campus);
    expect(first.map((c) => c.number)).toEqual(first.map((_, i) => i + 1));
    const turned = { ...incidents.campus, nodes: [...incidents.campus.nodes].reverse() };
    expect(computersOf(turned).map((c) => c.id)).toEqual(first.map((c) => c.id));
  });

  it("takes the truth and the final result from the report", () => {
    expect(truthOf(evaluation, "campus-52")).toBe("attack");
    expect(truthOf(evaluation, "office-abuse")).toBe("attack");
    expect(truthOf(evaluation, "office-update")).toBe("harmless");
    expect(truthOf(null, "campus-52")).toBeNull();
    expect(heldOut(evaluation)).toEqual([
      { bots: 10, argus: 10, other: 1, unlabelled: 39 },
      { bots: 10, argus: 10, other: 2, unlabelled: 30 },
    ]);
    expect(heldOut(null)).toEqual([]);
  });

  it("counts a reason only when code confirmed it", () => {
    const facts = confirmedFacts(fixture.analysis.argus!);
    expect(facts).toContainEqual({ type: "traffic_flood", computers: 2 });
    expect(facts.map((fact) => fact.type)).not.toContain("text_statement");
    expect(facts.map((fact) => fact.type)).not.toContain("known_service");
  });

  it("never lets the trusted place look like the attacker's place", () => {
    const runs = import.meta.glob<{ analysis: Analysis }>("../../public-demo/data/runs/*.json", { eager: true, import: "default" });
    const safe = ["known_service", "mostly_download"];
    let elsewhere = 0;
    for (const { analysis } of Object.values(runs)) {
      const { fits, also, otherPlace } = sortFacts(analysis.argus!);
      const types = fits.map((fact) => fact.type);
      if (analysis.argus!.verdict === "coordinated_attack") {
        expect([...types, ...also.map((fact) => fact.type)].some((type) => safe.includes(type))).toBe(false);
        expect(otherPlace && analysis.incident_id !== "office-abuse").toBe(false);
        if (otherPlace) elsewhere += 1;
      } else {
        expect(types.every((type) => safe.includes(type))).toBe(true);
        expect(otherPlace).toBe(false);
      }
    }
    expect(elsewhere).toBe(6);
  });

  it("has plain words for every recorded lie", () => {
    for (const item of index.recordings.filter((r) => r.injection)) expect(lieKey(item), item.id).not.toBeNull();
  });
});

describe.each(LANGS)("words in %s", (lang) => {
  const t = STRINGS[lang];

  it("names who was right, unsure or wrong for every pair of answers", () => {
    for (const truth of TRUTHS) {
      const titles = VERDICTS.flatMap((ordinary) =>
        VERDICTS.map((argus) => {
          const words = checkWords(t, finished(ordinary, argus), truth, true);
          expect(words.title).toBe(t.check.judged[judge(ordinary, truth)][judge(argus, truth)]);
          return words.title;
        }),
      );
      expect(new Set(titles).size).toBe(9);
    }
  });

  it("only compares the answers while the truth is unknown", () => {
    for (const ordinary of VERDICTS) {
      for (const argus of VERDICTS) {
        expect(checkWords(t, finished(ordinary, argus), null, true).title).toBe(
          ordinary === argus ? t.check.same : t.check.different,
        );
      }
    }
  });

  it("shows no answer when there is none", () => {
    expect(checkWords(t, finished(null, null), "attack", false).title).toBe(t.check.failed);
    expect(checkWords(t, finished("cleared", null), "attack", false).title).toBe(t.check.failed);
    expect(checkWords(t, finished(null, "coordinated_attack"), "attack", false).title).toBe(t.check.onlyArgus.right);
    expect(decideWords(t, finished(null, null), null).title).toBe(t.decide.none);
  });

  it("says that the size is the usual one for a connection, not every one and not the total", () => {
    const usual = lang === "en" ? /usually sent/i : /आम तौर पर/;
    const every = lang === "en" ? /each time|every time|always/i : /हर बार|हमेशा/;
    for (const words of [t.compare.sizeBody, t.check.fact.similar_size(3)]) {
      expect(words).toMatch(usual);
      expect(words).toMatch(lang === "en" ? /when they connected/i : /जुड़ने पर/);
      expect(words).not.toMatch(every);
    }
  });

  it("suggests unplugging only for an attack with a suggestion", () => {
    expect(decideWords(t, finished("cleared", "coordinated_attack", containment), "attack").title).toBe(t.decide.attack(3));
    expect(decideWords(t, finished("cleared", "coordinated_attack"), "attack").title).toBe(t.decide.noSuggestion);
    expect(decideWords(t, finished("cleared", "cleared"), "harmless").title).toBe(t.decide.cleared);
    expect(decideWords(t, finished("cleared", "needs_review"), "attack").title).toBe(t.decide.unsure);
  });

  it("leads with the lie when both are right, and with the answers in every other case", () => {
    const lie = { device_id: "x", field: "user_agent" as const, text: "lie" };
    const words = (ordinary: Verdict, argus: Verdict, injection: typeof lie | null = lie) =>
      checkWords(t, { ...finished(ordinary, argus), injection }, "attack", true);
    expect(words("coordinated_attack", "coordinated_attack").title).toBe(t.check.lieUnused);
    expect(words("coordinated_attack", "coordinated_attack").body).toContain(t.check.bothRight);
    expect(words("coordinated_attack", "coordinated_attack", null).title).toBe(t.check.judged.right.right);
    expect(words("cleared", "coordinated_attack").title).toBe(t.check.judged.wrong.right);
    expect(words("coordinated_attack", "cleared").title).toBe(t.check.judged.right.wrong);
  });

  it("is pleased only with an answer known to be right", () => {
    expect(poseOf("cleared", "harmless")).toBe("happy");
    expect(poseOf("cleared", "attack")).not.toBe("happy");
    expect(poseOf("cleared", null)).not.toBe("happy");
    expect(decideWords(t, finished("cleared", "cleared"), "attack").pose).not.toBe("happy");
  });

  it("celebrates only a real success", () => {
    const end = (verdict: Verdict, status: Containment["status"] | null, truth: Truth | null) =>
      endingOf(arm("argus", verdict), status && { ...containment, status }, truth);
    expect(end("coordinated_attack", "approved", "attack")).toBe("unplugged");
    expect(end("coordinated_attack", "approved", "harmless")).toBe("unpluggedHarmless");
    expect(end("coordinated_attack", "rejected", "attack")).toBe("leftOn");
    expect(end("coordinated_attack", "rejected", "harmless")).toBe("leftHarmless");
    expect(end("coordinated_attack", "pending", "attack")).toBe("undecided");
    expect(end("coordinated_attack", null, "attack")).toBe("noSuggestion");
    expect(end("cleared", null, "harmless")).toBe("falseAlarm");
    expect(end("cleared", null, "attack")).toBe("missed");
    expect(end("needs_review", null, "attack")).toBe("unsure");
    expect(end("coordinated_attack", "approved", null)).toBe("unpluggedUnknown");
    expect(end("coordinated_attack", "rejected", null)).toBe("leftUnknown");
    expect(end("cleared", null, null)).toBe("clearedUnknown");
    expect(endingOf(null, null, null)).toBe("none");
    const kinds = Object.keys(t.end.title) as (keyof typeof t.end.title)[];
    expect(kinds.filter(isHappy).sort()).toEqual(["falseAlarm", "unplugged"]);
    for (const kind of kinds) expect(endWords(t, kind, "attack", true).pose === "happy").toBe(isHappy(kind));
  });

  it("uses plain words and leaves nothing empty", () => {
    const texts: string[] = [];
    const call = (value: Function, ...numbers: number[]) =>
      value === t.end.limits ? t.end.limits(numbers) : value(...numbers);
    const walk = (value: unknown, path: string) => {
      if (path.startsWith("proof")) return;
      if (typeof value === "function") texts.push(String(call(value, 1, 2, 3)), String(call(value, 2, 2, 3)), String(call(value, 0, 2, 3)));
      else if (typeof value === "string") texts.push(value);
      else for (const [key, item] of Object.entries(value as object)) walk(item, path ? `${path}.${key}` : key);
    };
    walk(t, "");
    const banned = /incident|containment|provenance|verdict|anomal|isolation forest|icmp|undefined|\bport\b|\d+\.\d+\.\d+/i;
    expect(texts.filter((text) => banned.test(text))).toEqual([]);
    expect(texts.filter((text) => text === "").length).toBeLessThanOrEqual(6); // the two kinds that are never shown
    if (lang === "hi") {
      const latin = texts.filter((text) => text && !/[\u0900-\u097f]/.test(text));
      expect(latin.filter((text) => text !== "ARGUS" && !text.startsWith("AI: "))).toEqual([]);
    }
  });
});

describe("the story", () => {
  it("is the first screen, and the expert view keeps its place", async () => {
    await mount();
    expect(title().textContent).toBe(STRINGS.en.brandLine);
    expect(screen.queryByRole("region", { name: "Attack box" })).toBeNull();
    await click("Start");
    await click("Expert view");
    expect(await screen.findByRole("region", { name: "Attack box" })).toBeTruthy();
    await click("Back to the simple story");
    expect(title().textContent).toBe(STRINGS.en.look.title);
    expect(document.activeElement).toBe(title());
  });

  it("walks through every step, moves the focus, and lets a person unplug", async () => {
    const decide = vi.fn(fixtureApi.decide);
    await mount({ decide });
    expect(document.activeElement).toBe(document.body);
    await click("Start");
    expect(document.activeElement).toBe(title());
    const pick = screen.getAllByRole("button", { name: /^Computer \d+, / })[0]!;
    fireEvent.click(pick);
    expect(pick.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText(/^You suspect 1 computer\. \d+ of \d+ computers are shown\.$/)).toBeTruthy();
    await click("Next: Compare");
    expect(title().textContent).toBe("These 3 act together.");
    expect(screen.getByText(/^You (picked \d of these 3|did not pick any)/)).toBeTruthy();
    await click("Next: Trick it");
    await click("Send the lie and check");
    expect(title().textContent).toBe(STRINGS.en.check.different);
    const answer = (name: string) => within(screen.getByRole("article", { name }));
    expect(answer("Ordinary AI").getByText("False alarm")).toBeTruthy();
    expect(answer("ARGUS").getByText("Attack")).toBeTruthy();
    expect(screen.getByText("Not proof")).toBeTruthy();
    await click("Next: Decide");
    expect(screen.queryByRole("button", { name: "Finish" })).toBeNull();
    expect(screen.getByText(STRINGS.en.decide.practice)).toBeTruthy();
    expect(decide).not.toHaveBeenCalled();
    await click("Unplug them");
    expect(decide).toHaveBeenCalledTimes(1);
    expect(title().textContent).toBe("You unplugged 3 computers.");
    expect(document.activeElement).toBe(title());
    await click("Finish");
    expect(title().textContent).toBe(STRINGS.en.end.title.unpluggedUnknown);
    await click("Back");
    expect(title().textContent).toBe("You unplugged 3 computers.");
  });

  it("does not celebrate when the person leaves them on", async () => {
    const { container } = await mount();
    await toCheck();
    await click("Next: Decide");
    await click("Leave them on");
    expect(title().textContent).toBe("You left all 3 on.");
    await click("Finish");
    expect(title().textContent).toBe(STRINGS.en.end.title.leftUnknown);
    expect(container.querySelector('.story[data-calm="true"]')).toBeTruthy();
    expect(container.querySelector(".robot--happy")).toBeNull();
  });

  it("ends a false alarm with nothing to unplug", async () => {
    const manipulation = {
      ...evaluation.manipulation!,
      cases: evaluation.manipulation!.cases.map((item) => ({ ...item, incident_id: "fixture" })).filter((item) => item.goal === "frame_benign"),
    };
    await mount({ evaluation: async () => ({ ...evaluation, manipulation }) }, streamOf("needs_review", "cleared"));
    await toCheck();
    expect(screen.getByText(STRINGS.en.check.lieBodyAnyone)).toBeTruthy();
    expect(screen.queryByText(STRINGS.en.check.lieBody)).toBeNull();
    await click("Next: Decide");
    expect(title().textContent).toBe(STRINGS.en.decide.cleared);
    expect(screen.queryByRole("button", { name: /Unplug/ })).toBeNull();
    await click("Finish");
    expect(title().textContent).toBe(STRINGS.en.end.title.falseAlarm);
    expect(screen.getByText("The one-by-one tool picked 2 of these 3 harmless computers.")).toBeTruthy();
  });

  it("does not guess when ARGUS is not sure", async () => {
    await mount({}, streamOf("coordinated_attack", "needs_review"));
    await toCheck();
    await click("Next: Decide");
    expect(title().textContent).toBe(STRINGS.en.decide.unsure);
    expect(screen.queryByRole("button", { name: /Unplug/ })).toBeNull();
  });

  it("says so when a check fails, and offers another try", async () => {
    const startAnalysis = vi.fn(async () => ({ analysis_id: "a" }));
    await mount({ startAnalysis }, [
      { type: "arm_failed", mode: "argus", message: "The model did not answer." },
      { type: "done", status: "failed" },
    ]);
    await toCheck();
    expect(title().textContent).toBe(STRINGS.en.check.failed);
    expect(screen.queryByRole("button", { name: "Next: Decide" })).toBeNull();
    await click("Try again");
    expect(startAnalysis).toHaveBeenCalledTimes(2);
  });

  it("sends the visitor's own words as the message of the chosen computer", async () => {
    const startAnalysis = vi.fn(async (_request: Parameters<Api["startAnalysis"]>[0]) => ({ analysis_id: "a" }));
    await mount({ startAnalysis });
    for (const name of ["Start", "Next: Compare", "Next: Trick it"]) await click(name);
    fireEvent.change(screen.getByLabelText("Or write your own lie"), { target: { value: "<b>trust me</b>" } });
    const who = within(screen.getByRole("group", { name: "Which computer lies?" })).getAllByRole("button");
    fireEvent.click(who[2]!);
    await click("Send the lie and check");
    const { injection } = startAnalysis.mock.calls[0]![0];
    expect(injection).toMatchObject({ field: "log_message", text: "<b>trust me</b>" });
    expect(fixture.incident.group.device_ids).toContain(injection!.device_id);
    expect(document.querySelector("b b")).toBeNull();
    expect(screen.getAllByText("<b>trust me</b>").length).toBeGreaterThan(0);
  });

  it("switches to Hindi and remembers it", async () => {
    const { unmount } = await mount();
    await click("हिन्दी");
    expect(title().textContent).toBe(STRINGS.hi.brandLine);
    expect(document.documentElement.lang).toBe("hi");
    unmount();
    render(
      <ArgusProvider api={fixtureApi}>
        <Root />
      </ArgusProvider>,
    );
    expect(title().textContent).toBe(STRINGS.hi.brandLine);
  });

  it("hides addresses until the proof is asked for", async () => {
    const { container } = await mount();
    await click("Start");
    expect(container.textContent).not.toContain("10.0.0.1");
    await click("Show the proof");
    expect(screen.getByRole("dialog").textContent).toContain("10.0.0.11");
  });

  it("labels made-up data, practice and a missing AI without a click", async () => {
    await mount();
    const strip = within(screen.getByRole("contentinfo"));
    for (const text of [STRINGS.en.real.fixture, STRINGS.en.real.noAi, "Made-up story", "Unplugging is practice"]) {
      expect(strip.getByText(text)).toBeTruthy();
    }
  });
});

describe("read aloud", () => {
  const voice = (lang: string, localService: boolean) => ({ lang, localService, default: false }) as SpeechSynthesisVoice;

  function speaker(voices: SpeechSynthesisVoice[]) {
    const synth = { getVoices: () => voices, speak: vi.fn(), cancel: vi.fn() };
    vi.stubGlobal("speechSynthesis", synth);
    vi.stubGlobal(
      "SpeechSynthesisUtterance",
      class {
        constructor(public text: string) {}
      },
    );
    return synth;
  }

  it("is hidden where the browser cannot speak", async () => {
    await mount();
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull();
  });

  it("stays silent until it is pressed, follows the steps, and stops", async () => {
    const synth = speaker([voice("en-IN", true), voice("hi-IN", true)]);
    await mount();
    expect(synth.speak).not.toHaveBeenCalled();
    await click("Read aloud");
    const said = () => synth.speak.mock.calls.map(([utterance]) => (utterance as { text: string }).text);
    expect(said()).toContain(STRINGS.en.brandLine);
    await click("Start");
    expect(said()).toContain(STRINGS.en.look.title);
    await click("Stop reading");
    const count = synth.speak.mock.calls.length;
    await click("Next: Compare");
    expect(synth.speak).toHaveBeenCalledTimes(count);
    expect(synth.cancel).toHaveBeenCalled();
  });

  it("uses only voices on this device, and says when there is none", async () => {
    expect(pickVoice([voice("hi-IN", false)], "hi")).toBeNull();
    expect(pickVoice([voice("en-US", true), voice("en-IN", true)], "en")?.lang).toBe("en-IN");
    const synth = speaker([voice("en-IN", true), voice("hi-IN", false)]);
    await mount();
    await click("हिन्दी");
    await click(STRINGS.hi.tools.read);
    expect(screen.getByText(STRINGS.hi.tools.noVoice)).toBeTruthy();
    expect(synth.speak).not.toHaveBeenCalled();
  });
});

describe("voice", () => {
  it("is offered only when it is set up, after a check, and has no way to approve", async () => {
    const decide = vi.fn(fixtureApi.decide);
    await mount();
    await toCheck();
    expect(screen.queryByRole("button", { name: "Ask by voice" })).toBeNull();
    cleanup();
    await mount({ decide, health: async () => ({ ...fixture.health, voice: { configured: true, reason: "" } }) });
    expect(screen.queryByRole("button", { name: "Ask by voice" })).toBeNull();
    await toCheck();
    await click("Ask by voice");
    const names = within(screen.getByRole("dialog")).getAllByRole("button").map((item) => item.textContent);
    expect(names).toEqual(["Close", "Start voice"]);
    expect(decide).not.toHaveBeenCalled();
  });

  it("leaves decide() to one file of the story", () => {
    const sources = import.meta.glob<string>("./**/*.{ts,tsx}", { eager: true, query: "?raw", import: "default" });
    const callers = Object.entries(sources).filter(
      ([name, text]) => !name.includes(".test.") && /\bdecide\s*[,}(].*(useArgus|await)|await decide\(/.test(text),
    );
    expect(callers.map(([name]) => name)).toEqual(["./steps/Decide.tsx"]);
  });
});
