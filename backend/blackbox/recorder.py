"""The flight recorder: what was measured, second by second, and when customers began to suffer.

It is fed the rows that every monitoring system has, and never a word about faults. Memory is
bounded. `telemetry()` hands out a frozen copy, which is all an investigator gets to see.
"""

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Literal, NamedTuple

from blackbox.case import HypothesisKind
from blackbox.catalog import label
from blackbox.config import USERS, SystemConfig
from blackbox.metrics import (
    UNHEALTHY_FAILURES,
    UNHEALTHY_SLOWDOWN,
    EdgeTick,
    ServiceTick,
    Status,
    UserTick,
)

KEEP_S = 600
REFERENCE_S = 20  # this many healthy seconds say what is normal
OPEN_S = 5.0  # customers suffer this long in a row: an incident
CLOSE_S = 10.0  # they are fine this long in a row: it is over
SERVED_S = 1.0  # that is enough if something new begins then: it is another incident
OFF_S = 3  # an input counts as off normal after this many seconds in a row
SETTLED_S = 5  # inputs normal for this long: a good moment to investigate
WAIT_S = 60.0  # investigate at the latest this long after an incident opened
MAX_LOGS = 200
MAX_CHANGES = 50
MAX_SPELLS = 100
MAX_LOG_LENGTH = 300

# An input is off normal beyond these limits.
MORE_TRAFFIC = 1.15
SLOWER = 0.25
SLOWER_MS = 2.0
FAILING = 0.01
FEWER = 0.85
SAME_SIZE = 1.15  # sizes within this factor count as the same


class UserSample(NamedTuple):
    offered_rps: float
    ok_rps: float
    failed_rps: float
    latency_ms: float


class ServiceSample(NamedTuple):
    """None: nothing was answered, so nothing could be measured."""

    arrival_rps: float
    throughput_rps: float
    error_rate: float
    queue: float
    utilization: float
    slots: float
    own_ms: float | None
    own_error_rate: float | None
    hit_ratio: float | None


class EdgeSample(NamedTuple):
    attempts_rps: float
    retry_rps: float
    timeout_rate: float
    pool_size: float
    pool_waiting: float
    lost_rate: float | None
    network_ms: float | None


@dataclass(frozen=True)
class Sample:
    """Means over one second, from t_s on."""

    t_s: float
    users: UserSample
    services: Mapping[str, ServiceSample]
    edges: Mapping[str, EdgeSample]


@dataclass(frozen=True)
class ConfigChange:
    """A setting changed on purpose: a deployment, a fix or a rollback, as in a deploy log."""

    t_s: float
    kind: str
    target: str
    changes: Mapping[str, Any]


@dataclass(frozen=True)
class LogLine:
    """`trusted`: written by our own monitoring from measurements. All other text is a claim."""

    t_s: float
    text: str
    trusted: bool


@dataclass(frozen=True)
class Spell:
    """A service was not healthy for at least 5 seconds."""

    service: str
    start_s: float
    end_s: float | None


@dataclass(frozen=True)
class Disturbance:
    """An input as it was measured: off normal by this much, from start_s to end_s."""

    kind: HypothesisKind
    target: str
    magnitude: float
    start_s: float
    end_s: float | None  # None: still so


class Reading(NamedTuple):
    """One input of the shop in one second, next to what would be normal."""

    kind: HypothesisKind
    target: str
    value: float
    normal: float
    off: bool


@dataclass(frozen=True)
class Telemetry:
    run_id: str
    now_s: float
    onset_s: float | None  # of the incident that is open, or was open last
    recovered_s: float | None
    normal_latency_ms: float
    reference: Sample
    settings: SystemConfig  # as documented when the recording began
    changes: tuple[ConfigChange, ...]
    samples: tuple[Sample, ...]
    spells: tuple[Spell, ...]
    logs: tuple[LogLine, ...]
    calm_from_s: float | None = None  # when the incident before this one ended, if there was one

    def settings_at(self, time_s: float) -> SystemConfig:
        return settings_at(self.settings, self.changes, time_s)


def settings_at(base: SystemConfig, changes: Iterable[ConfigChange], time_s: float) -> SystemConfig:
    config = base
    for change in changes:
        if change.t_s <= time_s + 1e-6:
            config = config.changed(change.target, dict(change.changes))
    return config


