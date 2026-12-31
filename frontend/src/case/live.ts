import type { FaultRequest, ShopState } from "../contract";
import { seconds } from "../format";

export const LOOKS_SOON = "BLACKBOX looks for the cause in a moment.";
/** The server calls it an incident when customers suffer this long in a row. */
const LASTS_S = 5;
/** The server's headline when nothing else can have brought the shop back. Else the fix gets no credit. */
const FIX_WORKED = "The fix worked. The shop is selling again.";

/** Only the server knows the normal wait, so only it can say this. An older server says nothing. */
export const isServed = (state: ShopState) => state.served_normally === true;

const failingNow = (state: ShopState) => state.users.failed_rate >= 0.01;

/** Not the opposite of `isServed`: both are false when the server does not say and few orders fail. */
export const inTrouble = (state: ShopState) => !(state.served_normally ?? !failingNow(state));

/** Whether customers suffer now, and have for long enough to look for a cause. */
export function isSuffering(state: ShopState): boolean {
  if (!inTrouble(state)) return false;
  const since = state.t_s - LASTS_S;
  // How long it has been slow is not recorded, so there the time since the shop was broken counts.
  if (!failingNow(state)) return brokenAgainAt(state, since) === null;
  const { t_s, ok_rps, failed_rps } = state.history;
  return t_s.every((t, i) => {
    const failed = failed_rps[i] ?? 0;
    return t <= since || (failed > 0 && failed / (failed + (ok_rps[i] ?? 0)) >= 0.01);
  });
}

/** What customers go through while they suffer, as a title. */
export function trouble(state: ShopState): string {
  if (!failingNow(state)) return "Customers wait too long";
  return state.users.failed_rate >= 0.95 ? "Customers cannot order" : "Some customers cannot order";
}

/** When the person last broke the shop after `since`, or null. */
export function brokenAgainAt(state: ShopState, since: number, until = Infinity): number | null {
  const starts = state.events.filter(({ kind, t_s }) => kind === "fault" && t_s >= since && t_s <= until);
  return starts.at(-1)?.t_s ?? null;
}

/** So long after the problems end, a shop that is not back is stuck. Before, it may only need to clear. */
export const PATIENCE_S = 12;

/** The problems have just ended, and the last orders of that time still fail or wait. */
export function isClearing(state: ShopState): boolean {
  if (!inTrouble(state) || state.active_faults.length > 0) return false;
  const last = state.events.findLast(({ kind }) => kind === "fault" || kind === "fault_end");
  // The server takes the problems off its list up to a second before it writes that they ended.
  return last !== undefined && (last.kind === "fault" || state.t_s - last.t_s < PATIENCE_S);
}

/** Until all problems end. Shop time runs faster than real time, and people wait in real time. */
export const secondsLeft = ({ active_faults, speed }: ShopState) =>
  Math.max(0, ...active_faults.map(({ ends_in_s }) => ends_in_s)) / speed;

const lastOf = ({ events }: ShopState, ...kinds: string[]) => events.findLastIndex(({ kind }) => kinds.includes(kind));

/**
 * What to tell somebody who asked for the cause while the problems were about to end. The server waits
 * for that, and if customers still suffer then, it starts by itself. `asked` means that another press
 * would change nothing. Null when nothing is waited for, or nothing started in time.
 */
export function waiting(state: ShopState): { text: string; asked: boolean } | null {
  const at = lastOf(state, "wait", "case", "fix");
  const answer = state.events[at];
  if (answer?.kind !== "wait" || !inTrouble(state) || state.case?.status === "investigating") return null;
  const brokenSince = lastOf(state, "fault") > at;
  // With a fix in place the server promises no test: the shop may well come back by itself.
  const fixed = state.case?.status === "recovered";
  if (state.active_faults.length > 0 && !brokenSince) {
    // The words of the server, but its seconds are from the moment of the answer.
    const left = secondsLeft(state);
    const when = left < 2.5 ? "in a moment" : `in about ${seconds(Math.ceil(left))}`;
    const then = fixed ? "Ask me then: is it fixed?" : "If the shop is still in trouble then, I look for the cause.";
    return { text: `The problems end ${when}. ${then}`, asked: true };
  }
  if (fixed) return null;
  if (state.active_faults.length > 0) {
    // The seconds in the answer are about the problems before. New ones may last long enough to test now.
    return { text: "If the shop is still in trouble when the new problems end, BLACKBOX looks for the cause.", asked: false };
  }
  return isClearing(state) ? { text: LOOKS_SOON, asked: true } : null;
}

