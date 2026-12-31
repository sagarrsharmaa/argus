"""What is simulated: the system, the faults put into it and the changes made to it."""

from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

USERS = "users"

FaultKind = Literal[
    "traffic",  # magnitude: multiplier on user requests
    "latency",  # magnitude: milliseconds added
    "packet_loss",  # magnitude: share of calls that never get an answer
    "capacity",  # magnitude: share of workers lost
    "pool",  # magnitude: share of connections lost
    "crash",  # magnitude is ignored: the service is gone
    "error_rate",  # magnitude: share of requests that fail
    "cache_failure",  # magnitude: share of cache hits lost
    "deploy",  # `changes`: the settings the deployment altered
]
MitigationKind = Literal[
    "retry_policy", "circuit_breaker", "pool_size", "scale_out", "load_shedding", "rollback"
]

SERVICE_FAULTS = {"capacity", "crash", "error_rate", "cache_failure"}
SHARE_FAULTS = {"packet_loss", "capacity", "pool", "error_rate", "cache_failure"}
MITIGATION_FIELDS: dict[str, set[str]] = {
    "retry_policy": {"attempts", "backoff_ms", "backoff_multiplier", "retry_budget"},
    "circuit_breaker": {"breaker"},
    "pool_size": {"pool"},
    "scale_out": {"replicas"},
    "load_shedding": {"rate_limit_rps", "queue"},
    "rollback": set(),
}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Service(_Model):
    name: str
    replicas: int = Field(1, ge=1)
    workers: int = Field(gt=0, description="requests one replica works on at the same time")
    queue: int = Field(ge=0, description="requests one replica lets wait")
    latency_ms: float = Field(gt=0, description="own work, without waiting on dependencies")
    error_rate: float = Field(0.0, ge=0, le=1)
    hit_ratio: float = Field(1.0, ge=0, le=1, description="for a cache: share of lookups found")
    rate_limit_rps: float | None = Field(None, ge=0, description="load shedding above this rate")


class CircuitBreaker(_Model):
    failure_threshold: float = Field(0.5, gt=0, le=1)
    window_s: float = Field(5.0, gt=0)
    min_calls: float = Field(20.0, ge=0, description="calls per window needed to judge")
    open_s: float = Field(10.0, gt=0)
    half_open_s: float = Field(2.0, gt=0)
    probe_ratio: float = Field(0.1, gt=0, le=1, description="share of calls let through as probes")


class Edge(_Model):
    caller: str
    callee: str
    timeout_ms: float = Field(gt=0)
    attempts: int = Field(1, ge=1, le=10, description="tries in total, so 1 means no retry")
    backoff_ms: float = Field(0.0, ge=0)
    backoff_multiplier: float = Field(2.0, ge=1)
    retry_budget: float | None = Field(None, ge=0, description="retries allowed per first try")
    network_ms: float = Field(1.0, gt=0)
    breaker: CircuitBreaker | None = None
    pool: int | None = Field(None, gt=0, description="connections per caller replica")
    pool_timeout_ms: float = Field(1000.0, gt=0, description="longest wait for a connection")
    critical: bool = True
    calls: float = Field(1.0, ge=0, description="calls every request makes")
    fallback_for: str | None = Field(None, description="cache whose misses also land here")
    fallback_calls: float = Field(1.0, ge=0, description="calls one cache miss makes")

    @property
    def key(self) -> str:
        return f"{self.caller}->{self.callee}"


