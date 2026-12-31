import type { Case, Check, Experiment, FaultRequest, ShopState, SystemInfo } from "../contract";
import { labelOf, numberWord, problemName, seconds } from "../format";
import {
  brokenAgainAt,
  comparison,
  inTrouble,
  isClearing,
  isSameAgain,
  isServed,
  isSuffering,
  lastStorm,
  LOOKS_SOON,
  PATIENCE_S,
  secondsLeft,
  stormsOf,
  trouble,
  verdict,
  waitedFor,
  waiting,
  type Storm,
} from "./live";
import { searchMessage, weaknessToTry } from "./weakness";

export const STEPS = ["break", "why", "fixes", "approve", "prove"] as const;
export type StepId = (typeof STEPS)[number];

export const fixesOf = (found: Case) => found.experiments.filter((experiment) => experiment.purpose === "fix");

/** It was there, but the same trouble comes without it. The server counts it as rejected too. */
export const isNotNeeded = ({ status, reason }: Check) => status === "rejected" && reason === "not_needed";

export const ruledOut = (found: Case) =>
  found.checks.filter((check) => check.status === "rejected" && !isNotNeeded(check)).length;

/**
 * Where the page is without a press. Results are opened one by one by the person, so only a change
 * that was approved moves the page.
 */
export const currentStep = (state: ShopState | null): StepId => (state?.case?.recovery ? "prove" : "break");

/** Whether there is something to show for a step. */
export function isReached(step: StepId, found: Case | null): boolean {
  if (step === "break") return true;
  if (!found) return false;
  if (step === "why") return found.status !== "investigating" || isExplained(found);
  if (step === "fixes") return fixesOf(found).length > 0;
  // Someone who is deciding stays there while the offer is tested again.
  return step === "approve" ? found.proposal !== null || found.status === "investigating" : found.recovery !== null;
}

/** The one thing a step says, and the one thing to do. */
export interface Message {
  title: string;
  text: string;
  button?:
    | { label: string; does: "investigate" | "resume" | StepId }
    /** Breaks the shop with these problems, or with those of the scenario. */
    | { label: string; does: "break it"; faults?: FaultRequest[] };
}

const lookAgain = (label: string) => ({ label, does: "investigate" as const });
const breakAgain = { label: "Break it again", does: "break it" as const };

/** Whether nobody looks for the cause, although it is time. The server starts soon after the problems end. */
const isForgotten = (state: ShopState) =>
  isSuffering(state) && state.active_faults.length === 0 && !isClearing(state);

/** What to do once a case is over: look for a cause if nobody does, else break the shop again. */
function onward(state: ShopState): Message["button"] {
  if (isForgotten(state)) return lookAgain("Find out why");
  return inTrouble(state) || state.active_faults.length > 0 ? undefined : breakAgain;
}

const PURPOSE =
  "Online shops can crash on a busy night and stay down. BLACKBOX breaks a practice shop, finds out why, and tests which fix brings it back.";

/** The problems are over and customers still suffer. This is the question that the page answers. */
function stuckTitle(state: ShopState): string {
  const at = brokenAgainAt(state, -Infinity);
  if (at === null) return `${trouble(state)}. Why?`;
  const problems = state.events.filter(({ kind, t_s }) => kind === "fault" && t_s === at).length;
  const over = problems === 1 ? "The problem is over" : `The ${numberWord(problems).toLowerCase()} problems are over`;
  return `${over}, but the shop is still ${state.users.failed_rate >= 0.5 ? "stuck" : "in trouble"}. Why?`;
}