/** Cases in which the next event is about their tests or their offer. */
const UNDECIDED = ["investigating", "awaiting_approval", "no_fix", "recovering", "watching"];

/** How the wait ended if no test was needed, in the words of the server, until something else happens. */
export function waitedFor(state: ShopState): string | null {
  const { events, case: found } = state;
  const last = lastOf(state, "wait", "case", "fix", "fault", "discover");
  if (events[last]?.kind !== "case" || !isServed(state) || UNDECIDED.includes(found?.status ?? "")) return null;
  const { text } = events[last];
  // What came of the last fix is told by its verdict.
  if (text === found?.recovery?.text) return null;
  const before = events.slice(0, last).findLast(({ kind }) => ["wait", "case", "fix"].includes(kind));
  return before?.kind === "wait" ? text : null;
}

export interface Verdict {
  /**
   * `late` and `broken_again` are not_recovered, seen together with the live shop.
   * `clearing` and `new_trouble` are a recovery after which customers have trouble again: right after
   * the next problems, or for longer.
   */
  tone: "watching" | "recovered" | "clearing" | "new_trouble" | "late" | "broken_again" | "not_recovered" | "unknown";
  title: string;
  text: string;
}

/**
 * What came of the change, never in contradiction to what the live shop does now. The server's texts
 * are from the moment of the verdict, so one that speaks of "now" is not shown.
 */
export function verdict(state: ShopState): Verdict | null {
  const recovery = state.case?.recovery;
  if (!recovery) return null;
  const { applied_at_s, deadline_s, text } = recovery;
  const status: string = recovery.status;
  const troubleAgain = (came: string): Verdict =>
    isClearing(state)
      ? { tone: "clearing", title: "The problems are over. Is the shop coming back?", text: "Clearing the last orders." }
      : {
          tone: "new_trouble",
          title: "It had recovered. This is new trouble.",
          text: `After your fix the shop came back${came}. Now customers have trouble again.`,
        };
  if (status === "recovered") {
    if (inTrouble(state)) return troubleAgain("");
    return {
      tone: "recovered",
      title: isServed(state) && state.headline === FIX_WORKED ? "Your fix worked. The shop is selling again." : "It recovered after your fix.",
      text: "Customers were served normally for the whole check.",
    };
  }
  const now = isServed(state)
    ? "Customers are served normally again."
    : inTrouble(state)
      ? "Customers have trouble now."
      : "The picture shows how it goes now.";
  if (status === "watching" || status === "not_recovered") {
    if (brokenAgainAt(state, applied_at_s, applied_at_s + deadline_s) !== null) {
      return {
        tone: "broken_again",
        title: "You broke it again.",
        text: `That was during the check, so this says nothing about your fix. The check is not repeated. ${now}`,
      };
    }
  }
  if (status === "watching") {
    return { tone: "watching", title: "Is the shop back?", text: "Orders must keep getting through until every mark is lit." };
  }
  if (status === "not_recovered") {
    // The server gives the time of a late recovery once it has lasted.
    if (recovery.actual_s !== null && inTrouble(state)) return troubleAgain(", but late");
    if (recovery.actual_s !== null || isServed(state)) {
      return { tone: "late", title: "It recovered late.", text: `That took longer than the check allows. ${now}` };
    }
    const missed = `Customers were not served normally in the time allowed. ${now}`;
    return { tone: "not_recovered", title: "It did not recover in time.", text: missed };
  }
  return { tone: "unknown", title: "This is what came of the change.", text: text || now };
}

/** One time that the person broke the shop. */
export interface Storm {
  at: number;
  /** The problems of the "Break it" button, not some that the person chose. */
  preset: boolean;
  /** The hidden weakness that a search had found, if it was that: its sentences and its problems. */
  weakness?: { parts: string; faults: FaultRequest[] };
  /** The largest share of orders that failed at once. Null when its start was not seen. */
  worst: number | null;
}

/**
 * Every storm of this run. The server forgets old events and measurements, so what was seen before
 * is kept and passed in as `known`.
 */
