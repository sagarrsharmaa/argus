/** What the BLACKBOX API sends and takes. `backend/blackbox/api.py` is the other side of this. */

export interface Health {
  status: string;
  ai: { ai: boolean; model: string | null; label: string };
  voice: { configured: boolean; reason: string };
}

export interface ServiceInfo {
  name: string;
  label: string;
  kind: string;
  /** What the service does, in words a shopper understands. */
  plain: string;
}

export interface EdgeInfo {
  source: string;
  target: string;
  critical: boolean;
}

export interface FaultInfo {
  kind: string;
  label: string;
  plain: string;
  /** "users", a service or "caller->callee". */
  targets: string[];
  default_magnitude: number;
  unit: string;
}

export interface ScenarioInfo {
  id: string;
  label: string;
  plain: string;
}

export interface SystemInfo {
  services: ServiceInfo[];
  edges: EdgeInfo[];
  faults: FaultInfo[];
  scenarios: ScenarioInfo[];
}

export interface ServiceState {
  name: string;
  status: string;
  latency_ms: number;
  error_rate: number;
  in_flight: number;
  capacity: number;
  queue: number;
  queue_limit: number;
}

export interface EdgeState {
  source: string;
  target: string;
  attempts_rps: number;
  retry_rps: number;
  timeout_rate: number;
  pool_in_use: number | null;
  pool_size: number | null;
  breaker: string | null;
}

export interface ActiveFault {
  kind: string;
  target: string;
  magnitude: number;
  ends_in_s: number;
}

export interface ShopEvent {
  id: string | number;
  t_s: number;
  kind: string;
  text: string;
}

export interface History {
  t_s: number[];
  ok_rps: number[];
  failed_rps: number[];
  latency_ms: number[];
}

export interface ShopState {
  version: number;
  run_id: string;
  phase: "healthy" | "faults_active" | "faults_cleared";
  running: boolean;
  speed: number;
  t_s: number;
  users: { ok_rps: number; failed_rps: number; failed_rate: number; latency_ms: number };
  /** Few failures and a normal wait right now. An older server does not send it. */
  served_normally?: boolean;
  services: ServiceState[];
  edges: EdgeState[];
  active_faults: ActiveFault[];
  events: ShopEvent[];
  history: History;
  headline: string;
  /** Null before the first search. An older server does not send it. */
  discovery?: Discovery | null;
  case: Case | null;
}

/* The search for hidden weaknesses. `backend/blackbox/schemas.py` is the other side. */

/** Small problems that are harmless alone and keep the shop down together. */
export interface Weakness {
  /** Exactly as the shop is broken with them. */
  faults: FaultRequest[];
  /** One plain sentence for each of them. */
  parts: string[];
  /** What happened in the longest test. */
  text: string;
  failed_pct: number;
  /** 1, 0.9 or 0.8: the weakest tried share of the strength that is enough. */
  still_down_at: number;
  variations_down: number;
  variations: number;
  checked: "confirmed" | "not_covered";
  /** Other combinations that kept the shop down. */
  others: number;
  /** It was put into the live shop. */
  ran: boolean;
}

export interface Discovery {
  id: number;
  status: "searching" | "checking" | "found" | "none" | "stopped" | "failed";
  tested: number;
  total: number | null;
  /** On the list, and how many of them were not combined, as they are not harmless enough. */
  problems?: number | null;
  left_out?: number | null;
  text: string;
  also_known: boolean;
  /** Only with "found". */
  result: Weakness | null;
}

/* The investigation. `backend/blackbox/case.py` is the other side, and says who writes what. */

export interface Evidence {
  id: string;
  source: "metric" | "trace" | "config" | "log";
  /** False for a log line: it is quoted, never believed. */
  trusted: boolean;
  target: string;
  text: string;
  detail: string;
  from_s: number;
  to_s: number | null;
  value: number | null;
  normal: number | null;
  unit: string;
}

export interface Hypothesis {
  id: string;
  kind: string;
  target: string;
  role: "trigger" | "sustaining";
  evidence_ids: string[];
  why: string;
  proposed_by: "ai" | "rules" | "log";
  text: string;
}

export interface Check {
  id: string;
  hypothesis_id: string;
  status: "verified" | "rejected" | "unverified";
  reason: string;
  method: string;
  statement: string;
  control: string;
  result: string;
  detail: string;
  experiment_ids: string[];
}

export interface CausalNode {
  id: string;
  kind: "trigger" | "service" | "loop" | "users";
  target: string;
  label: string;
  onset_s: number | null;
}

export interface CausalEdge {
  source: string;
  target: string;
  dependency: boolean;
  onset_order: boolean;
  intervention: boolean;
  loop: boolean;
  /** False: only the order in time is known. */
  proven: boolean;
  text: string;
}

export interface SettingChange {
  kind: string;
  target: string;
  changes: Record<string, unknown>;
  text: string;
}

export interface Experiment {
  id: string;
  basis: "replay" | "live_copy";
  purpose: "baseline" | "remove_cause" | "only_cause" | "diagnostic" | "fix";
  name: string;
  changes: SettingChange[];
  window_s: number;
  outcome: {
    failed_pct: number;
    final_failed_pct: number;
    recovery_s: number | null;
    slowdown: number;
    bad_s: number;
    onset_s: number | null;
    sick: Record<string, number>;
  };
  prevented_pct: number | null;
  cost: number | null;
  /** Customers were served again, and it stayed so to the end. */
  holds: boolean;
  suggested_by: "ai" | "rules";
}

export interface Proposal {
  id: string;
  run_id: string;
  revision: number;
  experiment_id: string;
  changes: SettingChange[];
  text: string;
  why: string;
  risk: string;
  predicted_recovery_s: number;
  /** In shop time. */
  expires_at_s: number;
  status: "pending" | "applied" | "declined" | "stale" | "expired";
}

export interface Recovery {
  status: "watching" | "recovered" | "not_recovered";
  applied_at_s: number;
  max_failed_pct: number;
  max_slowdown: number;
  needed_s: number;
  /** Seconds after the change. */
  deadline_s: number;
  healthy_for_s: number;
  predicted_s: number;
  actual_s: number | null;
  failed_pct: number;
  text: string;
}

export interface Case {
  id: string;
  run_id: string;
  revision: number;
  status:
    | "investigating"
    | "awaiting_approval"
    | "no_fix"
    | "recovering"
    | "watching"
    | "recovered"
    | "not_recovered"
    | "closed"
    | "failed";
  onset_s: number;
  measured_until_s: number;
  ai: { ai: boolean; model: string | null; label: string };
  strategy: string;
  summary: string;
  explanation: string;
  explanation_by: "ai" | "rules";
  steps: { id: number; text: string; detail: string }[];
  evidence: Evidence[];
  hypotheses: Hypothesis[];
  checks: Check[];
  replay: {
    fits: boolean;
    observed_failed_pct: number;
    replay_failed_pct: number;
    observed_onset_s: number;
    replay_onset_s: number | null;
    text: string;
  } | null;
  triggers: string[];
  sustaining: string[];
  nodes: CausalNode[];
  edges: CausalEdge[];
  experiments: Experiment[];
  tested: number;
  rejected: number;
  proposal: Proposal | null;
  recovery: Recovery | null;
  /** What the AI named in its second opinion, new or not. An older server does not send it. */
  ai_named?: string[];
  conditions: string[];
  limits: string[];
}

export type ControlAction = "pause" | "resume" | "reset";

export interface FaultRequest {
  kind: string;
  target: string;
  magnitude: number;
  duration_s: number;
}

export type BreakRequest = { scenario: string } | { faults: FaultRequest[] };