def readings(
    sample: Sample, reference: Sample, base: SystemConfig, now: SystemConfig
) -> list[Reading]:
    """Every input next to its normal value. A changed setting changes what is normal, so a
    deployment is not counted a second time as a slow or a small service."""
    found = []

    def note(kind: HypothesisKind, target: str, value, normal, off: bool) -> None:
        found.append(Reading(kind, target, value, normal, off))

    def slower(kind: HypothesisKind, target: str, value, normal) -> None:
        if value is not None and normal is not None:
            note(kind, target, value, normal, value > normal + max(SLOWER_MS, SLOWER * normal))

    def failing(kind: HypothesisKind, target: str, value, normal) -> None:
        if value is not None and normal is not None:
            note(kind, target, value, normal, value > normal + FAILING)

    def fewer(kind: HypothesisKind, target: str, value, normal) -> None:
        if value is not None and normal:
            note(kind, target, value, normal, value < FEWER * normal)

    offered, usual = sample.users.offered_rps, reference.users.offered_rps
    note("traffic_surge", USERS, offered, usual, offered > MORE_TRAFFIC * usual)
    caches = {edge.fallback_for for edge in base.edges}
    for old, new in zip(base.services, now.services, strict=True):
        row, usual_row = sample.services[old.name], reference.services[old.name]
        slots = new.replicas * new.workers / (old.replicas * old.workers)
        fewer("capacity_loss", old.name, row.slots, usual_row.slots * slots)
        if usual_row.own_ms is not None:
            usual_ms = usual_row.own_ms + new.latency_ms - old.latency_ms
            slower("slow_component", old.name, row.own_ms, usual_ms)
        if usual_row.own_error_rate is not None:
            usual_rate = usual_row.own_error_rate + new.error_rate - old.error_rate
            failing("component_errors", old.name, row.own_error_rate, usual_rate)
        if old.name in caches and usual_row.hit_ratio is not None and old.hit_ratio > 0:
            usual_hits = usual_row.hit_ratio * new.hit_ratio / old.hit_ratio
            fewer("cache_misses", old.name, row.hit_ratio, usual_hits)
    replicas = {service.name: service.replicas for service in now.services}
    was = {service.name: service.replicas for service in base.services}
    for old, new in zip(base.edges, now.edges, strict=True):
        row, usual_row = sample.edges[old.key], reference.edges[old.key]
        failing("lost_calls", old.key, row.lost_rate, usual_row.lost_rate)
        if usual_row.network_ms is not None:
            usual_ms = usual_row.network_ms + new.network_ms - old.network_ms
            slower("slow_component", old.key, row.network_ms, usual_ms)
        if old.pool and new.pool:
            size = new.pool * replicas[old.caller] / (old.pool * was[old.caller])
            fewer("pool_limit", old.key, row.pool_size, usual_row.pool_size * size)
    return found


def as_measured(telemetry: Telemetry) -> SystemConfig:
    """The documented settings, corrected by what was measured while the shop was healthy.

    Documents are never quite right. What cannot be measured from outside, such as timeouts, stays
    as documented.
    """
    usual, config = telemetry.reference, telemetry.settings
    for service in config.services:
        row = usual.services[service.name]
        changes: dict[str, Any] = {"workers": max(1, round(row.slots / service.replicas))}
        if row.own_ms:
            changes["latency_ms"] = round(row.own_ms, 3)
        if row.hit_ratio is not None and service.hit_ratio < 1:
            changes["hit_ratio"] = round(row.hit_ratio, 4)
        config = config.changed(service.name, changes)
    replicas = {service.name: service.replicas for service in config.services}
    for edge in config.edges:
        link = usual.edges[edge.key]
        changes = {"network_ms": round(link.network_ms, 3)} if link.network_ms else {}
        if edge.pool:
            changes["pool"] = max(1, round(link.pool_size / replicas[edge.caller]))
        config = config.changed(edge.key, changes)
    return config.model_copy(update={"rps": round(usual.users.offered_rps, 3)})


def off_now(telemetry: Telemetry, seconds_ago: int = 0) -> list[Reading]:
    """Inputs that were off normal in each of the last seconds."""
    samples = telemetry.samples[: len(telemetry.samples) - seconds_ago]
    return _off(samples[-OFF_S:], telemetry.reference, telemetry.settings, telemetry.changes)


