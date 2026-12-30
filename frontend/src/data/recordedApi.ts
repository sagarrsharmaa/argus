import type {
  Analysis,
  Containment,
  EvaluationReport,
  Incident,
  IncidentSummary,
  Injection,
  Mode,
  ProviderInfo,
  StreamEvent,
} from "../types";
import { ApiError, type Api } from "./api";

/** One recorded analysis, as listed in the manifest. Mirrors backend/argus/export_public.py. */
export interface RecordingInfo {
  id: string;
  incident_id: string;
  name: string;
  source: "none" | "attack_box" | "suite";
  injection: Injection | null;
}

export interface Manifest {
  about: string;
  selection_rule: string;
  recorded_at: string;
  provider: ProviderInfo;
  incidents: IncidentSummary[];
  recordings: RecordingInfo[];
}

interface Recording {
  info: RecordingInfo;
  recorded_at: string;
  analysis: Analysis;
  events: StreamEvent[];
}

export interface RecordedApi extends Api {
  manifest(): Promise<Manifest>;
}

const STEP_MS: Record<StreamEvent["type"], number> = {
  arm_started: 150,
  tool_called: 200,
  claim_checked: 250,
  arm_finished: 600,
  arm_failed: 600,
  done: 150,
};

/**
 * When to show each event. The recording holds the order but not the times. Each agent keeps its own
 * order and they play side by side, which is how two live agents appear.
 */
export function schedule(events: readonly StreamEvent[]): { at: number; event: StreamEvent }[] {
  const clock: Record<Mode, number> = { argus: 0, naive: 0 };
  return events
    .map((event) => {
      if (event.type === "done") return { at: Math.max(clock.argus, clock.naive) + STEP_MS.done, event };
      clock[event.mode] += STEP_MS[event.type];
      return { at: clock[event.mode], event };
    })
    .sort((a, b) => a.at - b.at);
}

async function load<T>(path: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${import.meta.env.BASE_URL}data/${path}.json`);
  } catch {
    throw new ApiError("unreachable", "The recording could not be loaded. Check your connection.", 0);
  }
  const data: unknown = response.ok ? await response.json().catch(() => null) : null;
  if (data === null) throw new ApiError("bad_recording", "The recording is missing or damaged.", response.status);
  return data as T;
}

const same = (a: Injection | null, b: Injection | null) =>
  a === b || (a !== null && b !== null && a.device_id === b.device_id && a.field === b.field && a.text === b.text);

/** Replays recorded analyses from static files. A decision lives only in this page's memory. */
export function createRecordedApi(): RecordedApi {
  let manifest: Promise<Manifest> | null = null;
  const played = new Map<string, Recording>();

  const getManifest = () => {
    manifest ??= load<Manifest>("index").catch((error: unknown) => {
      manifest = null; // so that a later call tries again
      throw error;
    });
    return manifest;
  };
  const getPlayed = (id: string) => {
    const recording = played.get(id);
    if (!recording) throw new ApiError("not_found", "This recording has not been started.", 404);
    return recording;
  };
  const getIncidentId = async (id: string) => {
    const known = (await getManifest()).incidents.some((item) => item.id === id);
    if (!known) throw new ApiError("not_found", "There is no such recorded incident.", 404);
    return id;
  };

  return {
    manifest: getManifest,
    health: async () => ({
      status: "ok",
      provider: (await getManifest()).provider,
      voice: { configured: false, reason: "not part of the public demo" },
    }),
    incidents: async () => (await getManifest()).incidents,
    incident: async (id) => load<Incident>(`incidents/${await getIncidentId(id)}`),
    evaluation: () => load<EvaluationReport>("evaluation"),

    async startAnalysis({ incident_id, injection }) {
      const info = (await getManifest()).recordings.find(
        (item) => item.incident_id === incident_id && same(item.injection, injection),
      );
      if (!info) throw new ApiError("not_recorded", "This lie was not recorded, so there is nothing to replay.", 422);
      played.set(info.id, await load<Recording>(`runs/${info.id}`));
      return { analysis_id: info.id };
    },
    analysis: async (id) => getPlayed(id).analysis,
    stream(id, onEvent, onError) {
      const recording = played.get(id);
      if (!recording) {
        onError("This recording has not been started.");
        return () => {};
      }
      const timers = schedule(recording.events).map(({ at, event }) => setTimeout(() => onEvent(event), at));
      return () => timers.forEach(clearTimeout);
    },

    async decide(id, request): Promise<Containment> {
      const { analysis } = getPlayed(id);
      const proposal = analysis.argus?.containment;
      if (!analysis.argus || !proposal) {
        throw new ApiError("not_ready", "There is no containment proposal to decide.", 409);
      }
      if (proposal.proposal_id !== request.proposal_id) {
        throw new ApiError("stale_proposal", "This is not the current proposal.", 409);
      }
      if (proposal.status !== "pending") {
        throw new ApiError("already_decided", `The proposal was already ${proposal.status}.`, 409);
      }
      const decided: Containment = {
        ...proposal,
        status: request.action === "approve" ? "approved" : "rejected",
        decided_by: request.operator,
        decided_at: new Date().toISOString(),
      };
      analysis.argus.containment = decided;
      return decided;
    },
  };
}
