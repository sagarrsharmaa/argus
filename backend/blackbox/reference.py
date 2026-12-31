"""A second, independent simulation to check the first one against.

It follows single requests with random service times instead of flows, and shares no rules with
`engine.py`, only the settings. It is slow and covers one line only: the gateway calling orders.
Everything orders calls is a random delay without a line of its own.
"""

import random
from collections import deque
from dataclasses import dataclass
from heapq import heappop, heappush
from typing import Any, Literal

from blackbox.config import Edge, Scenario

ENTRY, SERVICE = "gateway", "orders"
BEFORE_CALL_S = 0.036  # network, gateway and auth, before the gateway calls orders


@dataclass(frozen=True)
class Outcome:
    """User requests that ended, by second."""

    succeeded: list[int]
    failed: list[int]

    def failed_pct(self, start_s: float, end_s: float | None = None) -> float:
        end = None if end_s is None else round(end_s)
        good, bad = (sum(x[round(start_s) : end]) for x in (self.succeeded, self.failed))
        return 100 * bad / max(1, good + bad)

    def recovery_s(self, since_s: float) -> int | None:
        """Whole seconds until under 1% fail for good. None without 10 good seconds at the end."""
        since = round(since_s)
        last = since - 1
        for i in range(since, len(self.failed)):
            if self.failed[i] >= 0.01 * (self.failed[i] + self.succeeded[i]):
                last = i
        return None if len(self.failed) - 1 - last < 10 else last + 1 - since


class _World:
    """The settings in force at one moment, looked up by name."""

    def __init__(self, scenario: Scenario, time_s: float, scale: float) -> None:
        config = scenario.config_at(time_s)
        faults = [f for f in scenario.faults if f.start_s <= time_s < f.end_s]
        self.services = {s.name: s for s in config.services}
        self.edges = config.edges
        self.rate = config.rps * scale
        self.slow = dict.fromkeys(self.services, 0.0)
        self.lost = dict.fromkeys(self.services, 0.0)
        self.crashed: set[str] = set()
        for fault in faults:
            if fault.kind == "traffic":
                self.rate *= fault.magnitude
            elif fault.kind == "latency" and fault.target in self.slow:
                self.slow[fault.target] += fault.magnitude / 1000
            elif fault.kind == "packet_loss" and fault.target in self.lost:
                self.lost[fault.target] = fault.magnitude
            elif fault.kind == "crash" and fault.target not in (ENTRY, SERVICE):
                self.crashed.add(fault.target)
            else:
                raise ValueError(f"the reference does not know {fault.kind} at {fault.target}")
        spec = self.services[SERVICE]
        self.slots = round(spec.replicas * spec.workers * scale)
        self.line = round(spec.replicas * spec.queue * scale)
        self.call = next(e for e in self.edges if e.key == f"{ENTRY}->{SERVICE}")
        self.limits = {
            name: None if limit is None else limit * scale
            for name in (ENTRY, SERVICE)
            for limit in [self.services[name].rate_limit_rps]
        }

    def mean_s(self, name: str) -> float:
        """Own work plus the calls below it."""
        below = [e for e in self.edges if e.caller == name]
        own = self.services[name].latency_ms / 1000 + self.slow[name]
        return own + sum(e.network_ms / 1000 + self.mean_s(e.callee) for e in below)