def conditions(telemetry: Telemetry, seconds_ago: int = 0) -> list[str]:
    """What the tests of a case depend on: inputs that are off normal, each with its size, and
    settings that were changed. `same_conditions` says whether two such lists mean the same.

    `seconds_ago` is only about the inputs. A changed setting counts at once.
    """
    off = off_now(telemetry, seconds_ago)
    return [
        *(f"{r.kind}:{r.target}:{magnitude(r.kind, r.value, r.normal):.3g}" for r in off),
        *(f"setting:{c.kind}:{c.target}:{c.t_s:.1f}" for c in telemetry.changes),
    ]


def same_conditions(one: Sequence[str], other: Sequence[str]) -> bool:
    """The same inputs, each of nearly the same size, and exactly the same changes."""

    def split(items: Sequence[str]) -> tuple[dict[str, float], list[str]]:
        settings = [item for item in items if item.startswith("setting:")]
        sizes = [item.rpartition(":") for item in items if item not in settings]
        return {name: float(size) for name, _, size in sizes}, settings

    (sizes, changes), (others, other_changes) = split(one), split(other)
    return (
        changes == other_changes
        and sizes.keys() == others.keys()
        and all(_same_size(size, others[name]) for name, size in sizes.items())
    )


def _same_size(one: float, other: float) -> bool:
    return max(one, other) <= SAME_SIZE * min(one, other)


def magnitude(kind: HypothesisKind, level: float, normal: float) -> float:
    """How far off normal, in the unit in which the replay takes it."""
    if kind == "traffic_surge":
        return level / normal
    if kind == "slow_component":
        return level - normal
    if kind in ("lost_calls", "component_errors"):
        return min(1.0, max(0.0, (level - normal) / (1 - normal))) if normal < 1 else 0.0
    return min(1.0, max(0.0, 1 - level / normal))


def _off(
    samples: Sequence[Sample],
    reference: Sample,
    base: SystemConfig,
    changes: Sequence[ConfigChange],
) -> list[Reading]:
    last: list[Reading] = []
    common: set[tuple[str, str]] | None = None
    for sample in samples:
        now = settings_at(base, changes, sample.t_s)
        last = [r for r in readings(sample, reference, base, now) if r.off]
        keys = {(r.kind, r.target) for r in last}
        common = keys if common is None else common & keys
    return [r for r in last if (r.kind, r.target) in (common or ())]


