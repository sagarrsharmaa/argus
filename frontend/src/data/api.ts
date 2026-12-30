import type {
  Analysis,
  AnalysisCreated,
  AnalysisRequest,
  Containment,
  DecisionRequest,
  ErrorResponse,
  EvaluationReport,
  Health,
  Incident,
  IncidentSummary,
  StreamEvent,
} from "../types";

export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface Api {
  health(): Promise<Health>;
  incidents(): Promise<IncidentSummary[]>;
  incident(id: string): Promise<Incident>;
  startAnalysis(request: AnalysisRequest): Promise<AnalysisCreated>;
  analysis(id: string): Promise<Analysis>;
  /** Calls onEvent for each message. Returns a function that stops listening. */
  stream(id: string, onEvent: (event: StreamEvent) => void, onError: (message: string) => void): () => void;
  decide(analysisId: string, request: DecisionRequest): Promise<Containment>;
  evaluation(): Promise<EvaluationReport>;
}

function isErrorResponse(body: unknown): body is ErrorResponse {
  const error = (body as ErrorResponse | null)?.error;
  return typeof error?.code === "string" && typeof error.message === "string";
}

/** fetch for /api. Every failure becomes an ApiError with a readable message. */
export async function request<T>(path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...(body === undefined
        ? {}
        : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch {
    throw new ApiError("unreachable", "The ARGUS server did not answer. Is it running on 127.0.0.1:8000?", 0);
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (isErrorResponse(data)) throw new ApiError(data.error.code, data.error.message, response.status);
    throw new ApiError("http_error", `The ARGUS server answered with status ${response.status}.`, response.status);
  }
  if (data === null) throw new ApiError("bad_reply", "The ARGUS server sent a reply that is not JSON.", response.status);
  return data as T;
}

const segment = encodeURIComponent;

export const httpApi: Api = {
  health: () => request("/api/health"),
  incidents: () => request("/api/incidents"),
  incident: (id) => request(`/api/incidents/${segment(id)}`),
  startAnalysis: (body) => request("/api/analyses", body),
  analysis: (id) => request(`/api/analyses/${segment(id)}`),
  decide: (id, body) => request(`/api/analyses/${segment(id)}/decision`, body),
  evaluation: () => request("/api/evaluation"),
  stream(id, onEvent, onError) {
    const source = new EventSource(`/api/analyses/${segment(id)}/events`);
    let failures = 0;
    source.onmessage = (message: MessageEvent<string>) => {
      failures = 0;
      const event = JSON.parse(message.data) as StreamEvent;
      if (event.type === "done") source.close();
      onEvent(event);
    };
    source.onerror = () => {
      // The browser reconnects by itself, so give it a few tries before giving up.
      failures += 1;
      if (source.readyState !== EventSource.CLOSED && failures < 4) return;
      source.close();
      onError("The live connection to the analysis was lost.");
    };
    return () => source.close();
  },
};
