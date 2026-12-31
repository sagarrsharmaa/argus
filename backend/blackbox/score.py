"""How bad was it, and which fix is better? Fixed thresholds, the same for every scenario."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from blackbox.config import USERS
from blackbox.metrics import (
    CRITICAL_FAILURES,
    UNHEALTHY_FAILURES,
    UNHEALTHY_SLOWDOWN,
    Result,
    UserTick,
)

Severity = Literal["harmless", "localized", "degraded", "cascading", "catastrophic"]

SUSTAINED_S = 5.0  # a service counts as affected after this long without being healthy
STABLE_S = 10.0  # recovered means healthy for at least this long, up to the end of the run
CASCADE_FAILURES = 0.10  # one user request in ten


@dataclass(frozen=True)
class Score:
    """The damage in one period: from the first fault, or from since_s, to the end of the run.

    failed_pct: failed user requests in the period. Only compare runs with the same period.
    final_failed_pct: the same over the last 10 seconds of the run.
    affected: services that were not healthy for 5 seconds in a row.
    blast_radius_pct: of all services that no fault touched directly, the share that got sick
        anyway.
    spread_path: the longest chain in which one service got sick after a service it calls or is
        called by. It starts where a fault acts.
    spread_depth: the steps in that chain.
    latency_increase: slowest 10-second average a user saw, divided by the normal wait.
    recovery_s: seconds until users are fine for good, counted from the end of the last fault, or
        from since_s if it is given. None if the run ends before that.
    """

    failed_pct: float
    final_failed_pct: float
    affected: tuple[str, ...]
    blast_radius_pct: float
    spread_path: tuple[str, ...]
    spread_depth: int
    latency_increase: float
    recovery_s: float | None
    severity: Severity


def classify(
    failed: float, final_failed: float, latency_increase: float, sick: bool, spread: bool
) -> Severity:
    """What users felt comes first. Shares are 0 to 1. The first rule that matches wins.

    catastrophic: half of all requests failed, or half still fail at the end of the run.
    cascading: 10% of requests failed, and a service that no fault touched got sick.
    degraded: users noticed: 1% of requests failed or answers took twice as long.
    localized: a service was sick but users were fine.
    harmless: nothing was sick.
    """
    if max(failed, final_failed) >= CRITICAL_FAILURES:
        return "catastrophic"
    if failed >= CASCADE_FAILURES and spread:
        return "cascading"
    if failed >= UNHEALTHY_FAILURES or latency_increase >= UNHEALTHY_SLOWDOWN:
        return "degraded"
    return "localized" if sick else "harmless"


def score(result: Result, since_s: float | None = None) -> Score:
    """Judge a run. For a fork, since_s is the moment of the change: only what follows counts."""
    faults = result.scenario.faults
    dt = result.scenario.tick_ms / 1000
    fault_s = min((fault.start_s for fault in faults), default=0.0)
    faults_end_s = max((fault.end_s for fault in faults), default=0.0)
    first = round((fault_s if since_s is None else since_s) / dt)
    users = result.users[first:]
    if not users:
        raise ValueError("the run ends before the period to judge")

    failed = _failed_share(users)
    final_failed = _failed_share(users[-round(STABLE_S / dt) :])
    latency = _worst_average([row.latency_ms for row in users], round(STABLE_S / dt))
    latency_increase = latency / result.normal_latency_ms

    affected = tuple(name for name in result.services if _onset(result, name, first) is not None)
    # Services a fault acts on. For a fault on a call, both ends of it.
    hit = {name for fault in faults for name in fault.target.split("->")}
    spared = [name for name in result.services if name not in hit]
    spread = [name for name in spared if name in affected]
    path = _spread_path(result, hit, affected, round(fault_s / dt))
    return Score(
        failed_pct=100 * failed,
        final_failed_pct=100 * final_failed,
        affected=affected,
        blast_radius_pct=100 * len(spread) / len(spared) if spared else 0.0,
        spread_path=path,
        spread_depth=max(0, len(path) - 1),
        latency_increase=latency_increase,
        recovery_s=_recovery_s(result, faults_end_s, faults_end_s if since_s is None else since_s),
        severity=classify(failed, final_failed, latency_increase, bool(affected), bool(spread)),
    )


def compare(options: Mapping[str, Result], since_s: float) -> dict[str, Score]:
    """Judge several forks over the same period: from the change to the common end of the runs."""
    if len({(len(r.users), r.scenario.tick_ms) for r in options.values()}) > 1:
        raise ValueError("options can only be compared over the same period")
    return {name: score(result, since_s) for name, result in options.items()}


def _failed_share(rows: list[UserTick]) -> float:
    failed = sum(row.failed_rps for row in rows)
    done = failed + sum(row.success_rps for row in rows)
    return failed / done if done > 0 else 0.0


def _recovery_s(result: Result, faults_end_s: float, since_s: float) -> float | None:
    """The last unhealthy moment decides, so a short good spell does not count as recovery."""
    dt = result.scenario.tick_ms / 1000
    since = round(since_s / dt)
    if round(faults_end_s / dt) > len(result.users):
        return None
    bad = 0
    for i, row in enumerate(result.users[since:], start=1):
        slow = row.latency_ms >= UNHEALTHY_SLOWDOWN * result.normal_latency_ms
        if slow or _failed_share([row]) >= UNHEALTHY_FAILURES:
            bad = i
    stable = len(result.users) - since - bad
    if (result.scenario.faults or bad) and stable * dt < STABLE_S - dt / 2:
        return None
    return round(bad * dt, 6)


def _onset(result: Result, name: str, first: int) -> int | None:
    """The first tick, from `first` on, of a sick spell that lasts long enough to count."""
    needed = SUSTAINED_S * 1000 / result.scenario.tick_ms - 0.5  # rounded
    length = 0
    for i, row in enumerate(result.services[name][first:], start=first):
        length = 0 if row.status == "healthy" else length + 1
        if length >= needed:
            return i - length + 1
    return None


def _worst_average(values: list[float], size: int) -> float:
    size = max(1, min(size, len(values)))
    total = worst = sum(values[:size])
    for old, new in zip(values, values[size:], strict=False):
        total += new - old
        worst = max(worst, total)
    return worst / size


def _spread_path(
    result: Result, hit: set[str], affected: tuple[str, ...], start: int
) -> tuple[str, ...]:
    """Follow the sickness from service to service, in the order in which they fell ill.

    The cause of a sick service is the neighbour that fell ill last before it. This is a reading
    of the timeline, not a proof.
    """
    spread = [name for name in affected if name not in hit]
    linked: dict[str, set[str]] = {name: set() for name in (USERS, *result.services)}
    for edge in result.scenario.config.edges:
        linked[edge.caller].add(edge.callee)
        linked[edge.callee].add(edge.caller)
    fell = dict.fromkeys(sorted(hit), start)
    paths = {name: (name,) for name in fell}
    order = list(result.services)
    onsets = {name: _onset(result, name, start) for name in spread}
    # Services are listed callers first. If two fall ill in the same tick, the callee comes first.
    for name in sorted(spread, key=lambda name: (onsets[name], -order.index(name))):
        causes = [cause for cause in fell if cause in linked[name]]
        path = ()
        if causes:
            path = paths[max(causes, key=lambda cause: (fell[cause], cause in affected))]
        fell[name] = onsets[name]
        paths[name] = (*path, name)
    return max((paths[name] for name in spread), key=len, default=())