class Recorder:
    def __init__(self, settings: SystemConfig, run_id: str = "", tick_s: float = 0.1) -> None:
        """`settings` are the documented ones, which the shop is believed to run with."""
        self._settings = settings
        self._run_id = run_id
        self._tick_s = tick_s
        self._per_second = max(1, round(1 / tick_s))
        self._rows: list[tuple[float, UserTick, Mapping, Mapping]] = []
        self._samples: deque[Sample] = deque(maxlen=KEEP_S)
        self._healthy: list[Sample] = []
        self._reference: Sample | None = None
        self._changes: list[ConfigChange] = []
        self._logs: deque[LogLine] = deque(maxlen=MAX_LOGS)
        self._spells: deque[Spell] = deque(maxlen=MAX_SPELLS)
        self._sick: dict[str, tuple[float, int]] = {}  # since when, and for how many ticks
        self._full: set[str] = set()
        self._now_s = 0.0
        self._bad = self._good = 0
        self._bad_from_s = self._good_from_s = 0.0
        self._onset_s: float | None = None
        self._opened_s = 0.0
        self._recovered_s: float | None = None
        self._calm_from_s: float | None = None
        self._served_from_s: float | None = None  # customers were fine during the open incident
        self._settled = 0

    # ---------- What goes in ----------

    def add(
        self,
        t_s: float,
        users: UserTick,
        services: Mapping[str, ServiceTick],
        edges: Mapping[str, EdgeTick],
        changes: Sequence[ConfigChange] = (),
    ) -> Literal["opened", "recovered"] | None:
        """One tick of measurements that began at t_s, and the settings changed at that moment."""
        for change in changes:
            self._change(change)
        self._now_s = t_s + self._tick_s
        self._watch_services(t_s, services)
        news = self._watch_users(t_s, users)
        self._rows.append((t_s, users, services, edges))
        if len(self._rows) == self._per_second:
            self._sample()
        return news

    def add_log(self, t_s: float, text: str) -> None:
        """A line from outside, such as from a colleague or another system. Never trusted."""
        clean = " ".join(text.split())[:MAX_LOG_LENGTH]
        self._logs.append(LogLine(t_s, clean, trusted=False))

    # ---------- What comes out ----------

    @property
    def incident_open(self) -> bool:
        return self._onset_s is not None and self._recovered_s is None

    @property
    def should_start(self) -> bool:
        """Customers suffer, and either the inputs have settled or waiting longer is no use."""
        waited = self._now_s - self._opened_s >= WAIT_S
        return self.incident_open and (waited or self._settled >= SETTLED_S)

    def telemetry(self) -> Telemetry:
        """Nothing that is recorded later can change it. ValueError before the first second."""
        if self._reference is None:
            raise ValueError("nothing has been measured yet")
        return Telemetry(
            run_id=self._run_id,
            now_s=round(self._now_s, 3),
            onset_s=self._onset_s,
            recovered_s=self._recovered_s,
            normal_latency_ms=self._reference.users.latency_ms,
            reference=self._reference,
            settings=self._settings,
            changes=tuple(self._changes),
            samples=tuple(self._samples),
            spells=(
                *self._spells,
                *(
                    Spell(name, since_s, None)
                    for name, (since_s, ticks) in self._sick.items()
                    if ticks * self._tick_s >= OPEN_S - 1e-6
                ),
            ),
            logs=tuple(self._logs),
            calm_from_s=self._calm_from_s,
        )

    # ---------- Inside ----------

    def _change(self, change: ConfigChange) -> None:
        parts = {s.name: s for s in self._settings.services} | {
            e.key: e for e in self._settings.edges
        }
        # A rollback names no settings. It is kept as what it does: the documented ones again.
        settings = change.changes or parts[change.target].model_dump(
            exclude={"name", "caller", "callee"}
        )
        kept = replace(change, changes=MappingProxyType(deepcopy(dict(settings))))
        self._changes.append(kept)
        if len(self._changes) > MAX_CHANGES:
            self._merge_oldest()
        what = ", ".join(f"{key}={value}" for key, value in change.changes.items())
        self._log(change.t_s, f"{change.kind} at {change.target} {what}".strip())

    def _merge_oldest(self) -> None:
        """The oldest change that a later one follows up becomes part of it, so that memory stays
        bounded and no setting in force is forgotten. There are far fewer targets than changes."""
        for i, old in enumerate(self._changes):
            for j, new in enumerate(self._changes[i + 1 :], start=i + 1):
                if new.target == old.target:
                    both = MappingProxyType({**old.changes, **new.changes})
                    self._changes[j] = replace(new, changes=both)
                    del self._changes[i]
                    return

    def _log(self, t_s: float, text: str) -> None:
        self._logs.append(LogLine(round(t_s, 1), text, trusted=True))

    def _watch_services(self, t_s: float, services: Mapping[str, ServiceTick]) -> None:
        for name, row in services.items():
            status: Status = row.status
            since_s, ticks = self._sick.get(name, (t_s, 0))
            if status != "healthy":
                self._sick[name] = (since_s, ticks + 1)
                if ticks + 1 == round(OPEN_S / self._tick_s):
                    self._log(t_s, f"{label(name)} has not been healthy since {since_s:.1f} s")
            elif ticks:
                del self._sick[name]
                if ticks * self._tick_s >= OPEN_S - 1e-6:
                    self._spells.append(Spell(name, round(since_s, 3), round(t_s, 3)))
                    self._log(t_s, f"{label(name)} is healthy again")

    def _watch_users(self, t_s: float, users: UserTick) -> Literal["opened", "recovered"] | None:
        if self._reference is None:
            return None
        done = users.success_rps + users.failed_rps
        failing = done > 0 and users.failed_rps / done >= UNHEALTHY_FAILURES
        normal_ms = self._reference.users.latency_ms
        if failing or users.latency_ms >= UNHEALTHY_SLOWDOWN * normal_ms:
            self._bad_from_s = self._bad_from_s if self._bad else t_s
            self._bad, self._good = self._bad + 1, 0
        else:
            self._good_from_s = self._good_from_s if self._good else t_s
            self._bad, self._good = 0, self._good + 1
        served_s = t_s - self._good_from_s
        if self._bad == 1 and self.incident_open and served_s >= SERVED_S - self._tick_s / 2:
            self._served_from_s = self._good_from_s
        suffered = self._bad == round(OPEN_S / self._tick_s)
        if suffered and (not self.incident_open or self._is_another()):
            self._calm_from_s = self._served_from_s or self._recovered_s
            self._served_from_s = None
            self._onset_s, self._recovered_s = round(self._bad_from_s, 3), None
            self._opened_s = self._now_s
            self._log(t_s, "Customers are failed or kept waiting")
            return "opened"
        if self.incident_open and self._good * self._tick_s >= CLOSE_S - 1e-6:
            self._recovered_s = round(self._good_from_s, 3)
            self._served_from_s = None
            self._log(t_s, "Customers are served normally again")
            return "recovered"
        return None

    def _is_another(self) -> bool:
        """Customers were fine, and then something new began. If nothing did, it was only a pause,
        and this is still the same incident."""
        since_s = self._served_from_s
        if since_s is None:
            return False
        if any(change.t_s > since_s for change in self._changes):
            return True
        samples = list(self._samples)
        # The first whole second in which they were fine. After a shorter pause, the one before.
        whole = [s for s in samples if since_s <= s.t_s <= self._bad_from_s - 1]
        before = whole[:1] or [s for s in samples if s.t_s <= since_s][-1:]
        old, new = (
            {(r.kind, r.target): magnitude(r.kind, r.value, r.normal) for r in off}
            for off in (
                _off(rows, self._reference, self._settings, self._changes)
                for rows in (before, samples[-OFF_S:])
            )
        )
        return any(key not in old or not _same_size(size, old[key]) for key, size in new.items())

    def _sample(self) -> None:
        sample = _mean(self._rows)
        self._rows.clear()
        reference = self._reference or sample
        now = settings_at(self._settings, self._changes, sample.t_s)
        off = any(r.off for r in readings(sample, reference, self._settings, now))
        self._settled = 0 if off else self._settled + 1
        self._samples.append(sample)
        healthy = not off and not self._bad and not self._sick and not self._changes
        if healthy and len(self._healthy) < REFERENCE_S:
            self._healthy.append(sample)
            self._reference = _mean_of(self._healthy)
        self._watch_lines(sample, now)

    def _watch_lines(self, sample: Sample, now: SystemConfig) -> None:
        for service in now.services:
            limit = service.replicas * service.queue
            full = limit > 0 and sample.services[service.name].queue >= 0.95 * limit
            if full and service.name not in self._full:
                self._log(sample.t_s, f"The line at {label(service.name)} is full")
            (self._full.add if full else self._full.discard)(service.name)