class SystemConfig(_Model):
    """Edges of one caller are called one after another, in the order listed."""

    rps: float = Field(ge=0)
    services: tuple[Service, ...]
    edges: tuple[Edge, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        names = [service.name for service in self.services]
        keys = [edge.key for edge in self.edges]
        if len(set(names)) != len(names) or USERS in names:
            raise ValueError("service names must be unique and not 'users'")
        if len(set(keys)) != len(keys):
            raise ValueError("only one edge per caller and callee")
        if [edge.caller for edge in self.edges].count(USERS) != 1:
            raise ValueError("exactly one edge must start at 'users'")
        seen: set[str] = set()
        for edge in self.edges:
            if edge.callee not in names or edge.caller not in {*names, USERS}:
                raise ValueError(f"unknown service in {edge.key}")
            if edge.fallback_for and f"{edge.caller}->{edge.fallback_for}" not in seen:
                raise ValueError(f"{edge.key}: the cache edge must be listed before its fallback")
            if edge.caller == USERS and (edge.pool or edge.fallback_for or edge.calls != 1):
                raise ValueError("users make one plain call per request")
            seen.add(edge.key)
        self.call_order()
        return self

    def call_order(self) -> list[str]:
        """Service names, every caller before the services it calls."""
        graph: dict[str, list[str]] = {service.name: [] for service in self.services}
        for edge in self.edges:
            if edge.caller != USERS:
                graph[edge.callee].append(edge.caller)
        try:
            return list(TopologicalSorter(graph).static_order())
        except CycleError as error:
            raise ValueError("services must not call each other in a circle") from error

    def changed(self, target: str, changes: dict[str, Any]) -> Self:
        """The same system with some settings of one service or edge replaced."""
        services = tuple(
            Service.model_validate({**s.model_dump(), **changes}) if s.name == target else s
            for s in self.services
        )
        edges = tuple(
            Edge.model_validate({**e.model_dump(), **changes}) if e.key == target else e
            for e in self.edges
        )
        return type(self)(rps=self.rps, services=services, edges=edges)

    def restored(self, target: str, original: "SystemConfig") -> Self:
        """The same system with one service or edge as it is in `original`."""
        services = tuple(
            next(o for o in original.services if o.name == target) if s.name == target else s
            for s in self.services
        )
        edges = tuple(
            next(o for o in original.edges if o.key == target) if e.key == target else e
            for e in self.edges
        )
        return type(self)(rps=self.rps, services=services, edges=edges)


class Fault(_Model):
    """Active from start_s until end_s. A target is 'users', a service or 'caller->callee'."""

    kind: FaultKind
    target: str
    magnitude: float = Field(1.0, ge=0)
    start_s: float = Field(ge=0)
    end_s: float
    changes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end_s <= self.start_s:
            raise ValueError("a fault must end after it starts")
        if self.kind in SHARE_FAULTS and self.magnitude > 1:
            raise ValueError(f"{self.kind}: magnitude is a share between 0 and 1")
        if bool(self.changes) != (self.kind == "deploy"):
            raise ValueError("a deploy, and only a deploy, needs changes")
        if (self.kind == "traffic") != (self.target == USERS):
            raise ValueError("traffic, and only traffic, targets 'users'")
        if self.kind in SERVICE_FAULTS and "->" in self.target:
            raise ValueError(f"{self.kind} targets a service")
        if self.kind == "pool" and "->" not in self.target:
            raise ValueError("pool targets an edge")
        return self


class Mitigation(_Model):
    """A setting changed at a moment. A rollback restores the target's original settings."""

    kind: MitigationKind
    target: str
    at_s: float = Field(ge=0)
    changes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> Self:
        allowed = MITIGATION_FIELDS[self.kind]
        if not set(self.changes) <= allowed or bool(self.changes) != bool(allowed):
            raise ValueError(f"{self.kind} takes {sorted(allowed) or 'no changes'}")
        return self


class Scenario(_Model):
    config: SystemConfig
    faults: tuple[Fault, ...] = ()
    mitigations: tuple[Mitigation, ...] = ()
    duration_s: float = Field(gt=0)
    tick_ms: float = Field(100.0, gt=0, le=1000)

    @model_validator(mode="after")
    def _check(self) -> Self:
        services = {service.name for service in self.config.services}
        edges = {edge.key: edge for edge in self.config.edges}
        for item in (*self.faults, *self.mitigations):
            if item.target not in {*services, *edges} and item.kind != "traffic":
                raise ValueError(f"unknown target {item.target}")
            if item.kind == "pool" and edges[item.target].pool is None:
                raise ValueError(f"{item.target} has no connection pool")
        for time_s in self.change_times():
            self.config_at(time_s)
        return self

    def change_times(self) -> list[float]:
        """Every moment at which a fault or a setting changes."""
        times = {0.0} | {m.at_s for m in self.mitigations}
        for fault in self.faults:
            times |= {fault.start_s, fault.end_s}
        return sorted(times)

    def config_at(self, time_s: float) -> SystemConfig:
        """The settings in force: deployments, mitigations and rollbacks up to now, in order."""
        steps = [
            (f.start_s, f.target, f.changes)
            for f in self.faults
            if f.kind == "deploy" and f.start_s <= time_s < f.end_s
        ]
        steps += [(m.at_s, m.target, m.changes) for m in self.mitigations if m.at_s <= time_s]
        config = self.config
        for _, target, changes in sorted(steps, key=lambda step: step[0]):
            if changes:
                config = config.changed(target, changes)
            else:
                config = config.restored(target, self.config)
        return config
