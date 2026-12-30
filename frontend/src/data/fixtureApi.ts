import type { Analysis, Containment, EvaluationReport, Health, Incident, StreamEvent } from "../types";
import raw from "../fixtures/incident.json";
import { ApiError, type Api } from "./api";

interface Fixture {
  health: Health;
  incident: Incident;
  analysis: Analysis;
  stream: StreamEvent[];
  evaluation: EvaluationReport;
}

const fixture = raw as unknown as Fixture;
const STEP_MS = 350;

/** Used only with ?fixture=1. The dashboard shows a fixed FIXTURE DATA banner with it. */
export const fixtureApi: Api = {
  health: async () => fixture.health,
  incidents: async () => {
    const { id, title, source, group } = fixture.incident;
    return [{ id, title, source, fixture: true, device_count: group.device_ids.length, risk: group.risk }];
  },
  incident: async () => fixture.incident,
  startAnalysis: async () => ({ analysis_id: fixture.analysis.id }),
  analysis: async () => fixture.analysis,
  evaluation: async () => fixture.evaluation,
  stream(_id, onEvent) {
    const timers = fixture.stream.map((event, i) => setTimeout(() => onEvent(event), STEP_MS * (i + 1)));
    return () => timers.forEach(clearTimeout);
  },
  async decide(_id, request): Promise<Containment> {
    const proposal = fixture.analysis.argus?.containment;
    if (!proposal) throw new ApiError("not_ready", "The fixture has no containment proposal.", 409);
    return {
      ...proposal,
      status: request.action === "approve" ? "approved" : "rejected",
      decided_by: request.operator,
      decided_at: new Date().toISOString(),
    };
  },
};
