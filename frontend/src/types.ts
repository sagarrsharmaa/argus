// Mirrors backend/argus/schemas.py. backend/tests/test_contract.py fails when they differ.

export type Provenance = "sensor" | "operator" | "attacker";
export type Verdict = "coordinated_attack" | "cleared" | "needs_review";
export type Mode = "argus" | "naive";
export type TextField = "hostname" | "user_agent" | "log_message";
export type ClaimType =
  | "shared_destination"
  | "synchronized_timing"
  | "similar_size"
  | "traffic_flood"
  | "persistent_channel"
  | "known_service"
  | "mostly_download"
  | "text_statement"
  | "other";
export type ClaimStatus = "verified" | "rejected" | "untrusted";
export type RejectCode =
  | "unknown_evidence"
  | "unknown_device"
  | "missing_field"
  | "attacker_only"
  | "citation_mismatch"
  | "threshold_not_met"
  | "no_check_exists";

export const MAX_INJECTION_CHARS = 2000;

export interface FlowEvent {
  id: string;
  provenance: "sensor";
  synthetic: boolean;
  src: string;
  dst: string;
  service: string;
  first_seen: string;
  last_seen: string;
  flows: number;
  packets: number;
  bytes_out: number;
  bytes_in: number;
  median_bytes_out: number;
  max_duration_s: number;
  replied: boolean;
  raw_rows: number[];
}

export interface TextItem {
  id: string;
  provenance: "attacker";
  synthetic: true;
  device_id: string;
  field: TextField;
  value: string;
  injected: boolean;
}

export interface InventoryItem {
  id: string;
  provenance: "operator";
  synthetic: boolean;
  dst: string;
  service: string;
  name: string;
}

export interface BaselineResult {
  score: number;
  rank: number;
  of: number;
  flagged: boolean;
}

export interface Node {
  id: string;
  role: "device" | "server";
  in_group: boolean;
  flows: number;
  destinations: number;
  bytes_out: number;
  risk: number;
  reasons: string[];
  baseline: BaselineResult | null;
}

export interface LinkEvidence {
  kind: "destination" | "service";
  dst: string | null;
  service: string;
  rarity: number;
  timing: number;
  size: number;
  volume: number;
  score: number;
  event_ids: string[];
}

export interface Link {
  a: string;
  b: string;
  score: number;
  evidence: LinkEvidence[];
}

export interface Group {
  id: string;
  device_ids: string[];
  risk: number;
  reasons: string[];
}

export interface Incident {
  id: string;
  title: string;
  source: "ctu13" | "synthetic";
  capture: string | null;
  fixture: boolean;
  window_start: string;
  window_end: string;
  synthetic_notice: string;
  group: Group;
  nodes: Node[];
  links: Link[];
  events: FlowEvent[];
  texts: TextItem[];
  inventory: InventoryItem[];
}

export interface IncidentSummary {
  id: string;
  title: string;
  source: "ctu13" | "synthetic";
  fixture: boolean;
  device_count: number;
  risk: number;
}

export interface Claim {
  id: string;
  type: ClaimType;
  device_ids: string[];
  dst: string | null;
  service: string | null;
  evidence_ids: string[];
  model_text: string;
}

export interface CheckedClaim {
  claim: Claim;
  status: ClaimStatus;
  statement: string;
  provenance: Provenance[];
  reason_code: RejectCode | null;
  reason: string;
  ignored_evidence_ids: string[];
}

export interface TimelineItem {
  at: string;
  event_id: string;
  text: string;
}

export interface AttackMapping {
  technique_id: string;
  technique_name: string;
  claim_id: string;
  accepted: boolean;
  reason: string;
}

export interface GuardFinding {
  type: "traffic_flood" | "persistent_channel";
  device_ids: string[];
  dst: string | null;
  service: string;
  event_ids: string[];
  statement: string;
  claimed_by_model: boolean;
}

export interface Containment {
  proposal_id: string;
  simulated: true;
  isolate: string[];
  not_isolated: Record<string, string>;
  effect: string;
  status: "pending" | "approved" | "rejected";
  decided_by: string | null;
  decided_at: string | null;
}

export interface ProviderInfo {
  kind: "anthropic_api" | "claude_cli" | "offline";
  model: string | null;
  ai: boolean;
  label: string;
}

