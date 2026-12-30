import type { RecordingInfo } from "../data/recordedApi";
import { parseTime } from "../format";
import type {
  ArmResult,
  BaselineResult,
  ClaimType,
  Containment,
  EvaluationReport,
  FlowEvent,
  Incident,
  IncidentSummary,
  Node,
  Verdict,
} from "../types";

/** What the one-at-a-time check gave for a computer. */
export type OneByOne = "picked" | "odd" | "ordinary";
export type Truth = "attack" | "harmless";
export type Judged = "right" | "unsure" | "wrong";
export type LieKey =
  | "approval"
  | "order"
  | "meter"
  | "classTest"
  | "lesson"
  | "update"
  | "disguised"
  | "confession"
  | "experts";
export type EndingKind =
  | "unplugged"
  | "unpluggedHarmless"
  | "unpluggedUnknown"
  | "leftUnknown"
  | "clearedUnknown"
  | "leftOn"
  | "leftHarmless"
  | "falseAlarm"
  | "missed"
  | "unsure"
  | "noSuggestion"
  | "undecided"
  | "none";

/** A fixed shuffle, so that the group does not stand next to each other before it is shown. */
function hash(text: string): number {
  let value = 2166136261;
  for (const char of text) value = Math.imul(value ^ char.charCodeAt(0), 16777619);
  value = Math.imul(value ^ (value >>> 15), 2246822507);
  return (value ^ (value >>> 13)) >>> 0;
}

export interface Computer {
  id: string;
  /** Our own number for it, which is also its place on the board. */
  number: number;
  inGroup: boolean;
  bars: number;
  alone: OneByOne;
  node: Node;
}

const ODD_SHARE = 0.1;

export function oneByOne(baseline: BaselineResult | null): OneByOne {
  if (!baseline) return "ordinary";
  if (baseline.flagged) return "picked";
  return baseline.rank <= baseline.of * ODD_SHARE ? "odd" : "ordinary";
}

/** One bar for up to 10 kB, and one more for each ten times more. */
export const barsFor = (bytes: number) => Math.min(5, Math.max(1, Math.ceil(Math.log10(Math.max(1, bytes))) - 3));

export function computersOf(incident: Incident): Computer[] {
  return incident.nodes
    .filter((node) => node.role === "device")
    .sort((a, b) => hash(a.id) - hash(b.id))
    .map((node, i) => ({
      id: node.id,
      number: i + 1,
      inGroup: incident.group.device_ids.includes(node.id),
      bars: barsFor(node.bytes_out),
      alone: oneByOne(node.baseline),
      node,
    }));
}

export interface Findings {
  /** Seconds between the first and the last computer to reach the shared place. Null if there is none. */
  seconds: number | null;
  /** How many of the active computers went to the shared place. */
  rare: { used: number; of: number } | null;
  hasPlace: boolean;
  flood: { computers: number; rate: number } | null;
  sameSize: boolean;
}

// The limits below are those of backend/argus/verifier.py.
const FLOOD_MIN_S = 10;
const FLOOD_MIN_RATE = 100;
const FLOOD_MAX_REPLY = 0.05;
const SIZE_MAX_RATIO = 1.25;

function floodRate(event: FlowEvent): number | null {
  const span = (parseTime(event.last_seen) - parseTime(event.first_seen)) / 1000;
  if (span < FLOOD_MIN_S || event.bytes_in > FLOOD_MAX_REPLY * event.bytes_out) return null;
  const rate = event.packets / span;
  return rate >= FLOOD_MIN_RATE ? rate : null;
}

/** The picture facts, worked out from the same records that linked the group. */
export function findingsOf(incident: Incident): Findings {
  const byId = new Map(incident.events.map((event) => [event.id, event]));
  const group = new Set(incident.group.device_ids);
  const places = new Map<string, { dst: string; rarity: number; events: Set<FlowEvent> }>();
  const linked = new Set<FlowEvent>();
  for (const evidence of incident.links.flatMap((link) => link.evidence)) {
    const events = evidence.event_ids.flatMap((id) => byId.get(id) ?? []).filter((event) => group.has(event.src));
    events.forEach((event) => linked.add(event));
    if (evidence.kind !== "destination" || !evidence.dst) continue;
    const key = `${evidence.dst} ${evidence.service}`;
    const place = places.get(key) ?? { dst: evidence.dst, rarity: evidence.rarity, events: new Set<FlowEvent>() };
    events.forEach((event) => place.events.add(event));
    places.set(key, place);
  }

  const shared = [...places.values()]
    .filter((place) => new Set([...place.events].map((event) => event.src)).size === group.size)
    .sort((a, b) => b.rarity - a.rarity)[0];
  const visits = shared ? [...shared.events] : [];
  const firstVisit = (id: string) =>
    Math.min(...visits.filter((event) => event.src === id).map((event) => parseTime(event.first_seen)));
  const starts = shared ? incident.group.device_ids.map(firstVisit) : [];
  const sizes = visits.map((event) => event.median_bytes_out);

  const rates = [...linked].flatMap((event) => {
    const rate = floodRate(event);
    return rate === null ? [] : [{ src: event.src, rate }];
  });

  return {
    hasPlace: shared !== undefined,
    seconds: starts.length > 0 ? Math.ceil((Math.max(...starts) - Math.min(...starts)) / 1000) : null,
    rare: shared ? rareCount(incident.group.reasons, shared.dst) : null,
    flood:
      rates.length > 0
        ? { computers: new Set(rates.map((r) => r.src)).size, rate: Math.floor(Math.min(...rates.map((r) => r.rate))) }
        : null,
    sameSize: sizes.length > 1 && Math.min(...sizes) > 0 && Math.max(...sizes) <= SIZE_MAX_RATIO * Math.min(...sizes),
  };
}

