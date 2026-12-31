"""The JSON contract between the API, the screen and the voice."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from blackbox.case import Case
from blackbox.metrics import BreakerState, Status

Phase = Literal["healthy", "faults_active", "faults_cleared"]
ControlAction = Literal["pause", "resume", "reset"]
DiscoveryStatus = Literal["searching", "checking", "found", "none", "stopped", "failed"]
# A deployment needs a list of changed settings, so it cannot be started from outside yet.
BreakKind = Literal[
    "traffic",
    "latency",
    "packet_loss",
    "capacity",
    "pool",
    "crash",
    "error_rate",
    "cache_failure",
]
MAX_FAULTS = 5
MAX_FAULT_S = 600


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class FaultRequest(_Request):
    kind: BreakKind
    target: str = Field(max_length=100)
    magnitude: float
    duration_s: float = Field(ge=1, le=MAX_FAULT_S)


class BreakRequest(_Request):
    scenario: Literal["retry_storm"] | None = None
    faults: list[FaultRequest] | None = Field(None, min_length=1, max_length=MAX_FAULTS)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.scenario is None) == (self.faults is None):
            raise ValueError("send either a scenario or a list of faults")
        return self


class ControlRequest(_Request):
    action: ControlAction


class InvestigateRequest(_Request):
    pass


class DecisionRequest(_Request):
    """A decision counts only for exactly the proposal the person saw or heard."""

    run_id: str = Field(max_length=100)
    revision: int


class DiscoverRequest(_Request):
    action: Literal["start", "stop"]


class VoiceSessionRequest(_Request):
    pass


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class AiInfo(BaseModel):
    """`ai` is False when no model runs, so that nothing can pass for an AI answer."""

    ai: bool
    model: str | None
    label: str


class VoiceStatus(BaseModel):
    configured: bool
    reason: str


class Health(BaseModel):
    status: Literal["ok"]
    ai: AiInfo
    voice: VoiceStatus


class ServiceInfo(BaseModel):
    name: str
    label: str
    kind: str
    plain: str


class EdgeInfo(BaseModel):
    source: str
    target: str
    critical: bool


class FaultInfo(BaseModel):
    kind: BreakKind
    label: str
    plain: str
    targets: list[str]
    default_magnitude: float
    unit: str


class ScenarioInfo(BaseModel):
    id: str
    label: str
    plain: str


class SystemInfo(BaseModel):
    services: list[ServiceInfo]
    edges: list[EdgeInfo]
    faults: list[FaultInfo]
    scenarios: list[ScenarioInfo]


class Users(BaseModel):
    ok_rps: float
    failed_rps: float
    failed_rate: float
    latency_ms: float


class ServiceState(BaseModel):
    name: str
    status: Status
    latency_ms: float
    error_rate: float
    in_flight: float
    capacity: int
    queue: float
    queue_limit: int


class EdgeState(BaseModel):
    source: str
    target: str
    attempts_rps: float
    retry_rps: float
    timeout_rate: float
    pool_in_use: float | None
    pool_size: float | None
    breaker: BreakerState | None


class ActiveFault(BaseModel):
    kind: BreakKind
    target: str
    magnitude: float
    ends_in_s: float


class EventItem(BaseModel):
    id: int
    t_s: float
    kind: str
    text: str


class History(BaseModel):
    t_s: list[float]
    ok_rps: list[float]
    failed_rps: list[float]
    latency_ms: list[float]


class Weakness(BaseModel):
    """Small problems that are harmless alone and keep the shop down together."""

    faults: list[FaultRequest]  # two or three, exactly as /api/break takes them
    parts: list[str]  # one plain sentence for each of them
    text: str  # what happened in the longest test
    failed_pct: float  # of all orders in that test
    still_down_at: float  # 1, 0.9 or 0.8: the weakest tried share of the strength that is enough
    variations_down: int  # of `variations`, the tests with slightly changed settings
    variations: int
    checked: Literal["confirmed", "not_covered"]  # by the second simulation
    others: int  # other combinations that kept the shop down
    ran: bool  # it was put into the live shop


class Discovery(BaseModel):
    """The search on copies of the shop. Only for people: the investigator never gets it."""

    id: int
    status: DiscoveryStatus
    tested: int  # finished tests, each of one problem or one combination
    total: int | None  # not known until all problems and pairs were tested; then it stays
    problems: int | None = None  # on the list. None until each of them was tested alone
    left_out: int | None = None  # of `problems`: not combined, as they are not harmless enough
    text: str  # the one line to show and to say
    also_known: bool  # the retry storm was found again; it is never the result
    result: Weakness | None  # only with "found"


class State(BaseModel):
    version: int
    run_id: str
    phase: Phase
    running: bool
    speed: float
    t_s: float
    users: Users
    services: list[ServiceState]
    edges: list[EdgeState]
    active_faults: list[ActiveFault]
    events: list[EventItem]
    history: History
    headline: str
    # Under 1% failed and under twice the wait of a healthy shop, as for a recovery. Whatever says
    # how customers are doing now uses this. `headline` is written from the same limits.
    served_normally: bool
    discovery: Discovery | None
    case: Case | None
