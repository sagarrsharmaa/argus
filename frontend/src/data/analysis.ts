import type {
  ArmResult,
  CheckedClaim,
  Containment,
  Injection,
  Mode,
  ProviderInfo,
  StreamEvent,
  ToolCalled,
} from "../types";

export interface ArmState {
  status: "idle" | "running" | "done" | "failed";
  provider: ProviderInfo | null;
  tools: ToolCalled[];
  /** Checked claims so far. Always empty for the naive arm, which has no checker. */
  claims: CheckedClaim[];
  result: ArmResult | null;
  error: string | null;
}

export interface AnalysisState {
  id: string | null;
  status: "idle" | "running" | "done" | "failed";
  injection: Injection | null;
  compare: boolean;
  argus: ArmState;
  naive: ArmState;
  containment: Containment | null;
  error: string | null;
}

export type AnalysisAction =
  | { type: "reset" }
  | { type: "requested"; injection: Injection | null; compare: boolean }
  | { type: "created"; id: string }
  | { type: "stream"; event: StreamEvent }
  | { type: "error"; message: string }
  | { type: "decided"; containment: Containment };

const idleArm: ArmState = {
  status: "idle",
  provider: null,
  tools: [],
  claims: [],
  result: null,
  error: null,
};

export const idleAnalysis: AnalysisState = {
  id: null,
  status: "idle",
  injection: null,
  compare: true,
  argus: idleArm,
  naive: idleArm,
  containment: null,
  error: null,
};

function withArm(state: AnalysisState, mode: Mode, change: Partial<ArmState>): AnalysisState {
  return { ...state, [mode]: { ...state[mode], ...change } };
}

function onStream(state: AnalysisState, event: StreamEvent): AnalysisState {
  switch (event.type) {
    // Resets the arm, so a full replay after a reconnect does not duplicate entries.
    case "arm_started":
      return withArm(state, event.mode, { ...idleArm, status: "running", provider: event.provider });
    case "tool_called":
      return withArm(state, event.mode, { tools: [...state[event.mode].tools, event] });
    case "claim_checked":
      return withArm(state, "argus", { claims: [...state.argus.claims, event.checked] });
    case "arm_finished": {
      const { result } = event;
      const next = withArm(state, event.mode, {
        status: "done",
        provider: result.provider,
        result,
        claims: event.mode === "argus" ? result.claims : [],
      });
      return event.mode === "argus" ? { ...next, containment: result.containment } : next;
    }
    case "arm_failed":
      return withArm(state, event.mode, { status: "failed", error: event.message });
    case "done":
      return { ...state, status: event.status };
  }
}

export function analysisReducer(state: AnalysisState, action: AnalysisAction): AnalysisState {
  switch (action.type) {
    case "reset":
      return idleAnalysis;
    case "requested":
      return { ...idleAnalysis, status: "running", injection: action.injection, compare: action.compare };
    case "created":
      return { ...state, id: action.id };
    case "stream":
      return onStream(state, action.event);
    case "error":
      return { ...state, status: "failed", error: action.message };
    case "decided":
      return { ...state, containment: action.containment };
  }
}