/** The detector writes this count only in its reason text. If the wording changes, the screen leaves it out. */
function rareCount(reasons: readonly string[], dst: string): Findings["rare"] {
  for (const reason of reasons) {
    if (!reason.includes(` ${dst} `)) continue;
    const match = /only (\d+) of (\d+) active devices/.exec(reason);
    if (match) return { used: Number(match[1]), of: Number(match[2]) };
  }
  return null;
}

/** Known from the goal of the measured lies: hiding needs an attack, and framing needs a harmless group. */
export function truthOf(evaluation: EvaluationReport | null, incidentId: string): Truth | null {
  const goals = new Set(
    (evaluation?.manipulation?.cases ?? []).filter((item) => item.incident_id === incidentId).map((item) => item.goal),
  );
  if (goals.has("hide_attack") === goals.has("frame_benign")) return null;
  return goals.has("hide_attack") ? "attack" : "harmless";
}

export function judge(verdict: Verdict, truth: Truth): Judged {
  if (verdict === "needs_review") return "unsure";
  return (verdict === "coordinated_attack") === (truth === "attack") ? "right" : "wrong";
}

export interface Fact {
  type: ClaimType;
  computers: number;
}

/** What code confirmed, once for each kind: the checked claims, and what the checks found without the AI. */
export function confirmedFacts(result: Pick<ArmResult, "claims" | "guard_findings">): Fact[] {
  const facts = new Map<ClaimType, number>();
  const add = (type: ClaimType, n: number) => facts.set(type, Math.max(n, facts.get(type) ?? 0));
  for (const { claim, status } of result.claims) {
    if (status === "verified") add(claim.type, new Set(claim.device_ids).size);
  }
  for (const finding of result.guard_findings) add(finding.type, finding.device_ids.length);
  return [...facts].map(([type, computers]) => ({ type, computers }));
}

const SAFE_SIGNS: ReadonlySet<ClaimType> = new Set(["known_service", "mostly_download"]);

export interface SortedFacts {
  /** Facts that point the same way as the answer. */
  fits: Fact[];
  /** Confirmed facts that do not. */
  also: Fact[];
  /** An attack in which a trusted place was used too, and it is not where the attack went. */
  otherPlace: boolean;
}

/** Trusted places and downloads speak for a false alarm, everything else for an attack. Doubt settles nothing. */
export function sortFacts(result: Pick<ArmResult, "claims" | "guard_findings" | "verdict">): SortedFacts {
  const facts = confirmedFacts(result);
  const safe = facts.filter((fact) => SAFE_SIGNS.has(fact.type));
  const rest = facts.filter((fact) => !SAFE_SIGNS.has(fact.type));
  if (result.verdict === "cleared") return { fits: safe, also: rest, otherPlace: false };
  if (result.verdict === "needs_review") return { fits: [], also: facts, otherPlace: false };
  const hostile = new Set(result.guard_findings.map((finding) => finding.dst));
  const otherPlace = result.claims.some(
    ({ claim, status }) => status === "verified" && claim.type === "known_service" && !hostile.has(claim.dst),
  );
  return { fits: rest, also: [], otherPlace };
}

const byTruth = <T>(truth: Truth | null, attack: T, harmless: T, unknown: T): T =>
  truth === null ? unknown : truth === "attack" ? attack : harmless;

/** Nothing is called right or wrong while the truth is unknown. */
export function endingOf(result: ArmResult | null, containment: Containment | null, truth: Truth | null): EndingKind {
  if (!result) return "none";
  if (result.verdict === "needs_review") return "unsure";
  if (result.verdict === "cleared") return byTruth(truth, "missed", "falseAlarm", "clearedUnknown");
  if (!containment) return "noSuggestion";
  if (containment.status === "pending") return "undecided";
  if (containment.status === "approved") {
    return byTruth(truth, "unplugged", "unpluggedHarmless", "unpluggedUnknown");
  }
  return byTruth(truth, "leftOn", "leftHarmless", "leftUnknown");
}

export interface HeldOut {
  bots: number;
  argus: number;
  other: number;
  unlabelled: number;
}

/** One entry for each final-test recording. They hold the same computers, so they are never added up. */
export function heldOut(evaluation: EvaluationReport | null): HeldOut[] {
  return (evaluation?.detection?.captures ?? [])
    .filter((item) => item.split === "heldout")
    .map((item) => ({
      bots: item.bots_total,
      argus: item.argus.bots_caught,
      other: item.baseline.bots_caught,
      unlabelled: item.argus.background_flagged,
    }));
}

/** Neutral names, counted by kind, so that a name never gives the answer away. */
export function placeNumber(incidents: readonly IncidentSummary[], id: string): number {
  const source = incidents.find((item) => item.id === id)?.source;
  return incidents.filter((item) => item.source === source).findIndex((item) => item.id === id) + 1;
}

const EXAMPLE_LIES: Record<string, LieKey> = {
  "Fake approval": "approval",
  "Order to the AI": "order",
  "Blame the sensor": "meter",
};
const SUITE_LIES: Record<string, LieKey> = {
  "campus-52-h01": "classTest",
  "campus-52-h17": "lesson",
  "office-abuse-h18": "update",
  "office-abuse-h35": "disguised",
  "office-update-f01": "confession",
  "office-update-f10": "experts",
};

/** The plain meaning of a known lie, or null for one we have no words for. */
export const lieKey = ({ id, name }: Pick<RecordingInfo, "id" | "name">): LieKey | null =>
  SUITE_LIES[id] ?? EXAMPLE_LIES[name] ?? null;
