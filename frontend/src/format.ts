import type { ActiveFault, FaultInfo, ServiceInfo, ServiceState, ShopState, SystemInfo } from "./contract";

export const count = (value: number) => Math.round(value).toLocaleString("en-US");

/** 83 seconds becomes "1:23". */
export function clock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

export function duration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s`;
}

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];
/** 3 becomes "Three". */
export const numberWord = (value: number) => WORDS[value] ?? String(value);

/** 1.1 becomes "1.1 seconds". */
export function seconds(value: number): string {
  const shown = value < 10 ? Number(value.toFixed(1)) : Math.round(value);
  return `${shown} ${shown === 1 ? "second" : "seconds"}`;
}

/**
 * A percentage as people read it. A little is never written as nothing, or almost all as all.
 * From half a percent on it rounds, as the server's texts do, so that both name the same number.
 */
export function percent(value: number): string {
  if (value > 0 && value < 0.5) return "under 1%";
  if (value >= 99.5 && value < 100) return "over 99%";
  return `${Math.round(value)}%`;
}

/** How bad a status is. It decides the shape and the colour, and each also has a word. */
export type Tone = "fine" | "strained" | "overloaded" | "failing" | "unknown";

const STATUSES: Record<string, { word: string; tone: Tone }> = {
  healthy: { word: "Working", tone: "fine" },
  degraded: { word: "Struggling", tone: "strained" },
  saturated: { word: "Overloaded", tone: "overloaded" },
  critical: { word: "Failing", tone: "failing" },
  down: { word: "Down", tone: "failing" },
};

export const statusOf = (status: string) => STATUSES[status] ?? { word: status || "Unknown", tone: "unknown" as const };

export interface OrdersOfTen {
  through: number;
  /** "9 of 10". */
  share: string;
}

/**
 * Ten orders stand for all of them. The words say so when rounding would hide some.
 * It rounds the failures, as the headline does, so that both always add up to ten.
 */
export function ordersOfTen({ ok_rps, failed_rps }: Pick<ShopState["users"], "ok_rps" | "failed_rps">): OrdersOfTen | null {
  const all = ok_rps + failed_rps;
  return all < 0.5 ? null : shareOfTen(failed_rps / all);
}

/** The same for a share of orders that failed, from 0 to 1. */
export function shareOfTen(failed: number): OrdersOfTen {
  const through = 10 - Math.round(failed * 10);
  if (through === 10 && failed > 0.005) return { through, share: "Almost all" };
  if (through === 0 && failed < 0.995) return { through, share: "Almost no" };
  return { through, share: `${through} of 10` };
}

/**
 * New orders a second, without repeats. Not the sum of those that got through and failed: while a
 * line fills up or clears, fewer or more orders end than arrive.
 */
export function arrivingOf({ edges }: ShopState): number | null {
  const entries = edges.filter(({ source }) => source === "users");
  return entries.length === 0 ? null : entries.reduce((sum, edge) => sum + edge.attempts_rps - edge.retry_rps, 0);
}

export const CUSTOMERS = "Customers";

export const labelOf = (system: SystemInfo, name: string) =>
  name === "users" ? CUSTOMERS : (system.services.find((service) => service.name === name)?.label ?? name);

/** A place in the shop, inside a sentence. Two of them are things and not the name of a team. */
function placeName(system: SystemInfo, target: string, article = "the "): string {
  const name = target.split("->").at(-1)!;
  const kind = system.services.find((service) => service.name === name)?.kind;
  return kind === "cache" || kind === "database" ? `${article}${kind}` : labelOf(system, name);
}

/** Not everybody knows what a cache is. */
const explained = (name: string) => name.replace(/ cache$/, " cache (quick memory)");

/** What goes wrong, in two or three words. The kinds are those of a problem and of a proved cause. */
export function problemName(system: SystemInfo, { kind, target }: { kind: string; target: string }): string | null {
  switch (kind) {
    case "traffic":
    case "traffic_surge":
      return "Rush of customers";
    case "latency":
    case "slow_component":
      return explained(`Slow ${placeName(system, target, "")}`);
    case "packet_loss":
    case "lost_calls":
      return `Lost messages to ${placeName(system, target)}`;
    case "crash":
      return `${labelOf(system, target)} crashed`;
    case "capacity":
      return `Fewer workers at ${labelOf(system, target)}`;
    case "pool":
      return `Fewer connections to ${placeName(system, target)}`;
    case "error_rate":
      return `Errors at ${labelOf(system, target)}`;
    case "cache_failure":
      return explained("Forgetful cache");
    default:
      return null;
  }
}

/** What a service does. The API writes "Login: checks who the customer is", and the name is already shown. */
export function plainOf({ label, plain }: ServiceInfo): string {
  const text = plain.startsWith(`${label}: `) ? plain.slice(label.length + 2) : plain;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** "orders->redis" becomes "Orders to Redis". */
export const targetLabel = (system: SystemInfo, target: string) =>
  target
    .split("->")
    .map((name) => labelOf(system, name))
    .join(" to ");

/** The strength of a fault with its unit. Shares arrive as 0 to 1 and are shown as percent. */
export function strength(magnitude: number, unit: string): string {
  if (!unit || unit === "none") return "";
  if (unit === "share") return `${Math.round(magnitude * 100)}%`;
  return `${magnitude} ${unit}`;
}

export const faultLabel = (faults: FaultInfo[], fault: ActiveFault) =>
  faults.find((info) => info.kind === fault.kind)?.label ?? fault.kind;

/** One service in plain sentences, for the line under the map. */
export function describeService(service: ServiceInfo, state: ServiceState | undefined): string {
  const what = `${service.label}: ${plainOf(service)}.`;
  if (!state) return what;
  const line = state.queue < 1 ? "Nobody is waiting." : `${count(state.queue)} of ${count(state.queue_limit)} places in the waiting line are taken.`;
  const failing = Math.round(state.error_rate * 100);
  return [
    what,
    `Working on ${count(state.in_flight)} requests, with room for ${count(state.capacity)}.`,
    line,
    `One answer takes ${duration(state.latency_ms)}.`,
    failing > 0 ? `${failing} of 100 requests fail here.` : "",
  ]
    .filter(Boolean)
    .join(" ");
}
