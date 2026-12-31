import type { BreakRequest, ControlAction, Health, Proposal, ShopState, SystemInfo } from "../contract";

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
  system(): Promise<SystemInfo>;
  control(action: ControlAction): Promise<unknown>;
  break(request: BreakRequest): Promise<unknown>;
  investigate(): Promise<unknown>;
  /** Whether this shop can search for hidden weaknesses. Without it, the page does not offer that. */
  readonly canDiscover?: boolean;
  discover(action: "start" | "stop"): Promise<unknown>;
  /** The server refuses when the run or the revision is not the one the person was looking at. */
  decide(decision: "approve" | "decline", proposal: Proposal): Promise<unknown>;
  /** Calls onState for each message and onLost once, after which it is closed. Returns a function that stops it. */
  stream(onState: (state: ShopState) => void, onLost: () => void): () => void;
}

interface ErrorBody {
  error: { code: string; message: string };
}

function isErrorBody(body: unknown): body is ErrorBody {
  const error = (body as Partial<ErrorBody> | null)?.error;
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
    throw new ApiError("unreachable", "The simulator did not answer.", 0);
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (isErrorBody(data)) throw new ApiError(data.error.code, data.error.message, response.status);
    throw new ApiError("http_error", `The simulator answered with an error (status ${response.status}).`, response.status);
  }
  if (data === null) throw new ApiError("bad_reply", "The simulator sent a reply this page cannot read.", response.status);
  return data as T;
}

export const httpApi: Api = {
  health: () => request("/api/health"),
  system: () => request("/api/system"),
  control: (action) => request("/api/control", { action }),
  break: (body) => request("/api/break", body),
  investigate: () => request("/api/investigate", {}),
  canDiscover: true,
  discover: (action) => request("/api/discover", { action }),
  decide: (decision, { id, run_id, revision }) =>
    request(`/api/proposals/${encodeURIComponent(id)}/${decision}`, { run_id, revision }),
  stream(onState, onLost) {
    const source = new EventSource("/api/stream");
    source.onmessage = (message: MessageEvent<string>) => onState(JSON.parse(message.data) as ShopState);
    // The browser gives up on an error status, for example from a proxy, so the caller does all the reconnecting.
    source.onerror = () => {
      source.close();
      onLost();
    };
    return () => source.close();
  },
};