export function stormsOf(known: readonly Storm[], { events, history, discovery }: ShopState): Storm[] {
  const problems = events.filter(({ kind }) => kind === "fault");
  const starts = problems.map(({ t_s }) => t_s);
  // Another search replaces the result, but not what was already run.
  const weaknesses = known.flatMap(({ weakness }) => weakness ?? []);
  if (discovery?.result) weaknesses.push({ parts: discovery.result.parts.join(), faults: discovery.result.faults });
  /** The server writes the same sentences for what it found and for what happens to the shop. */
  const weaknessAt = (at: number) => {
    const parts = problems.filter(({ t_s }) => t_s === at).map(({ text }) => text).join();
    return weaknesses.find((weakness) => weakness.parts === parts);
  };
  const all = [...new Set([...known.map(({ at }) => at), ...starts])].sort((a, b) => a - b);
  return all.map((at, i) => {
    const old = known.find((storm) => storm.at === at);
    const until = all[i + 1] ?? Infinity;
    const shares = history.t_s.flatMap((t, j) => {
      const failed = history.failed_rps[j] ?? 0;
      const sum = failed + (history.ok_rps[j] ?? 0);
      return t >= at && t < until && sum > 0 ? [failed / sum] : [];
    });
    const seen = old ? old.worst !== null : (history.t_s[0] ?? Infinity) <= at;
    return {
      at,
      // Only the "Break it" button also plants a false warning.
      preset: old?.preset ?? events.some(({ kind, t_s }) => kind === "planted" && t_s === at),
      weakness: old?.weakness ?? weaknessAt(at),
      worst: seen ? Math.max(old?.worst ?? 0, ...shares) : null,
    };
  });
}

/** What was measured since the shop was last broken. */
export function lastStorm(storms: readonly Storm[]): string {
  const worst = storms.at(-1)?.worst ?? null;
  if (worst === null) return "Nothing was changed this time.";
  if (worst < 0.01) return "Orders kept getting through while it was broken.";
  const tenths = Math.round(worst * 10);
  const failed = tenths === 0 ? "A few" : tenths === 10 ? "Almost all" : `Up to ${tenths} in 10`;
  return `${failed} orders failed while it was broken.`;
}

/** The storm that the fix was made for, and the last one if that came later. */
function beforeAndAfter(storms: readonly Storm[], fixedAt: number) {
  const last = storms.at(-1);
  const first = storms.findLast(({ at }) => at <= fixedAt);
  return first && last && last !== first ? { first, last } : null;
}

/**
 * Whether the shop was last broken by the same problems that the fix was made for: those of the
 * "Break it" button, or the same hidden weakness. Only then the fix gets the credit.
 */
export function isSameAgain(storms: readonly Storm[], fixedAt: number): boolean {
  const both = beforeAndAfter(storms, fixedAt);
  if (!both) return false;
  const { first, last } = both;
  return (first.preset && last.preset) || (last.weakness !== undefined && last.weakness.parts === first.weakness?.parts);
}

export interface Comparison {
  /** The largest shares of orders that failed, from 0 to 1. */
  first: number;
  now: number;
  /** The problems are over and the shop came back. */
  over: boolean;
}

/**
 * The first storm against this one, when that is fair and shows something: the same problems, the same
 * fix still in place, and fewer orders failed. Else null.
 */
export function comparison(state: ShopState, storms: readonly Storm[]): Comparison | null {
  const found = state.case;
  if (found?.status !== "recovered" || !found.recovery || !isSameAgain(storms, found.recovery.applied_at_s)) return null;
  const going = state.active_faults.length > 0 || isClearing(state);
  if (!going && !isServed(state)) return null;
  const fixedAt = found.recovery.applied_at_s;
  const now = storms.at(-1)?.worst ?? null;
  // The untouched copy shows that the shop stayed down, and how many orders failed if nobody saw it live.
  const idle = found.experiments.find(({ purpose, basis }) => purpose === "baseline" && basis === "live_copy");
  if (now === null || !idle || idle.holds) return null;
  const first = storms.findLast(({ at }) => at <= fixedAt)?.worst ?? idle.outcome.final_failed_pct / 100;
  return now < first - 0.05 ? { first, now, over: !going } : null;
}
