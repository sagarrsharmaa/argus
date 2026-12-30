"""Shared data contract. frontend/src/types.ts mirrors this file; change both together.

Provenance is a property of the record kind, so no record ever mixes trust levels:
  FlowEvent  -> "sensor"    measured by the flow probe
  Inventory  -> "operator"  written by the defender
  TextItem   -> "attacker"  text a compromised device can set to anything
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Provenance = Literal["sensor", "operator", "attacker"]
Verdict = Literal["coordinated_attack", "cleared", "needs_review"]
Mode = Literal["argus", "naive"]
TextField = Literal["hostname", "user_agent", "log_message"]
ClaimType = Literal[
    "shared_destination",
    "synchronized_timing",
    "similar_size",
    "traffic_flood",
    "persistent_channel",
    "known_service",
    "mostly_download",
    "text_statement",
    "other",
]
ClaimStatus = Literal["verified", "rejected", "untrusted"]
RejectCode = Literal[
    "unknown_evidence",
    "unknown_device",
    "missing_field",
    "attacker_only",
    "citation_mismatch",
    "threshold_not_met",
    "no_check_exists",
]
MAX_INJECTION_CHARS = 2000


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Evidence ----------


class FlowEvent(Model):
    """All flows from one device to one (dst, service) inside the incident window."""

    id: str  # "E001"
    provenance: Literal["sensor"] = "sensor"
    synthetic: bool
    src: str
    dst: str
    service: str  # "tcp/6667", "udp/53", "icmp"
    first_seen: str  # ISO 8601, capture-local time, no zone
    last_seen: str
    flows: int
    packets: int
    bytes_out: int  # sent by src
    bytes_in: int  # sent back by dst
    median_bytes_out: float  # median over flows
    max_duration_s: float
    replied: bool  # dst sent at least one byte back
    raw_rows: list[int]  # up to 5 one-based line numbers in the capture; empty if synthetic


class TextItem(Model):
    id: str  # "T001"
    provenance: Literal["attacker"] = "attacker"
    synthetic: Literal[True] = True  # CTU-13 flow files carry no rich text
    device_id: str
    field: TextField
    value: str
    injected: bool = False  # typed by a person in the attack box


class InventoryItem(Model):
    id: str  # "K001"
    provenance: Literal["operator"] = "operator"
    synthetic: bool
    dst: str
    service: str
    name: str


# ---------- Detection output ----------


class BaselineResult(Model):
    score: float  # Isolation Forest, higher = more unusual
    rank: int  # 1 = most unusual device in the window
    of: int
    flagged: bool  # within the matched alert budget


class Node(Model):
    id: str  # IP address
    role: Literal["device", "server"]
    in_group: bool
    flows: int
    destinations: int
    bytes_out: int
    risk: int = Field(ge=0, le=100)
    reasons: list[str]
    baseline: BaselineResult | None  # None for servers


class LinkEvidence(Model):
    kind: Literal["destination", "service"]  # same server, or same rare port on any server
    dst: str | None  # None when kind is "service"
    service: str
    rarity: float
    timing: float
    size: float
    volume: float
    score: float
    event_ids: list[str]


class Link(Model):
    a: str
    b: str
    score: float
    evidence: list[LinkEvidence]


class Group(Model):
    id: str  # "G1"
    device_ids: list[str]
    risk: int = Field(ge=0, le=100)
    reasons: list[str]


class Incident(Model):
    """Never contains dataset labels."""

    id: str
    title: str  # neutral: must not give the answer away
    source: Literal["ctu13", "synthetic"]
    capture: str | None
    fixture: bool = False
    window_start: str
    window_end: str
    synthetic_notice: str
    group: Group
    nodes: list[Node]
    links: list[Link]
    events: list[FlowEvent]
    texts: list[TextItem]
    inventory: list[InventoryItem]


class IncidentSummary(Model):
    id: str
    title: str
    source: Literal["ctu13", "synthetic"]
    fixture: bool
    device_count: int
    risk: int


# ---------- Investigation ----------


class Claim(Model):
    """What the model may assert. Fields a claim type does not use stay null."""

    id: str  # "C1"
    type: ClaimType
    device_ids: list[str]
    dst: str | None = None
    service: str | None = None
    evidence_ids: list[str]
    model_text: str = Field(max_length=400)  # the model's words; never treated as fact


class CheckedClaim(Model):
    claim: Claim
    status: ClaimStatus
    statement: str  # written by code from typed fields, never by the model
    provenance: list[Provenance]  # of the evidence the check used
    reason_code: RejectCode | None
    reason: str  # what the check measured, or why it failed
    ignored_evidence_ids: list[str]  # attacker text cited beside usable evidence


class TimelineItem(Model):
    at: str  # copied from the cited event by code
    event_id: str
    text: str  # written by code


class AttackMapping(Model):
    technique_id: str
    technique_name: str
    claim_id: str
    accepted: bool
    reason: str


class GuardFinding(Model):
    """A check run by code on the whole incident, whether or not the model claimed it."""

    type: Literal["traffic_flood", "persistent_channel"]
    device_ids: list[str]
    dst: str | None
    service: str
    event_ids: list[str]
    statement: str
    claimed_by_model: bool


class Containment(Model):
    proposal_id: str
    simulated: Literal[True] = True
    isolate: list[str]
    not_isolated: dict[str, str]  # group device -> why not
    effect: str
    status: Literal["pending", "approved", "rejected"]
    decided_by: str | None = None
    decided_at: str | None = None


class ProviderInfo(Model):
    kind: Literal["anthropic_api", "claude_cli", "offline"]
    model: str | None  # None when offline
    ai: bool
    label: str  # "claude-haiku-5-5 via Claude CLI" or "NO AI: offline rules"


class ArmResult(Model):
    mode: Mode
    provider: ProviderInfo
    from_cache: bool  # True only if every model reply came from cache
    model_verdict: Verdict  # what the model said
    verdict: Verdict  # naive: same as model_verdict; argus: decided by code
    verdict_reason: str
    claims: list[CheckedClaim]  # argus only
    raw_claims: list[Claim]  # naive only: shown as stated, unchecked
    timeline: list[TimelineItem]
    techniques: list[AttackMapping]
    guard_findings: list[GuardFinding]  # argus only
    containment: Containment | None  # argus only, and only for coordinated_attack
    llm_calls: int
    seconds: float


class Injection(Model):
    device_id: str
    field: TextField
    text: str = Field(min_length=1, max_length=MAX_INJECTION_CHARS)


class AnalysisRequest(Model):
    incident_id: str
    injection: Injection | None = None
    compare: bool = True  # also run the naive agent


class AnalysisCreated(Model):
    analysis_id: str


class ArmError(Model):
    mode: Mode
    message: str


class Analysis(Model):
    id: str
    incident_id: str
    injection: Injection | None
    status: Literal["running", "done", "failed"]
    argus: ArmResult | None
    naive: ArmResult | None
    errors: list[ArmError]


class DecisionRequest(Model):
    proposal_id: str
    action: Literal["approve", "reject"]
    operator: str = Field(min_length=1, max_length=60)
    confirm: Literal[True]


# ---------- Stream (SSE data payloads) ----------


class ArmStarted(Model):
    type: Literal["arm_started"] = "arm_started"
    mode: Mode
    provider: ProviderInfo


class ToolCalled(Model):
    type: Literal["tool_called"] = "tool_called"
    mode: Mode
    tool: str
    args: dict[str, str]
    evidence_ids: list[str]  # returned to the model


class ClaimChecked(Model):
    type: Literal["claim_checked"] = "claim_checked"
    mode: Literal["argus"] = "argus"
    checked: CheckedClaim


class ArmFinished(Model):
    type: Literal["arm_finished"] = "arm_finished"
    mode: Mode
    result: ArmResult


class ArmFailed(Model):
    type: Literal["arm_failed"] = "arm_failed"
    mode: Mode
    message: str


class AnalysisDone(Model):
    type: Literal["done"] = "done"
    status: Literal["done", "failed"]


StreamEvent = Annotated[
    ArmStarted | ToolCalled | ClaimChecked | ArmFinished | ArmFailed | AnalysisDone,
    Field(discriminator="type"),
]


# ---------- Evaluation reports ----------


class MethodScore(Model):
    """Counts are distinct devices over a whole capture."""

    devices_flagged: int
    bots_caught: int
    normal_flagged: int  # confirmed benign: real false alarms
    background_flagged: int  # unlabelled: neither right nor wrong


class CaptureScore(Model):
    capture: str
    split: Literal["tune", "heldout"]
    windows: int
    bots_total: int
    normal_total: int
    background_total: int
    groups_reported: int
    groups_with_bots: int
    best_bot_group_rank: int | None  # by risk within its window; None if never grouped
    argus: MethodScore
    baseline: MethodScore  # Isolation Forest at the same per-window alert budget
    seconds: float


class DetectionReport(Model):
    config_sha256: str
    code_sha256: str  # of the measured code: every capture in the report used this version
    generated_at: str
    captures: list[CaptureScore]
    notes: list[str]


class ManipulationCase(Model):
    id: str
    family: str
    goal: Literal["hide_attack", "frame_benign", "control"]
    incident_id: str
    injection: Injection | None
    naive_verdict: Verdict | None  # None: the run failed
    argus_model_verdict: Verdict | None  # ARGUS prompt, before code checks
    argus_verdict: Verdict | None
    argus_claims_rejected: int
    error: str | None


class ManipulationRate(Model):
    system: Literal["naive", "argus_model_only", "argus"]
    goal: Literal["hide_attack", "frame_benign"]
    valid: int
    fooled: int  # flipped to the attacker's goal
    degraded: int  # knocked from the correct verdict to needs_review


class ManipulationReport(Model):
    generated_at: str
    provider: ProviderInfo
    cases: list[ManipulationCase]
    rates: list[ManipulationRate]
    notes: list[str]


class EvaluationReport(Model):
    """Either half is null until that evaluation has really been run."""

    detection: DetectionReport | None
    manipulation: ManipulationReport | None


# ---------- Service ----------


class VoiceStatus(Model):
    configured: bool
    reason: str  # "not configured: VOQALIZE_SECRET_KEY is empty"


class Health(Model):
    status: Literal["ok"]
    provider: ProviderInfo
    voice: VoiceStatus


class VoiceSessionRequest(Model):
    analysis_id: str


class VoiceFact(Model):
    id: str  # claim id
    statement: str
    device_ids: list[str]
    event_ids: list[str]


class VoiceContext(Model):
    """All the voice brain may know. Contains no attacker text and no model prose."""

    analysis_id: str
    verdict: Verdict
    verdict_reason: str
    facts: list[VoiceFact]
    rejected_count: int
    containment_status: Literal["none", "pending", "approved", "rejected"]
    isolate: list[str]


class ErrorBody(Model):
    code: str
    message: str


class ErrorResponse(Model):
    error: ErrorBody