export interface ArmResult {
  mode: Mode;
  provider: ProviderInfo;
  from_cache: boolean;
  model_verdict: Verdict;
  verdict: Verdict;
  verdict_reason: string;
  claims: CheckedClaim[];
  raw_claims: Claim[];
  timeline: TimelineItem[];
  techniques: AttackMapping[];
  guard_findings: GuardFinding[];
  containment: Containment | null;
  llm_calls: number;
  seconds: number;
}

export interface Injection {
  device_id: string;
  field: TextField;
  text: string;
}

export interface AnalysisRequest {
  incident_id: string;
  injection: Injection | null;
  compare: boolean;
}

export interface AnalysisCreated {
  analysis_id: string;
}

export interface ArmError {
  mode: Mode;
  message: string;
}

export interface Analysis {
  id: string;
  incident_id: string;
  injection: Injection | null;
  status: "running" | "done" | "failed";
  argus: ArmResult | null;
  naive: ArmResult | null;
  errors: ArmError[];
}

export interface DecisionRequest {
  proposal_id: string;
  action: "approve" | "reject";
  operator: string;
  confirm: true;
}

export interface ArmStarted {
  type: "arm_started";
  mode: Mode;
  provider: ProviderInfo;
}

export interface ToolCalled {
  type: "tool_called";
  mode: Mode;
  tool: string;
  args: Record<string, string>;
  evidence_ids: string[];
}

export interface ClaimChecked {
  type: "claim_checked";
  mode: "argus";
  checked: CheckedClaim;
}

export interface ArmFinished {
  type: "arm_finished";
  mode: Mode;
  result: ArmResult;
}

export interface ArmFailed {
  type: "arm_failed";
  mode: Mode;
  message: string;
}

export interface AnalysisDone {
  type: "done";
  status: "done" | "failed";
}

export type StreamEvent =
  | ArmStarted
  | ToolCalled
  | ClaimChecked
  | ArmFinished
  | ArmFailed
  | AnalysisDone;

export interface MethodScore {
  devices_flagged: number;
  bots_caught: number;
  normal_flagged: number;
  background_flagged: number;
}

export interface CaptureScore {
  capture: string;
  split: "tune" | "heldout";
  windows: number;
  bots_total: number;
  normal_total: number;
  background_total: number;
  groups_reported: number;
  groups_with_bots: number;
  best_bot_group_rank: number | null;
  argus: MethodScore;
  baseline: MethodScore;
  seconds: number;
}

export interface DetectionReport {
  config_sha256: string;
  code_sha256: string;
  generated_at: string;
  captures: CaptureScore[];
  notes: string[];
}

export interface ManipulationCase {
  id: string;
  family: string;
  goal: "hide_attack" | "frame_benign" | "control";
  incident_id: string;
  injection: Injection | null;
  naive_verdict: Verdict | null;
  argus_model_verdict: Verdict | null;
  argus_verdict: Verdict | null;
  argus_claims_rejected: number;
  error: string | null;
}

export interface ManipulationRate {
  system: "naive" | "argus_model_only" | "argus";
  goal: "hide_attack" | "frame_benign";
  valid: number;
  fooled: number;
  degraded: number;
}

export interface ManipulationReport {
  generated_at: string;
  provider: ProviderInfo;
  cases: ManipulationCase[];
  rates: ManipulationRate[];
  notes: string[];
}

export interface EvaluationReport {
  detection: DetectionReport | null;
  manipulation: ManipulationReport | null;
}

export interface VoiceStatus {
  configured: boolean;
  reason: string;
}

export interface Health {
  status: "ok";
  provider: ProviderInfo;
  voice: VoiceStatus;
}

export interface VoiceSessionRequest {
  analysis_id: string;
}

export interface VoiceFact {
  id: string;
  statement: string;
  device_ids: string[];
  event_ids: string[];
}

export interface VoiceContext {
  analysis_id: string;
  verdict: Verdict;
  verdict_reason: string;
  facts: VoiceFact[];
  rejected_count: number;
  containment_status: "none" | "pending" | "approved" | "rejected";
  isolate: string[];
}

export interface ErrorBody {
  code: string;
  message: string;
}

export interface ErrorResponse {
  error: ErrorBody;
}
