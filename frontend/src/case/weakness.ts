import type { Discovery, ShopState, Weakness } from "../contract";
import { count } from "../format";
import { isServed } from "./live";

/** While one of these goes on, a search would only be in the way. */
const BUSY = ["investigating", "awaiting_approval", "recovering", "watching"];

export const isSearching = (discovery: Discovery | null | undefined) =>
  discovery?.status === "searching" || discovery?.status === "checking";

/** Whether a search can begin: customers are served, and nothing else is going on. */
export const isCalm = (state: ShopState) =>
  isServed(state) && state.active_faults.length === 0 && !BUSY.includes(state.case?.status ?? "");

/**
 * The last search, if what it found still counts. A fix changes the shop, so an older search says
 * nothing about it any more.
 */
export function lastSearch({ discovery, events }: ShopState): Discovery | null {
  if (!discovery) return null;
  const last = (wanted: string) => events.findLastIndex(({ kind }) => kind === wanted);
  return isSearching(discovery) || last("discover") > last("fix") ? discovery : null;
}

/** A weakness that waits to be tried on the shop. */
export function weaknessToTry(state: ShopState): Weakness | null {
  const search = isCalm(state) ? lastSearch(state) : null;
  return search?.status === "found" && search.result && !search.result.ran ? search.result : null;
}

/** Whether the shop was broken after the last search. Then that search is not what the page is about. */
function isBrokenSince({ events }: ShopState): boolean {
  const last = (wanted: string) => events.findLastIndex(({ kind }) => kind === wanted);
  return last("fault") > last("discover");
}

/** What the page says while it searches, and when the search ended without something to try. */
export function searchMessage(state: ShopState): { title: string; text: string } | null {
  const search = isCalm(state) ? lastSearch(state) : null;
  if (!search) return null;
  if (isSearching(search)) {
    return { title: "Looking for a hidden weakness.", text: `${search.text} All on copies of the shop.` };
  }
  if (search.status !== "none" || isBrokenSince(state)) return null;
  return nothingFound(search) ?? { title: "The search is over.", text: search.text };
}

/** The good news that nothing kept the shop down, or null if the server says something else. */
function nothingFound({ text, tested, total }: Discovery): { title: string; text: string } | null {
  if (!/\bNone of them kept the shop down\b/.test(text)) return null;
  const cut = total !== null && tested < total;
  const [, hurt, forAWhile] = /([\d,]+) still hurt customers( for a while)?/.exec(text) ?? [];
  const worst = /In the worst one, (\d+%) of orders failed/.exec(text)?.[1];
  const came = !hurt || forAWhile ? "the shop came back every time" : "none of them kept the shop down";
  const how = worst ? `; in the worst, ${worst} of orders failed` : "";
  return {
    title: `No hidden weakness found${cut ? " so far" : ""}.`,
    text: [
      `BLACKBOX tried ${count(tested)} combinations and ${came}.`,
      hurt && `${hurt} still hurt customers${forAWhile ?? ""}${how}.`,
      cut && `It stopped before trying all ${count(total)}.`,
    ]
      .filter(Boolean)
      .join(" "),
  };
}

/** Why a search ended early, in the words of the server. */
export function searchNote(state: ShopState): string {
  const search = lastSearch(state);
  if (search?.status !== "stopped" && search?.status !== "failed") return "";
  // Whoever broke the shop knows why the search stopped, and the shop has had its say since then.
  return search.status === "stopped" && isBrokenSince(state) ? "" : search.text;
}
