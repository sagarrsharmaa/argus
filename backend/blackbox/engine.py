"""The deterministic simulator. One set of flow rules, the same for every service and call.

Amounts are expected values, not random draws. Each tick has two passes: from the databases up,
what a call costs and how often it works right now; then from the users down, where the load goes.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil, exp
from typing import Any

from blackbox.config import USERS, Edge, Fault, Mitigation, Scenario, Service, SystemConfig
from blackbox.metrics import (
    BreakerState,
    EdgeTick,
    Event,
    Ledger,
    Result,
    ServiceTick,
    UserTick,
    health,
)

# The time a request is worked on spreads around its mean like an Erlang distribution with four
# stages: few are instant, the slowest 1% take 2.51 times the mean.
STAGES = 4
EPSILON = 1e-9


def _late(wait_s: float, work_s: float, timeout_s: float) -> tuple[float, float]:
    """Share of answers slower than the timeout, and the mean time cost of the ones in time.

    Lines are first come, first served, so everybody at the end of a line waits the same wait_s.
    Only the work after it varies.
    """
    left_s = timeout_s - wait_s
    if left_s <= 0:
        return 1.0, 0.0
    x = STAGES * left_s / work_s
    if x > 60:
        return 0.0, wait_s + work_s
    decay = exp(-x)
    late = min(1.0, decay * (1 + x + x * x / 2 + x**3 / 6))
    worked_s = max(0.0, work_s * (1 - late - decay * x**4 / 24))
    return late, wait_s * (1 - late) + worked_s


def _serve(
    waiting: float, busy: float, arriving: float, slots: float, hold_s: float, dt: float
) -> tuple[float, float, float]:
    """Fill free slots from the line. Each piece of work keeps its slot for hold_s on average."""
    x = dt / hold_s
    keep = exp(-x)
    still_in = (1 - keep) / x  # of the work started during this tick
    started = min(waiting + arriving, max(0.0, (slots - busy * keep) / still_in))
    return waiting + arriving - started, busy * keep + started * still_in, started


def _drain(stock: float, entering: float, mean_s: float, dt: float) -> tuple[float, float]:
    """What is left and what has come out of a delay of mean_s on average."""
    if stock == entering == 0:
        return 0.0, 0.0
    x = dt / max(mean_s, 1e-6)
    keep = exp(-x)
    left = stock * keep + entering * (1 - keep) / x
    return left, max(0.0, stock + entering - left)


class _Node:
    """A service: a bounded line in front of a limited number of workers."""

    STATE = ("waiting", "busy", "turned_away", "entered", "succeeded", "failed")

    def __init__(self, name: str) -> None:
        self.name = name
        self.links: list[_Link] = []
        self.waiting = self.busy = 0.0
        self.turned_away = 0.0  # share of arrivals rejected in the last tick
        self.entered = self.succeeded = self.failed = 0.0
        self.arriving = 0.0
        self.normal_s = 0.0
        self.slots = 0.0

    def configure(self, spec: Service, faults: list[Fault]) -> None:
        if self.slots == 0:
            self.turned_away = 0.0  # it may be coming back from a crash
        self.slots = float(spec.replicas * spec.workers)
        self.line = float(spec.replicas * spec.queue)
        self.own_s = spec.latency_ms / 1000
        self.hit_ratio = spec.hit_ratio
        self.rate_limit = spec.rate_limit_rps
        works = 1 - spec.error_rate
        for fault in faults:
            if fault.kind == "latency":
                self.own_s += fault.magnitude / 1000
            elif fault.kind == "capacity":
                self.slots *= 1 - fault.magnitude
            elif fault.kind == "crash":
                self.slots = 0.0
            elif fault.kind == "error_rate":
                works *= 1 - fault.magnitude
            elif fault.kind == "cache_failure":
                self.hit_ratio *= 1 - fault.magnitude
        self.works = works

    def look(self) -> None:
        """How long a worker is held and how often the request works, dependencies included."""
        hold = self.own_s
        ok = self.works
        reach = 1.0  # share of requests that get as far as this call
        for link in self.links:
            link.look()
            missed = 0.0
            if link.cache is not None:
                missed = 1 - link.cache.node.hit_ratio * link.cache.call_ok
            link.volume = reach * (link.calls + missed * link.fallback_calls)
            hold += link.volume * link.call_s
            if link.critical:
                works = link.call_ok**link.calls
                works *= 1 - missed * (1 - link.call_ok**link.fallback_calls)
                reach *= works
        self.hold_s = hold
        self.ok = ok * reach
        if self.slots > 0:
            self.wait_s = self.waiting * hold / self.slots
        else:
            self.wait_s = 0.0
            self.turned_away = 1.0
            self.ok = 0.0

    def step(self, dt: float) -> ServiceTick:
        arrived = self.arriving
        self.arriving = 0.0
        self.entered += arrived
        if self.slots > 0:
            admitted = arrived
            if self.rate_limit is not None:
                admitted = min(arrived, self.rate_limit * dt)
            before = self.busy
            self.waiting, self.busy, started = _serve(
                self.waiting, self.busy, admitted, self.slots, self.hold_s, dt
            )
            finished = max(0.0, before + started - self.busy)
            rejected = arrived - admitted
            if self.waiting > self.line:
                rejected += self.waiting - self.line
                self.waiting = self.line
            self.turned_away = min(1.0, rejected / arrived) if arrived > 0 else 0.0
        else:
            started = finished = 0.0
            rejected = arrived + self.waiting + self.busy
            self.waiting = self.busy = 0.0
        self.succeeded += finished * self.ok
        self.failed += finished * (1 - self.ok) + rejected
        for link in self.links:
            link.arriving = started * link.volume
        latency = self.wait_s + self.hold_s
        errors = 1 - (1 - self.turned_away) * self.ok
        return ServiceTick(
            arrived / dt,
            finished / dt,
            latency * 1000,
            errors,
            self.busy,
            self.waiting,
            min(1.0, self.busy / self.slots) if self.slots > 0 else 0.0,
            health(errors, latency / self.normal_s, self.wait_s / self.hold_s)
            if self.slots > 0
            else "down",
            self.own_s * 1000,
            1 - self.works,
            self.hit_ratio,
            self.slots,
        )


class _Link:
    """Calls from one service to another: connections, timeout, retries, circuit breaker."""

    STATE = (
        *("pool_waiting", "pool_busy", "pool_refused", "retry_share"),
        *("answering", "silent", "resting"),
        *("breaker_state", "breaker_left_s", "failures_seen"),
        *("entered", "succeeded", "failed"),
    )

    def __init__(self, key: str, node: _Node) -> None:
        self.key = key
        self.node = node
        self.cache: _Link | None = None
        self.arriving = 0.0
        self.pool_waiting = self.pool_busy = 0.0
        self.pool_refused = 0.0  # share of attempts that gave up waiting for a connection
        self.retry_share = 1.0  # share of wanted retries the budget allowed in the last tick
        # Open calls by the number of attempts already made:
        self.answering: list[float] = []  # the answer, good or bad, will come in time
        self.silent: list[float] = []  # no answer will come in time, the caller still waits
        self.resting: list[float] = []  # the attempt failed, the caller backs off
        self.breaker_state: BreakerState = "closed"
        self.breaker_left_s = self.failures_seen = 0.0
        self.entered = self.succeeded = self.failed = 0.0
        self.call_ok = 1.0
        self.call_s = 0.0

    def configure(self, spec: Edge, replicas: int, faults: list[Fault]) -> None:
        self.critical = spec.critical
        self.calls = spec.calls
        self.fallback_calls = spec.fallback_calls
        self.timeout_s = spec.timeout_ms / 1000
        self.pool_timeout_s = spec.pool_timeout_ms / 1000
        self.network_s = spec.network_ms / 1000
        self.budget = spec.retry_budget
        self.breaker = spec.breaker
        if spec.breaker is None:
            self.breaker_state = "closed"
            self.breaker_left_s = self.failures_seen = 0.0
        self.pool = None if spec.pool is None else float(spec.pool * replicas)
        arrives = 1.0
        for fault in faults:
            if fault.kind == "packet_loss":
                arrives *= 1 - fault.magnitude
            elif fault.kind == "latency":
                self.network_s += fault.magnitude / 1000
            elif fault.kind == "pool" and self.pool is not None:
                self.pool *= 1 - fault.magnitude
        self.lost = 1 - arrives
        self.backoffs_s = [
            spec.backoff_ms / 1000 * spec.backoff_multiplier**k for k in range(spec.attempts - 1)
        ]
        for stock in (self.answering, self.silent, self.resting):
            stock += [0.0] * (spec.attempts - len(stock))

    @property
    def open(self) -> float:
        return sum(self.answering) + sum(self.silent) + sum(self.resting)

    def look(self) -> None:
        """What one attempt, and one call with all its retries, costs and achieves right now."""
        node = self.node
        self.late, in_time_s = _late(node.wait_s, self.network_s + node.hold_s, self.timeout_s)
        refused = node.turned_away
        answered_s = in_time_s + self.late * self.timeout_s
        refused_s = min(self.network_s, self.timeout_s)
        self.connected_s = self.lost * self.timeout_s + (1 - self.lost) * (
            refused * refused_s + (1 - refused) * answered_s
        )
        pool_wait_s = 0.0
        if self.pool is not None:
            if self.pool > 0:
                pool_wait_s = self.pool_waiting * self.connected_s / self.pool
            else:
                self.pool_refused = 1.0
        through = 1 - self.pool_refused
        reached = (1 - self.lost / 2) * (1 - refused)
        useful = (1 - self.lost) * (1 - refused) * (1 - self.late)
        self.wasted = reached - useful  # accepted by the callee, but nobody will get the answer
        answered = through * useful
        ok = answered * node.ok
        attempt_s = self.pool_refused * self.pool_timeout_s + through * (
            pool_wait_s + self.connected_s
        )
        self.answered = answered
        self.ok = ok
        self.attempt_s = attempt_s
        self.answer_s = pool_wait_s + in_time_s / (1 - self.late) if self.late < 1 else 0.0
        self.silent_s = 0.0
        if answered < 1 - EPSILON:
            self.silent_s = max(0.0, attempt_s - answered * self.answer_s) / (1 - answered)

        self.let_through = 1.0
        if self.breaker_state == "open":
            self.let_through = 0.0
        elif self.breaker_state == "half_open" and self.breaker is not None:
            self.let_through = self.breaker.probe_ratio
        tried = self.let_through
        call_ok = tried * ok
        call_s = tried * attempt_s
        for backoff_s in self.backoffs_s:
            again = tried * (1 - ok) * self.retry_share
            tried = again * self.let_through
            call_ok += tried * ok
            call_s += again * backoff_s + tried * attempt_s
        self.call_ok = min(1.0, call_ok)
        self.call_s = call_s

    def step(self, dt: float) -> EdgeTick:
        calls = self.arriving
        self.arriving = 0.0
        attempts, retries = self._account(calls, dt)
        connected = attempts
        if self.pool is not None:
            connected = self._connect(attempts, dt)
        # Half of the lost packets are requests, half are answers to work already done.
        self.node.arriving += connected * (1 - self.lost / 2)
        if self.breaker is not None:
            self._judge(attempts, dt)
        return EdgeTick(
            calls / dt,
            attempts / dt,
            retries / dt,
            self.attempt_s * 1000,
            self.late,
            1 - self.ok,
            1 - self.call_ok,
            connected * self.wasted / dt,
            self.open,
            self.pool_busy,
            self.pool_waiting,
            self.pool or 0.0,
            self.breaker_state if self.breaker is not None else "none",
            self.lost,
            self.network_s * 1000,
        )

    def _account(self, calls: float, dt: float) -> tuple[float, float]:
        """Follow every call to its end. A failed attempt comes back as load after its backoff.

        Whether an answer is good is decided when it arrives. If the callee crashes, every call
        still waiting for it fails at once.
        """
        self.entered += calls
        budget = None if self.budget is None else self.budget * calls
        attempts = allowed = wanted = 0.0
        trying = calls
        for k, resting in enumerate(self.resting):
            answering, silent = self.answering[k], self.silent[k]
            if trying == answering == silent == resting == 0:
                continue
            tried = trying * self.let_through
            self.failed += trying - tried
            attempts += tried
            answered = tried * self.answered
            if self.node.slots > 0:
                self.answering[k], answers = _drain(answering, answered, self.answer_s, dt)
            else:
                self.answering[k], answers = 0.0, answering + answered
            self.silent[k], broken = _drain(silent, tried - answered, self.silent_s, dt)
            good = answers * self.node.ok
            self.succeeded += good
            broken += answers - good
            if k < len(self.backoffs_s):
                self.resting[k], ready = _drain(resting, broken, self.backoffs_s[k], dt)
                wanted += ready
                trying = ready if budget is None else min(ready, budget - allowed)
                allowed += trying
            else:
                self.resting[k], ready = 0.0, resting + broken
                trying = 0.0
            self.failed += ready - trying
        self.retry_share = allowed / wanted if wanted > 0 else 1.0
        return attempts, attempts - calls * self.let_through

    def _connect(self, attempts: float, dt: float) -> float:
        """Attempts that get a pooled connection. It stays taken until the attempt ends."""
        wanted = attempts + self.pool_waiting
        connected = 0.0
        patience = 0.0  # longest line in which the last one still gets a connection in time
        if self.pool:
            self.pool_waiting, self.pool_busy, connected = _serve(
                self.pool_waiting, self.pool_busy, attempts, self.pool, self.connected_s, dt
            )
            patience = self.pool * self.pool_timeout_s / self.connected_s
        else:
            self.pool_waiting, self.pool_busy = wanted, 0.0
        gave_up = max(0.0, self.pool_waiting - patience)
        self.pool_waiting -= gave_up
        self.pool_refused = min(1.0, gave_up / attempts) if attempts > 0 else 0.0
        return connected

    def _judge(self, attempts: float, dt: float) -> None:
        """Closed -> open on failures -> half open after a pause -> closed if the probes work."""
        rule = self.breaker
        if self.breaker_state == "closed":
            blend = 1 - exp(-dt / rule.window_s)
            self.failures_seen += (1 - self.ok - self.failures_seen) * blend
            enough = attempts / dt * rule.window_s >= rule.min_calls
            if enough and self.failures_seen >= rule.failure_threshold:
                self.breaker_state, self.breaker_left_s = "open", rule.open_s
            return
        self.breaker_left_s -= dt
        if self.breaker_state == "half_open":
            self.failures_seen += (1 - self.ok) * dt / rule.half_open_s
        if self.breaker_left_s > EPSILON:
            return
        if self.breaker_state == "open":
            self.breaker_state, self.breaker_left_s = "half_open", rule.half_open_s
            self.failures_seen = 0.0
        elif self.failures_seen >= rule.failure_threshold:
            self.breaker_state, self.breaker_left_s = "open", rule.open_s
        else:
            self.breaker_state, self.failures_seen = "closed", 0.0


@dataclass(frozen=True)
class Snapshot:
    """Everything needed to go on from one moment. It shares nothing that can still change."""

    scenario: Scenario
    tick: int
    state: dict[str, tuple[Any, ...]]
    history: dict[str, tuple[Any, ...]]

    @property
    def time_s(self) -> float:
        return self.tick * self.scenario.tick_ms / 1000


class Simulation:
    def __init__(self, scenario: Scenario) -> None:
        # Settings hold plain dicts. Everything that comes in or goes out is a copy of its own.
        self.scenario = scenario.model_copy(deep=True)
        self._dt = scenario.tick_ms / 1000
        self._tick = 0
        config = scenario.config
        self._nodes = {name: _Node(name) for name in config.call_order()}
        self._links = {e.key: _Link(e.key, self._nodes[e.callee]) for e in config.edges}
        for edge in config.edges:
            link = self._links[edge.key]
            if edge.caller == USERS:
                self._users = link
            else:
                self._nodes[edge.caller].links.append(link)
            if edge.fallback_for:
                link.cache = self._links[f"{edge.caller}->{edge.fallback_for}"]
        self._upward = list(reversed(self._nodes.values()))
        self._history: dict[str, list[Any]] = {
            key: [] for key in (USERS, *self._nodes, *self._links)
        }
        self._changes = {self._first_tick(time_s) for time_s in scenario.change_times()}

        self._configure(config, ())
        self._look()
        for node in self._nodes.values():
            node.normal_s = node.hold_s
        self._normal_s = self._users.call_s

    @classmethod
    def resume(
        cls,
        snapshot: Snapshot,
        mitigations: Sequence[Mitigation] = (),
        duration_s: float | None = None,
    ) -> "Simulation":
        """An independent copy that goes on from the snapshot, optionally with extra changes."""
        if any(m.at_s < snapshot.time_s - EPSILON for m in mitigations):
            raise ValueError("a mitigation cannot start before the snapshot")
        old = snapshot.scenario
        scenario = Scenario(
            config=old.config,
            faults=old.faults,
            mitigations=(*old.mitigations, *mitigations),
            duration_s=duration_s or old.duration_s,
            tick_ms=old.tick_ms,
        )
        sim = cls(scenario)
        sim._tick = snapshot.tick
        sim._apply(max(0.0, (snapshot.tick - 1) * sim._dt))
        for key, part in sim._parts():
            for name, value in zip(part.STATE, snapshot.state[key], strict=True):
                setattr(part, name, list(value) if isinstance(value, tuple) else value)
        sim._history = {key: list(rows) for key, rows in snapshot.history.items()}
        return sim

    @property
    def time_s(self) -> float:
        return self._tick * self._dt

    def run(self, until_s: float | None = None) -> "Simulation":
        """Advance to until_s, or to the end of the scenario."""
        until_s = self.scenario.duration_s if until_s is None else until_s
        if until_s > self.scenario.duration_s + EPSILON:
            raise ValueError("cannot run past the end of the scenario")
        dt = self._dt
        users, history = self._users, self._history
        for tick in range(self._tick, self._first_tick(until_s)):
            if tick in self._changes:
                self._apply(tick * dt)
            self._look()
            users.arriving = self._rps * dt
            won, lost = users.succeeded, users.failed
            history[users.key].append(users.step(dt))
            for node in self._nodes.values():
                history[node.name].append(node.step(dt))
                for link in node.links:
                    history[link.key].append(link.step(dt))
            history[USERS].append(
                UserTick(
                    self._rps,
                    (users.succeeded - won) / dt,
                    (users.failed - lost) / dt,
                    users.call_s * 1000,
                    users.open,
                )
            )
            self._tick = tick + 1
        return self

    def snapshot(self) -> Snapshot:
        state = {}
        for key, part in self._parts():
            values = [getattr(part, name) for name in part.STATE]
            state[key] = tuple(tuple(v) if isinstance(v, list) else v for v in values)
        history = {key: tuple(rows) for key, rows in self._history.items()}
        return Snapshot(self.scenario.model_copy(deep=True), self._tick, state, history)

    def result(self) -> Result:
        users = self._users
        scenario = self.scenario.model_copy(deep=True)
        return Result(
            scenario=scenario,
            times_s=[round(i * self._dt, 6) for i in range(self._tick)],
            users=list(self._history[USERS]),
            services={name: list(self._history[name]) for name in self._nodes},
            edges={key: list(self._history[key]) for key in self._links},
            events=self._events(scenario.model_copy(deep=True)),
            normal_latency_ms=self._normal_s * 1000,
            user_ledger=Ledger(users.entered, users.succeeded, users.failed, users.open),
            service_ledgers={
                name: Ledger(n.entered, n.succeeded, n.failed, n.waiting + n.busy)
                for name, n in self._nodes.items()
            },
        )

    def _first_tick(self, time_s: float) -> int:
        return ceil(time_s / self._dt - 1e-6)

    def _parts(self) -> list[tuple[str, _Node | _Link]]:
        return [*self._nodes.items(), *self._links.items()]

    def _look(self) -> None:
        for node in self._upward:
            node.look()
        self._users.look()

    def _apply(self, time_s: float) -> None:
        time_s += 1e-6 * self._dt
        active = tuple(f for f in self.scenario.faults if f.start_s <= time_s < f.end_s)
        self._configure(self.scenario.config_at(time_s), active)

    def _configure(self, config: SystemConfig, faults: Sequence[Fault]) -> None:
        self._rps = config.rps
        for fault in faults:
            if fault.kind == "traffic":
                self._rps *= fault.magnitude
        replicas = {service.name: service.replicas for service in config.services}
        for service in config.services:
            hits = [f for f in faults if f.target == service.name]
            self._nodes[service.name].configure(service, hits)
        for edge in config.edges:
            # Packet loss at a service hits every call to it.
            hits = [
                f
                for f in faults
                if f.target == edge.key or (f.kind == "packet_loss" and f.target == edge.callee)
            ]
            self._links[edge.key].configure(edge, replicas.get(edge.caller, 1), hits)

    def _events(self, scenario: Scenario) -> list[Event]:
        events = [Event(m.at_s, m.kind, m.target, m.changes) for m in scenario.mitigations]
        for fault in scenario.faults:
            if fault.kind == "deploy":
                events.append(Event(fault.start_s, "deploy", fault.target, fault.changes))
                events.append(Event(fault.end_s, "rollback", fault.target, {}))
        return sorted((e for e in events if e.time_s < self.time_s), key=lambda e: e.time_s)


def simulate(scenario: Scenario) -> Result:
    return Simulation(scenario).run().result()