function breakMessage(state: ShopState, storms: readonly Storm[]): Message {
  const { case: found, active_faults } = state;
  const active = active_faults.length > 0;
  const wasBroken = brokenAgainAt(state, -Infinity) !== null;
  const title = inTrouble(state)
    ? active
      ? `${trouble(state)}.`
      : stuckTitle(state)
    : !isServed(state)
      ? "This is the practice shop."
      : active
        ? "The shop still works."
        : wasBroken
          ? "The shop is working again."
          : "The shop is working.";

  if (found?.recovery) {
    return { title, text: "This is the shop right now.", button: { label: "Back to the result", does: "prove" } };
  }
  switch (found?.status) {
    case "investigating":
      return { title, text: "Looking for the cause. Every idea is tested on a copy." };
    case "failed":
      return {
        title,
        text: "The search for the cause stopped with an error. The shop was not changed.",
        button: isSuffering(state) ? lookAgain("Try again") : onward(state),
      };
    case "recovering":
      return { title, text: "On a copy it came back without a change. Watch whether it does here too." };
    case "awaiting_approval":
    case "no_fix":
      return {
        title,
        text: isExplained(found) ? "BLACKBOX found out why." : "BLACKBOX has finished its tests.",
        button: { label: "See why", does: "why" },
      };
  }
  if (active) {
    const left = secondsLeft(state);
    const what = active_faults.length === 1 ? "The problem ends" : "The problems end";
    const ends = `${what} in about ${seconds(Math.max(1, Math.ceil(left)))}.`;
    return { title, text: `${ends} If the shop does not come back then, BLACKBOX looks for the cause.` };
  }
  if (isForgotten(state)) return { title, text: "BLACKBOX can test every idea on a copy.", button: lookAgain("Find out why") };
  if (inTrouble(state)) return { title, text: LOOKS_SOON };
  if (found?.status === "closed") {
    return isServed(state)
      ? { title: "The shop came back by itself.", text: lastStorm(storms), button: breakAgain }
      : { title: "The case is closed.", text: "Nothing was changed this time.", button: breakAgain };
  }
  return { title, text: PURPOSE, button: { label: "Break it", does: "break it" } };
}

const sentences = (text: string) => text.split(/(?<=[.?!])\s+/).filter(Boolean);

/** What keeps the shop down, if it is a loop: the full line and the repeats feed each other. */
export const loopOf = (found: Case) =>
  found.hypotheses.find(({ id, kind }) => kind === "retry_loop" && found.sustaining.includes(id)) ?? null;

export const isExplained = (found: Case) => found.triggers.length + found.sustaining.length > 0;

/** Who asks again, and whom. The second one has the full line. */
export function loopEnds(found: Case, system: SystemInfo) {
  const loop = loopOf(found);
  if (!loop) return null;
  const [from = "", to = from] = loop.target.split("->");
  return { from, to, fromLabel: labelOf(system, from), toLabel: labelOf(system, to) };
}

/** What started it, in two or three words each. */
export function startedIt(found: Case, system: SystemInfo): string[] {
  return found.hypotheses
    .filter(({ id }) => found.triggers.includes(id))
    .map((cause) => problemName(system, cause) ?? cause.text);
}

/** The answer in at most three short sentences. In the past once customers are served. */
function answer(found: Case, state: ShopState, system: SystemInfo): Pick<Message, "title" | "text"> {
  const now = inTrouble(state);
  const loop = loopEnds(found, system);
  if (loop) {
    const { fromLabel, toLabel } = loop;
    if (!now) {
      return {
        title: "Asking again and again kept the shop stuck.",
        text: `${fromLabel} asked ${toLabel} again each time it got no answer, and that kept the waiting line full.`,
      };
    }
    const keeps = `${fromLabel} asks ${toLabel} again each time it gets no answer, and that keeps the waiting line full.`;
    const over = state.active_faults.length === 0 && found.triggers.length > 0;
    return { title: "Asking again and again keeps the shop stuck.", text: over ? `What started it is over. But ${keeps}` : keeps };
  }
  const [title = "", text = ""] = sentences(found.summary);
  return { title, text: now ? text : text.replace(/^What keeps it down:/, "What kept it down:") };
}

/** The copy on which nobody asked again, if it came back. */
export function calmCopy(found: Case): Experiment | null {
  const loop = loopOf(found);
  const ids = found.checks.find((check) => check.hypothesis_id === loop?.id)?.experiment_ids ?? [];
  return (
    found.experiments.find(
      ({ id, basis, purpose, holds, changes }) =>
        ids.includes(id) && basis === "live_copy" && purpose === "diagnostic" && holds && changes[0]?.kind === "retry_policy",
    ) ?? null
  );
}

