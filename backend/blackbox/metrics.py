"""What a run produces: one row per tick for users, every service and every edge."""

from dataclasses import dataclass
from typing import Literal, NamedTuple

from blackbox.config import Scenario

Status = Literal["healthy", "degraded", "saturated", "critical", "down"]
BreakerState = Literal["none", "closed", "open", "half_open"]

# One yardstick for services and for users, used by the health status and the score.
UNHEALTHY_FAILURES = 0.01
UNHEALTHY_SLOWDOWN = 2.0
CRITICAL_FAILURES = 0.5
SATURATED_WAIT = 1.0  # requests wait in line for at least as long as they are worked on


class UserTick(NamedTuple):
    offered_rps: float
    success_rps: float
    failed_rps: float
    latency_ms: float  # mean time until a user gets an answer, good or bad, retries included
    waiting: float


class ServiceTick(NamedTuple):
    arrival_rps: float
    throughput_rps: float  # includes answers that come too late for the caller
    latency_ms: float  # mean time in the queue plus mean time held by a worker
    error_rate: float  # share of arrivals turned away or answered with an error
    in_flight: float
    queue: float
    utilization: float
    status: Status
    own_ms: float  # mean time of the service's own work, as traces show it
    own_error_rate: float  # share of requests that end with an error of its own
    hit_ratio: float  # for a cache: share of lookups found
    slots: float  # workers running now, over all replicas


class EdgeTick(NamedTuple):
    calls_rps: float
    attempts_rps: float
    retry_rps: float  # retries that were really sent, a part of attempts_rps
    latency_ms: float  # mean time of one attempt as the caller sees it
    timeout_rate: float  # share of accepted calls whose answer will come too late
    attempt_failure_rate: float
    call_failure_rate: float  # after all retries
    wasted_rps: float  # calls the callee accepted now although their answer will reach nobody
    pending: float
    pool_in_use: float
    pool_waiting: float
    pool_size: float
    breaker: BreakerState
    lost_rate: float  # share of attempts that never got an answer, not even a late one
    network_ms: float  # mean time on the way, there and back


class Event(NamedTuple):
    """A change to the system that its operators would find in their deploy log."""

    time_s: float
    kind: str
    target: str
    changes: dict


@dataclass(frozen=True)
class Ledger:
    """Where everything that entered ended up. entered == succeeded + failed + open."""

    entered: float
    succeeded: float
    failed: float
    open: float


@dataclass(frozen=True)
class Result:
    scenario: Scenario
    times_s: list[float]  # start of each tick
    users: list[UserTick]
    services: dict[str, list[ServiceTick]]
    edges: dict[str, list[EdgeTick]]
    events: list[Event]
    normal_latency_ms: float  # what users wait when nothing is queued and nothing is broken
    user_ledger: Ledger
    service_ledgers: dict[str, Ledger]


def health(error_rate: float, slowdown: float, wait_per_work: float) -> Status:
    if error_rate >= CRITICAL_FAILURES:
        return "critical"
    if wait_per_work >= SATURATED_WAIT:
        return "saturated"
    if error_rate >= UNHEALTHY_FAILURES or slowdown >= UNHEALTHY_SLOWDOWN:
        return "degraded"
    return "healthy"
