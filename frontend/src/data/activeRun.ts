import type { Injection } from "../types";
import type { Api } from "./api";

const KEY = "argus.run";

/** A run the server has not finished, with what the screen needs to show it again. */
export interface ActiveRun {
  id: string;
  incidentId: string;
  injection: Injection | null;
  compare: boolean;
}

/** Only what the server does not report back is kept. The rest is read from the server. */
export function rememberRun(id: string, compare: boolean): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ id, compare }));
  } catch {
    // Storage can be blocked. Then a run cannot be rejoined, and nothing else changes.
  }
}

/** The last run started from this browser, if the server is still working on it. Never throws. */
export async function findActiveRun(api: Api): Promise<ActiveRun | null> {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null") as { id?: unknown; compare?: unknown } | null;
    if (typeof saved?.id !== "string") return null;
    const { id, status, incident_id, injection } = await api.analysis(saved.id);
    if (status !== "running") return null;
    return { id, incidentId: incident_id, injection, compare: saved.compare !== false };
  } catch {
    return null;
  }
}