/** Why the answer can be believed, in one short line. */
export function proofOf(found: Case, system: SystemInfo): string {
  const proved = found.triggers.length + found.sustaining.length;
  const how = calmCopy(found)
    ? `Proved on a copy: when ${loopEnds(found, system)!.fromLabel} stopped asking again, the shop came back.`
    : `${numberWord(proved)} ${proved === 1 ? "cause" : "causes"} proved by experiment.`;
  const wrong = found.hypotheses.filter(
    ({ id, proposed_by }) =>
      proposed_by === "log" &&
      found.checks.some((check) => check.hypothesis_id === id && check.status === "rejected" && !isNotNeeded(check)),
  );
  const [claim, ...more] = wrong;
  if (!claim) return how;
  const blamed = system.services.find(({ name }) => name === claim.target);
  if (more.length === 0 && claim.kind === "slow_component" && blamed?.kind === "database") {
    return `${how} A log message blamed the database. That was wrong.`;
  }
  return `${how} ${numberWord(wrong.length)} ${more.length === 0 ? "warning" : "warnings"} turned out to be wrong.`;
}

/** Who had the ideas. The verdicts always come from tests. */
export function whoFound(found: Case): string {
  if (!found.summary) return "";
  if (!found.ai.ai) return "Found by fixed rules and tests, without AI.";
  // The server counts exactly what became of each. After a new test this is no longer its last word.
  const last = found.steps.at(-1)?.text ?? "";
  if (/^The AI then suggested /.test(last)) return last.replace(/\.?$/, ".");
  // Also those that the rules had tested before the AI answered.
  const ideas = found.ai_named?.length ?? found.hypotheses.filter(({ proposed_by }) => proposed_by === "ai").length;
  const proved = found.triggers.length + found.sustaining.length;
  const suspects = `AI suggested ${ideas === 0 ? "no" : ideas} ${ideas === 1 ? "suspect" : "suspects"}.`;
  if (proved === 0) return ideas > 0 ? `${suspects} The tests settled nothing.` : "";
  return `${suspects} Tests proved ${proved} ${proved === 1 ? "cause" : "causes"} and ruled out ${ruledOut(found)}.`;
}

const BEING_CHECKED = { title: "Checking the fix again.", text: "The shop may have changed since the test. Nothing was changed." };

function whyMessage(found: Case, state: ShopState, system: SystemInfo): Message {
  const tried = fixesOf(found).length > 0;
  if (found.status === "failed") {
    return {
      title: "The search for the cause stopped with an error.",
      text: "So there is no answer. The shop was not changed.",
      button: isSuffering(state) ? lookAgain("Try again") : onward(state),
    };
  }
  if (found.status === "recovering") {
    return isServed(state)
      ? { title: "It got well by itself.", text: "No change was needed." }
      : { title: "It should get well by itself.", text: "On a copy it did, without a change. Watch the orders." };
  }
  const button = tried
    ? { label: found.proposal ? "See which fixes work" : "See what was tried", does: "fixes" as const }
    : found.status === "no_fix"
      ? lookAgain("Look again")
      : onward(state);
  if (isExplained(found)) return { ...answer(found, state, system), button };
  if (found.status === "closed" && !found.summary) {
    return { title: "It ended before there was an answer.", text: "So nothing was proved, and nothing was changed.", button };
  }
  return { title: "The cause is not proved.", text: sentences(found.summary)[0] ?? "", button };
}

/** The one change of the offer, if it only makes a waiting line shorter. */
export function shorterLine(found: Case) {
  const [change, ...more] = found.proposal?.changes ?? [];
  return change?.kind === "load_shedding" && "queue" in change.changes && more.length === 0 ? change : null;
}

/**
 * How many can wait now and after the change, on all machines together. Null if that is not the offer.
 * The text names the length for one machine, and the live state the length for all of them.
 */
export function lineLengths(found: Case, state: ShopState) {
  const change = shorterLine(found);
  const service = state.services.find(({ name }) => name === change?.target);
  const [, old, short] = /from ([\d,]+) to ([\d,]+) per machine/.exec(change?.text ?? "") ?? [];
  const number = (text = "") => Number(text.replaceAll(",", ""));
  if (!service || !number(old) || !number(short)) return null;
  const now = service.queue_limit;
  const machines = now / number(old);
  return { now, after: machines * number(short), machines };
}

/** Why a shorter line helps, if that is the fix and asking again is the trouble. */
export function whyShorter(found: Case, system: SystemInfo): string {
  const loop = loopEnds(found, system);
  if (!loop || shorterLine(found)?.target !== loop.to) return "";
  return `With a short line, an answer comes before ${loop.fromLabel} gives up and asks again.`;
}