def _average(values: Iterable[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return sum(known) / len(known) if known else None


def _mean(rows: Sequence[tuple[float, UserTick, Mapping, Mapping]]) -> Sample:
    size = len(rows)
    users = [row[1] for row in rows]
    services, edges = {}, {}
    for name in rows[0][2]:
        ticks: list[ServiceTick] = [row[2][name] for row in rows]
        answering = [tick for tick in ticks if tick.slots > 0]
        services[name] = ServiceSample(
            sum(t.arrival_rps for t in ticks) / size,
            sum(t.throughput_rps for t in ticks) / size,
            sum(t.error_rate for t in ticks) / size,
            sum(t.queue for t in ticks) / size,
            sum(t.utilization for t in ticks) / size,
            sum(t.slots for t in ticks) / size,
            _average(t.own_ms for t in answering),
            _average(t.own_error_rate for t in answering),
            _average(t.hit_ratio for t in answering),
        )
    for key in rows[0][3]:
        calls: list[EdgeTick] = [row[3][key] for row in rows]
        used = [call for call in calls if call.attempts_rps > 0]
        edges[key] = EdgeSample(
            sum(c.attempts_rps for c in calls) / size,
            sum(c.retry_rps for c in calls) / size,
            sum(c.timeout_rate for c in calls) / size,
            sum(c.pool_size for c in calls) / size,
            sum(c.pool_waiting for c in calls) / size,
            _average(c.lost_rate for c in used),
            _average(c.network_ms for c in used),
        )
    return Sample(
        round(rows[0][0], 3),
        UserSample(
            sum(u.offered_rps for u in users) / size,
            sum(u.success_rps for u in users) / size,
            sum(u.failed_rps for u in users) / size,
            sum(u.latency_ms for u in users) / size,
        ),
        MappingProxyType(services),
        MappingProxyType(edges),
    )


def _mean_of(samples: Sequence[Sample]) -> Sample:
    def mean(kind: type, rows: list) -> Any:
        return kind(*(_average(column) for column in zip(*rows, strict=True)))

    first = samples[0]
    return Sample(
        first.t_s,
        mean(UserSample, [s.users for s in samples]),
        MappingProxyType(
            {n: mean(ServiceSample, [s.services[n] for s in samples]) for n in first.services}
        ),
        MappingProxyType({k: mean(EdgeSample, [s.edges[k] for s in samples]) for k in first.edges}),
    )
