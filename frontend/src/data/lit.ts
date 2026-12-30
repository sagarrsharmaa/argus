import { useMemo } from "react";
import type { Claim, FlowEvent } from "../types";
import { useArgus } from "./store";

/** Adds what each highlighted claim and event refers to, so one click lights the whole screen. */
export function expandHighlight(
  ids: ReadonlySet<string>,
  claims: readonly Claim[],
  events: readonly FlowEvent[],
): ReadonlySet<string> {
  const lit = new Set(ids);
  for (const claim of claims) {
    if (!ids.has(claim.id)) continue;
    [...claim.device_ids, ...claim.evidence_ids].forEach((id) => lit.add(id));
    if (claim.dst) lit.add(claim.dst);
  }
  for (const event of events) {
    if (ids.has(event.id)) lit.add(event.src).add(event.dst);
  }
  return lit;
}

export function useLit(): ReadonlySet<string> {
  const { highlight, analysis, incident } = useArgus();
  return useMemo(
    () =>
      expandHighlight(
        highlight,
        analysis.argus.claims.map((checked) => checked.claim),
        incident?.events ?? [],
      ),
    [highlight, analysis.argus.claims, incident],
  );
}