function fixesMessage(found: Case, state: ShopState): Message {
  const { proposal } = found;
  if (found.status === "investigating" || proposal?.status === "stale") {
    if (found.status !== "closed" && found.status !== "failed") return BEING_CHECKED;
  }
  const fixes = fixesOf(found);
  const worked = fixes.filter((fix) => fix.holds).length;
  const tried = fixes.length === 1 ? "One fix was tried on a" : `${fixes.length} fixes were tried, each on its own`;
  const text = `${tried} copy of the broken shop. ${worked === 0 ? "None" : worked} worked.`;
  if (!proposal) {
    return {
      title: worked === 0 ? "No fix brought the shop back." : "No fix is offered.",
      text,
      button: found.status === "no_fix" ? lookAgain("Look again") : onward(state),
    };
  }
  const title = shorterLine(found) ? "A shorter waiting line brings the shop back." : worked === 1 ? "One fix brings the shop back." : "This fix did best.";
  if (found.status === "closed" || found.status === "failed") return { title, text, button: onward(state) };
  switch (proposal.status) {
    case "applied":
      return { title, text, button: found.recovery ? { label: "See what came of it", does: "prove" } : undefined };
    case "declined":
      return { title, text, button: lookAgain("Test the fixes again") };
    default:
      return { title, text, button: { label: "Decide on this fix", does: "approve" } };
  }
}

/** Whether a person can still decide. The offer can run out before the server says so. */
export const isOpen = (found: Case, now: number) =>
  found.status === "awaiting_approval" && found.proposal?.status === "pending" && found.proposal.expires_at_s > now;

function approveMessage(found: Case, state: ShopState): Message {
  if (isOpen(found, state.t_s)) return { title: "May BLACKBOX make this change?", text: "Nothing happens without your yes." };
  switch (found.status) {
    case "closed":
      return isServed(state)
        ? { title: "This was not needed.", text: "The shop came back without a change.", button: onward(state) }
        : { title: "This is not offered any more.", text: "Nothing was changed.", button: onward(state) };
    case "failed":
      return { title: "This is not offered any more.", text: "The tests stopped with an error. Nothing was changed.", button: onward(state) };
    case "no_fix":
      return { title: "This is not offered any more.", text: "In the last test no fix worked. Nothing was changed.", button: lookAgain("Look again") };
    case "investigating":
      return BEING_CHECKED;
  }
  const { proposal } = found;
  if (proposal?.status === "applied") {
    return {
      title: "You approved this.",
      text: "The change was made.",
      button: found.recovery ? { label: "See what came of it", does: "prove" } : undefined,
    };
  }
  const again = lookAgain("Test the fixes again");
  if (proposal?.status === "declined") return { title: "You said not now.", text: "Nothing was changed.", button: again };
  // The server tests an old offer again by itself. An older server waits to be asked.
  const late = proposal?.status === "expired" && state.t_s - proposal.expires_at_s >= PATIENCE_S;
  return { ...BEING_CHECKED, button: late ? again : undefined };
}

function proveMessage(found: Case, state: ShopState, storms: readonly Storm[]): Message {
  const outcome = verdict(state);
  if (!outcome || !found.recovery) return { title: "This is what came of the change.", text: "" };
  const { tone, title, text } = outcome;
  const breaking = state.active_faults.length > 0;
  if (tone === "clearing") return { title, text };
  switch (found.status) {
    case "watching":
      return { title, text };
    case "recovered":
      if (breaking) {
        const both = comparison(state, storms);
        const now = inTrouble(state) ? `${trouble(state)} right now.` : "Some orders may still fail.";
        return {
          title: `${isSameAgain(storms, found.recovery.applied_at_s) ? "Same" : "New"} problems, with your fix in place.`,
          text: both ? `${now} The first time it stayed down.` : `${now} Watch whether the shop comes back.`,
        };
      }
      if (inTrouble(state)) {
        const button = onward(state);
        return { title, text: button ? "Find out what started it this time." : "Watch whether the shop comes back.", button };
      }
      if (isServed(state) && brokenAgainAt(state, found.recovery.applied_at_s) !== null) {
        return comparison(state, storms)
          ? { title: "This time the shop came back by itself.", text: "The problems were the same. Your fix made the difference.", button: breakAgain }
          : { title: "The shop came back by itself.", text: lastStorm(storms), button: breakAgain };
      }
      return { title, text, button: breakAgain };
    default:
      if (tone === "broken_again" && breaking) return { title, text };
      if (isSuffering(state)) return { title, text, button: lookAgain("Find out why again") };
      return { title, text, button: inTrouble(state) ? undefined : breakAgain };
  }
}