def follow_requests(
    scenario: Scenario,
    seed: int = 1,
    scale: float = 0.25,
    order: Literal["fifo", "random"] = "fifo",
) -> Outcome:
    """Run the scenario. scale shrinks traffic, workers and lines together to save time."""
    for change in scenario.mitigations:
        if change.kind in ("circuit_breaker", "pool_size"):
            raise ValueError(f"the reference does not know {change.kind}")
    rng = random.Random(seed)
    duration = round(scenario.duration_s)
    succeeded, failed = [0] * duration, [0] * duration
    world = _World(scenario, 0.0, scale)
    line: deque[list[Any]] = deque()
    busy = 0
    saved_retries = 0.0  # retry budget: every first try saves up a part of a retry
    tokens = {ENTRY: 1.0, SERVICE: 1.0}
    events: list[tuple[float, int, str, Any]] = []
    count = 0

    def plan(time_s: float, kind: str, what: Any = None) -> None:
        nonlocal count
        count += 1
        heappush(events, (time_s, count, kind, what))

    def spread(mean_s: float) -> float:
        return sum(rng.expovariate(4 / mean_s) for _ in range(4))

    def call(edge: Edge) -> tuple[float, bool]:
        """Time and outcome of one call to a dependency, retries included."""
        spent = 0.0
        for attempt in range(edge.attempts):
            timeout_s = edge.timeout_ms / 1000
            if edge.callee in world.crashed:
                spent += edge.network_ms / 1000
            else:
                answer_s = spread(edge.network_ms / 1000 + world.mean_s(edge.callee))
                if rng.random() >= world.lost[edge.callee] and answer_s <= timeout_s:
                    return spent + answer_s, True
                spent += timeout_s
            if attempt < edge.attempts - 1:
                spent += edge.backoff_ms / 1000 * edge.backoff_multiplier**attempt
        return spent, False

    def work() -> tuple[float, bool]:
        spent = spread(world.services[SERVICE].latency_ms / 1000 + world.slow[SERVICE])
        found: dict[str, bool] = {}
        for edge in (e for e in world.edges if e.caller == SERVICE):
            calls = edge.calls
            if edge.fallback_for and not found[edge.fallback_for]:
                calls += edge.fallback_calls
            for _ in range(round(calls)):
                took_s, good = call(edge)
                spent += took_s
                if edge.critical and not good:
                    return spent, False
                found[edge.callee] = good and rng.random() < world.services[edge.callee].hit_ratio
        return spent, True

    def fill_slots(time_s: float) -> None:
        nonlocal busy
        while busy < world.slots and line:
            if order == "random":
                i = rng.randrange(len(line))
                line[0], line[i] = line[i], line[0]
            attempt = line.popleft()
            busy += 1
            spent, good = work()
            plan(time_s + spent, "done", (attempt, good))

    def refused(name: str) -> bool:
        if world.limits[name] is None:
            return False
        if tokens[name] < 1:
            return True
        tokens[name] -= 1
        return False

    plan(0.0, "user")
    for change_s in scenario.change_times():
        plan(change_s, "change")
    for i in range(100 * duration):
        plan(i / 100, "refill")
    while events:
        now, _, kind, what = heappop(events)
        if now >= duration:
            break
        if kind == "user":
            plan(now + rng.expovariate(world.rate), "user")
            if refused(ENTRY):
                failed[int(now)] += 1
                continue
            saved_retries = min(10.0, saved_retries + (world.call.retry_budget or 0.0))
            plan(now + BEFORE_CALL_S, "try", 0)
        elif kind == "try":
            attempt = [what, True]  # number of tries before this one, and is it still open
            if len(line) >= world.line or refused(SERVICE):
                plan(now + world.call.network_ms / 1000, "failed", attempt)
                continue
            plan(now + world.call.timeout_ms / 1000, "failed", attempt)
            line.append(attempt)
            fill_slots(now)
        elif kind == "done":
            busy -= 1
            attempt, good = what
            if attempt[1] and good:
                attempt[1] = False
                succeeded[int(now)] += 1
            elif attempt[1]:
                plan(now, "failed", attempt)
            fill_slots(now)
        elif kind == "failed" and what[1]:
            what[1] = False
            budget = world.call.retry_budget
            if what[0] + 1 < world.call.attempts and (budget is None or saved_retries >= 1):
                saved_retries -= 0 if budget is None else 1
                pause_s = world.call.backoff_ms / 1000 * world.call.backoff_multiplier ** what[0]
                plan(now + pause_s, "try", what[0] + 1)
            else:
                failed[int(now)] += 1
        elif kind == "refill":
            for name, limit in world.limits.items():
                tokens[name] = min(max(1.0, (limit or 0) / 10), tokens[name] + (limit or 0) / 100)
        elif kind == "change":
            world = _World(scenario, now, scale)
            while len(line) > world.line:  # a shorter line turns the last ones away
                plan(now, "failed", line.pop())
            fill_slots(now)
    return Outcome(succeeded, failed)