/** What the page says for a step. Nothing in it may contradict what the live shop does now. */
export function messageOf(
  state: ShopState,
  shown: StepId,
  system: SystemInfo,
  storms: readonly Storm[] = stormsOf([], state),
): Message {
  const weakness = shown === currentStep(state) ? weaknessToTry(state) : null;
  if (weakness) {
    const button = { label: "Run it on the shop", does: "break it" as const, faults: weakness.faults };
    return { title: "A hidden weakness was found.", text: state.discovery!.text, button };
  }
  const search = shown === currentStep(state) ? searchMessage(state) : null;
  const message = { ...stepMessage(state, shown, system, storms), ...search };
  const asks = message.button?.does === "investigate";
  // After a fix that worked, the page is about how the shop does with it.
  const answered = shown === currentStep(state) && state.case?.status !== "recovered";
  const wait = asks || answered ? waiting(state) : null;
  // Where the page only waits, nothing comes while the shop is paused. An open offer has its own buttons.
  const offered = shown === "approve" && state.case !== null && isOpen(state.case, state.t_s);
  if (!state.running && (wait || (!message.button && !offered))) {
    // The tests run on copies, so they go on.
    const text = state.case?.status === "investigating" ? message.text : "The shop is paused.";
    return { ...message, text, button: { label: "Continue", does: "resume" } };
  }
  if (wait) {
    message.text = wait.text;
    if (asks && wait.asked) message.button = undefined;
  } else if (answered && !search) {
    message.text = waitedFor(state) ?? message.text;
  }
  // "Again" means the problems that the person saw last.
  const faults = storms.at(-1)?.weakness?.faults;
  return message.button === breakAgain && faults ? { ...message, button: { ...breakAgain, faults } } : message;
}

function stepMessage(state: ShopState, shown: StepId, system: SystemInfo, storms: readonly Storm[]): Message {
  const found = state.case;
  if (!found || shown === "break") return breakMessage(state, storms);
  if (shown === "why") return whyMessage(found, state, system);
  if (shown === "fixes") return fixesMessage(found, state);
  return shown === "approve" ? approveMessage(found, state) : proveMessage(found, state, storms);
}

/** One thing to say now. It does the same as the button, or is answered with what is on the screen. */
export function phraseOf(state: ShopState | null, shown: StepId): string {
  const status = state?.case?.status;
  if (state && shown === currentStep(state) && weaknessToTry(state)) return "Run it on the shop";
  if (!state || status === "investigating" || status === "recovering") return "What now?";
  if (status === "awaiting_approval") {
    if (state.case?.proposal?.status === "stale") return "What now?";
    return shown === "break" || shown === "why" ? "What did you find?" : "Apply it";
  }
  if (status === "no_fix") return "What did you find?";
  if (status === "watching") return "Is it fixed?";
  if (status === "recovered" && state.active_faults.length > 0) return "Is it fixed?";
  if (verdict(state)?.tone === "clearing" || waiting(state)?.asked) return "What now?";
  if (isSuffering(state)) return "Save it";
  if (state.active_faults.length > 0 || inTrouble(state)) return "What now?";
  return status === "recovered" || status === "not_recovered" || status === "closed" ? "Break it again" : "Break it";
}

/** The copy of the live shop that nobody touched. */
export const doNothing = (found: Case) =>
  found.experiments.find((experiment) => experiment.purpose === "baseline" && experiment.basis === "live_copy");

/** The offered fix, then what works, then what does not, each with the fewest failures first. */
export function rankFixes(found: Case): Experiment[] {
  const best = found.proposal?.experiment_id;
  const group = (fix: Experiment) => (fix.id === best ? 0 : fix.holds ? 1 : 2);
  return fixesOf(found).sort((a, b) => group(a) - group(b) || a.outcome.failed_pct - b.outcome.failed_pct);
}

/** A fix that people expect to work and that changes almost nothing. More machines first. */
export function surprise(found: Case): Experiment | null {
  const idle = doNothing(found);
  if (!idle) return null;
  const useless = fixesOf(found).filter(
    (fix) => !fix.holds && Math.abs(fix.outcome.failed_pct - idle.outcome.failed_pct) < 2,
  );
  return useless.find((item) => item.changes.some((change) => change.kind === "scale_out")) ?? useless[0] ?? null;
}

/** Whether more machines alone also bring the shop back, but at a higher price than the offer. */
export function machinesCostMore(found: Case): boolean {
  const offer = found.experiments.find(({ id }) => id === found.proposal?.experiment_id);
  return fixesOf(found).some(
    ({ holds, changes, cost }) =>
      holds && changes.every(({ kind }) => kind === "scale_out") && offer?.cost != null && cost !== null && cost > offer.cost,
  );
}

/** What the server calls a change, and the same without words that only engineers use. */
const PLAIN: [RegExp, string][] = [
  [/^Stop calls from (.+) to (.+) for a while when most of them fail \(circuit breaker\)$/, "$1 stops asking $2 for a while when most tries fail"],
  [/^Allow repeated calls from (.+) to (.+) for at most (\d+%) of requests$/, "$1 may ask $2 again for at most $3 of its tries"],
  [/^Wait ([\d,]+) ms before repeating a call from (.+) to (.+)$/, "$2 waits $1 ms before it asks $3 again"],
  [/^Try calls from (.+) to (.+) (\d+ times?) instead of (\d+)$/, "$1 asks $2 $3 instead of $4"],
  [/^Allow (\d+) instead of (\d+) connections per machine from (.+) to (.+)$/, "Each machine at $3 may ask $4 for $1 things at once instead of $2"],
  [/^Let in at most ([\d,]+) requests a second at (.+)$/, "Let in at most $1 orders a second at $2"],
];

/** The name of a fix for the pictures. The details and the offer keep the exact one. */
export const plainName = ({ name }: Experiment) =>
  name
    .split("; ")
    .map((part) => {
      const known = PLAIN.find(([exact]) => exact.test(part));
      return known ? part.replace(...known) : part;
    })
    .join("; ");

/** The same in a few words, for the small pictures. Where it is changed is in the details. */
const SHORT: [RegExp, string][] = [
  [/^Stop calls from .+ \(circuit breaker\)$/, "Stop asking while it fails"],
  [/^Allow repeated calls from .+ for at most (\d+%) of requests$/, "Ask again at most $1 of the time"],
  [/^Wait ([\d,]+) ms before repeating a call from .+$/, "Wait $1 ms, then ask again"],
  [/^Try calls from .+ 1 time instead of (\d+)$/, "Ask once, not $1 times"],
  [/^Try calls from .+ (\d+) times instead of (\d+)$/, "Ask $1 times, not $2"],
  [/^Allow (\d+) instead of (\d+) connections per machine from .+$/, "$1 connections, not $2"],
  [/^Let in at most ([\d,]+) requests a second at .+$/, "At most $1 orders a second"],
  [/^Run (\d+) instead of (\d+) machines at .+$/, "$1 machines, not $2"],
  [/^Shorten the line at .+ from ([\d,]+) to ([\d,]+) per machine$/, "Shorter waiting line"],
  [/^Undo the changed settings.*$/, "Undo the changed settings"],
];

/** "Run 5 instead of 4 machines at Orders" becomes "5 machines, not 4". */
export const shortName = ({ name }: Experiment) =>
  name
    .split("; ")
    .map((part, i) => {
      const known = SHORT.find(([exact]) => exact.test(part));
      const short = known ? part.replace(...known) : part;
      return i > 0 ? short.charAt(0).toLowerCase() + short.slice(1) : short;
    })
    .join(" + ");

/** Why the offer is the best one, where the rule of the ranking and the numbers of the tests say so. */
export function whyBest(found: Case): string {
  const working = fixesOf(found).filter(({ holds }) => holds);
  const offer = working.find(({ id }) => id === found.proposal?.experiment_id);
  if (!offer || working.length < 2) return "";
  const fewest = Math.min(...working.map(({ outcome }) => outcome.failed_pct));
  // Within 2 points counts as equal. A cost of 1 is one changed setting, and a machine costs more.
  return offer.outcome.failed_pct <= fewest + 2 && offer.cost === 1
    ? "among the fewest failed orders, and only one setting to change"
    : "";
}

/** What became of the copy, in two words. */
export const fate = ({ holds, outcome }: Experiment) =>
  holds ? "Works" : outcome.recovery_s === null ? "Stays down" : "Does not last";

export const result = (experiment: Experiment) =>
  experiment.holds && experiment.outcome.recovery_s
    ? `Works after ${seconds(experiment.outcome.recovery_s)}`
    : fate(experiment);
