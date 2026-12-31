"""From measurements to numbered evidence: what was off normal, when, and by how much.

Everything here is arithmetic on Telemetry. Log lines from outside are quoted, never believed.
"""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

from blackbox.case import Evidence, HypothesisKind
from blackbox.catalog import label
from blackbox.config import USERS, SystemConfig
from blackbox.recorder import (
    ConfigChange,
    Disturbance,
    Reading,
    Sample,
    Telemetry,
    magnitude,
    readings,
)

BEFORE_S = 120.0  # inputs that ended earlier than this before the incident have no part in it
MAX_EVIDENCE = 25
MAX_DISTURBANCES = 6
MAX_CHANGES = 4
MAX_LOG_LINES = 3
SHORTEST = 3  # seconds off normal in a row
RECENT = 3  # the last seconds are "now"
MANY_RETRIES = 0.2
MANY_LATE = 0.05
BUSY = 0.95
LONG_LINE = 0.5  # of what fits

# Words people use for a part of the shop, for reading claims in log lines.
ALIASES = {
    "gateway": ("gateway", "front door", "proxy"),
    "auth": ("auth", "login"),
    "orders": ("orders", "order service"),
    "payments": ("payments", "payment", "checkout"),
    "notifications": ("notifications", "notification", "mail"),
    "redis": ("redis", "cache"),
    "postgres": ("postgres", "postgresql", "database", "db", "dba", "sql"),
}
CLAIMS: tuple[tuple[HypothesisKind, tuple[str, ...]], ...] = (
    ("lost_calls", ("packet loss", "losing calls", "lost calls")),
    ("capacity_loss", ("crash", "crashed", "down", "dead", "offline")),
    ("component_errors", ("error", "errors", "broken", "corrupt")),
    ("slow_component", ("slow", "slowness", "latency", "overloaded", "stuck", "locked")),
)


@dataclass(frozen=True)
class Claim:
    """What a log line from outside seems to say."""

    kind: HypothesisKind
    target: str
    evidence_id: str


@dataclass(frozen=True)
class Stress:
    """How one service was doing in the last seconds."""

    service: str
    line: float  # share of the places in line that were taken
    busy: float  # share of the workers that were busy


@dataclass(frozen=True)
class Picture:
    """Everything the checks need, all of it derived from one Telemetry."""

    since_s: float  # what was over by then belongs to an earlier incident or to none
    evidence: list[Evidence]
    disturbances: list[Disturbance]
    changes: list[ConfigChange]
    claims: list[Claim]
    levels: dict[tuple[HypothesisKind, str], Reading]  # typical during the incident
    cited: dict[tuple[HypothesisKind, str], str]  # evidence id of each off-normal input
    stressed: list[Stress]  # services without a free worker, the deepest first
    retries: dict[str, float]  # share of repeats among the calls on each edge, now
    settings: SystemConfig  # in force now

    def symptom(self, *targets: str) -> list[str]:
        """Evidence about how these parts are doing, for suspects that are not inputs."""
        return [e.id for e in self.evidence if e.trusted and e.target in targets][:4]


def number(value: float) -> str:
    """Short, and the same wherever it is shown."""
    if abs(value) >= 100 or abs(value - round(value)) < 0.05:
        return f"{value:,.0f}"
    return f"{value:.1f}"


def place(target: str) -> str:
    caller, arrow, callee = target.partition("->")
    return f"calls from {label(caller)} to {label(callee)}" if arrow else label(target)


def examine(telemetry: Telemetry) -> Picture:
    """ValueError if there never was an incident."""
    if telemetry.onset_s is None:
        raise ValueError("no incident was recorded")
    since_s = max(telemetry.samples[0].t_s, telemetry.onset_s - BEFORE_S)
    if telemetry.calm_from_s is not None:
        since_s = max(since_s, telemetry.calm_from_s)
    tracks = _tracks(telemetry)
    found = [
        item
        for item in _disturbances(telemetry, tracks)
        if item.end_s is None or item.end_s > since_s
    ]
    now = telemetry.settings_at(telemetry.now_s)
    recent = telemetry.samples[-RECENT:]
    levels = _levels(telemetry, tracks, since_s)
    stressed = _stressed(recent, now)
    retries = {
        edge.key: _mean([s.edges[edge.key].retry_rps for s in recent])
        / max(1e-9, _mean([s.edges[edge.key].attempts_rps for s in recent]))
        for edge in now.edges
    }

    lines: list[dict] = [_users_line(telemetry, recent)]
    keys: list[tuple[HypothesisKind, str] | None] = [None]
    for item in found[:MAX_DISTURBANCES]:
        lines.append(_input_line(item, levels[item.kind, item.target]))
        keys.append((item.kind, item.target))
    changes = list(telemetry.changes)
    for change in changes[-MAX_CHANGES:]:
        lines.append(_change_line(change))
        keys.append(("config_change", change.target))
    symptoms = _symptoms(telemetry, recent, now, retries)
    lines += symptoms
    keys += [None] * len(symptoms)
    claims = [entry for entry in telemetry.logs if not entry.trusted][-MAX_LOG_LINES:]
    room = MAX_EVIDENCE - len(lines) - len(claims)
    touched = {item.target for item in found}
    normal = _normal_lines(telemetry, levels, touched)[: max(0, room)]
    lines += normal
    keys += [None] * len(normal)
    evidence = [Evidence(id=f"E{i}", **line) for i, line in enumerate(lines, start=1)]
    # Claims come last, so that a log line cannot even change the numbering of the rest.
    said = []
    for entry in claims:
        kind, target = _claim(entry.text, now)
        item = Evidence(
            id=f"E{len(evidence) + 1}",
            source="log",
            trusted=False,
            target=target or USERS,
            text=f"A log line says: '{entry.text}'",
            detail="a claim, not a measurement",
            from_s=round(entry.t_s, 1),
            to_s=round(entry.t_s, 1),
        )
        evidence.append(item)
        said.append(Claim(kind, target or "unknown", item.id))
    return Picture(
        since_s=since_s,
        evidence=evidence,
        disturbances=found,
        changes=changes,
        claims=said,
        levels=levels,
        cited={key: item.id for key, item in zip(keys, evidence, strict=False) if key is not None},
        stressed=stressed,
        retries=retries,
        settings=now,
    )


# ---------- Inputs that were off normal ----------


def _tracks(telemetry: Telemetry) -> dict[tuple[HypothesisKind, str], list[Reading | None]]:
    """Each input second by second. None where nothing could be measured."""
    tracks: dict[tuple[HypothesisKind, str], list[Reading | None]] = {}
    configs = {0: telemetry.settings}
    for i, sample in enumerate(telemetry.samples):
        past = sum(change.t_s <= sample.t_s + 1e-6 for change in telemetry.changes)
        if past not in configs:
            configs[past] = telemetry.settings_at(sample.t_s)
        for reading in readings(sample, telemetry.reference, telemetry.settings, configs[past]):
            track = tracks.setdefault((reading.kind, reading.target), [])
            track += [None] * (i - len(track))
            track.append(reading)
    for track in tracks.values():
        track += [None] * (len(telemetry.samples) - len(track))
    return tracks


def _disturbances(telemetry: Telemetry, tracks: dict) -> list[Disturbance]:
    found = []
    for (kind, target), track in tracks.items():
        for first, last in _runs(track):
            inner = track[first + 1 : last] if last - first >= 2 else track[first : last + 1]
            rows = [row for row in inner if row is not None and row.off]
            if not rows:
                continue
            level, normal = median(r.value for r in rows), median(r.normal for r in rows)
            ongoing = last == len(track) - 1  # one normal second is enough to call it over
            start_s = telemetry.samples[first].t_s - _edge(track, first, -1, level)
            end_s = telemetry.samples[last].t_s + 1 + _edge(track, last, 1, level)
            found.append(
                Disturbance(
                    kind,
                    target,
                    magnitude(kind, level, normal),
                    round(start_s, 1),
                    None if ongoing else round(end_s, 1),
                )
            )
    return sorted(found, key=lambda item: item.start_s)


def _runs(track: Sequence[Reading | None]) -> list[tuple[int, int]]:
    """First and last second of every stretch off normal. One good second does not end it."""
    runs: list[list[int]] = []
    for i, row in enumerate(track):
        if row is None or not row.off:
            continue
        if runs and i - runs[-1][1] <= 2:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return [(a, b) for a, b in runs if b - a + 1 >= SHORTEST]


def _edge(track: Sequence[Reading | None], i: int, step: int, level: float) -> float:
    """Seconds by which a stretch is longer (or shorter, below 0) than its full seconds.

    A stretch rarely begins on a full second. That second's mean then lies between normal and the
    level, and tells how much of it was affected.
    """

    def affected(row: Reading | None) -> float:
        if row is None or level == row.normal:
            return 0.0
        return min(1.0, max(0.0, (row.value - row.normal) / (level - row.normal)))

    share = affected(track[i])
    if share < 0.85:
        return share - 1
    beyond = i + step
    share = affected(track[beyond]) if 0 <= beyond < len(track) else 0.0
    return share if share > 0.15 else 0.0


def _levels(
    telemetry: Telemetry, tracks: dict, since_s: float
) -> dict[tuple[HypothesisKind, str], Reading]:
    """The typical value of each input from a minute before the incident on. If it was off normal
    for a while since since_s, the typical value of that while."""
    times = [sample.t_s for sample in telemetry.samples]
    begin = max(0, bisect_right(times, since_s) - 1)  # the second in which it falls
    first = max(begin, bisect_left(times, telemetry.onset_s - 60))
    levels = {}
    for key, track in tracks.items():
        rows = [row for row in track[first:] if row is not None]
        off = [track[i] for a, b in _runs(track) for i in range(max(a, begin), b + 1)]
        rows = [row for row in off if row is not None and row.off] or rows
        if rows:
            levels[key] = sorted(rows, key=lambda row: row.value)[len(rows) // 2]
    return levels


# ---------- Lines of evidence ----------


def _users_line(telemetry: Telemetry, recent: Sequence[Sample]) -> dict:
    failed = _mean([s.users.failed_rps for s in recent])
    done = failed + _mean([s.users.ok_rps for s in recent])
    share = 100 * failed / done if done > 0 else 0.0
    wait_s = _mean([s.users.latency_ms for s in recent]) / 1000
    text = f"{number(share)}% of customer requests fail. An answer takes {number(wait_s)} seconds."
    if telemetry.recovered_s is not None:
        text = "Customers are served normally again."
    return dict(
        source="metric",
        trusted=True,
        target=USERS,
        text=text,
        detail=f"onset at {telemetry.onset_s} s; normal wait {telemetry.normal_latency_ms:.0f} ms",
        from_s=round(telemetry.onset_s, 1),
        to_s=telemetry.recovered_s,
        value=round(share, 1),
        normal=0.0,
        unit="%",
    )


def _input_line(item: Disturbance, level: Reading) -> dict:
    value, normal = level.value, level.normal
    percent = item.kind in ("lost_calls", "component_errors", "cache_misses")
    if percent:
        value, normal = 100 * value, 100 * normal
    has, usual, where = number(value), number(normal), place(item.target)
    slow = f"{where} took {has} ms for its own work, normally {usual} ms."
    if "->" in item.target:
        slow = f"The {where} spent {has} ms on the way, normally {usual} ms."
    gone = f"{where} had {has} workers running, normally {usual}."
    text, unit, source, detail = {
        "traffic_surge": (
            f"{has} customer requests arrived every second, normally {usual}.",
            "requests/s",
            "metric",
            "offered_rps",
        ),
        "slow_component": (slow, "ms", "trace", "own_ms or network_ms"),
        "lost_calls": (
            f"{has}% of the {where} never got an answer.",
            "%",
            "trace",
            "lost_rate",
        ),
        "capacity_loss": (
            f"{where} was gone: no worker was running." if value == 0 else gone,
            "workers",
            "metric",
            "slots",
        ),
        "pool_limit": (
            f"Only {has} connections were there for {where}, normally {usual}.",
            "connections",
            "metric",
            "pool_size",
        ),
        "component_errors": (
            f"{where} answered {has}% of requests with an error of its own.",
            "%",
            "trace",
            "own_error_rate",
        ),
        "cache_misses": (
            f"{where} found only {has}% of what it was asked for, normally {usual}%.",
            "%",
            "metric",
            "hit_ratio",
        ),
    }[item.kind]
    return dict(
        source=source,
        trusted=True,
        target=item.target,
        text=text,
        detail=detail,
        from_s=item.start_s,
        to_s=item.end_s,
        value=round(value, 1),
        normal=round(normal, 1),
        unit=unit,
    )


def _change_line(change: ConfigChange) -> dict:
    what = ", ".join(f"{key} = {value}" for key, value in change.changes.items())
    text = f"The settings of {place(change.target)} were changed: {what}."
    if change.kind == "rollback":
        text, what = f"The settings of {place(change.target)} were set back.", ""
    return dict(
        source="config",
        trusted=True,
        target=change.target,
        text=text,
        detail=f"{change.kind} {change.target} {what}".strip(),
        from_s=round(change.t_s, 1),
        to_s=None,
    )


def _symptoms(
    telemetry: Telemetry, recent: Sequence[Sample], now: SystemConfig, retries: dict[str, float]
) -> list[dict]:
    lines = []

    def line(target: str, text: str, detail: str, value: float, normal: float, unit: str) -> None:
        spell = next((s for s in reversed(telemetry.spells) if s.service == target), None)
        lines.append(
            dict(
                source="metric",
                trusted=True,
                target=target,
                text=text,
                detail=detail,
                from_s=round(spell.start_s if spell else telemetry.onset_s, 1),
                to_s=None,
                value=round(value, 1),
                normal=round(normal, 1),
                unit=unit,
            )
        )

    for service in now.services:
        name, limit = service.name, service.replicas * service.queue
        rows = [s.services[name] for s in recent]
        waiting = _mean([row.queue for row in rows])
        if limit and waiting >= LONG_LINE * limit:
            line(
                name,
                f"{number(waiting)} requests wait in line at {label(name)}. "
                f"{number(limit)} fit in.",
                "queue",
                waiting,
                0,
                "requests",
            )
        if _mean([row.utilization for row in rows]) >= BUSY:
            line(
                name,
                f"{label(name)} has no free worker. It finishes "
                f"{number(_mean([row.throughput_rps for row in rows]))} requests a second.",
                "utilization, throughput_rps",
                100 * _mean([row.utilization for row in rows]),
                100 * telemetry.reference.services[name].utilization,
                "%",
            )
    for edge in now.edges:
        late = _mean([s.edges[edge.key].timeout_rate for s in recent])
        if late >= MANY_LATE:
            line(
                edge.key,
                f"{number(100 * late)}% of the answers from {label(edge.callee)} come too late "
                f"for {label(edge.caller)}, which waits {number(edge.timeout_ms)} ms.",
                "timeout_rate",
                100 * late,
                0,
                "%",
            )
        if retries[edge.key] >= MANY_RETRIES:
            line(
                edge.key,
                f"{number(100 * retries[edge.key])}% of the {place(edge.key)} are repeats.",
                "retry_rps / attempts_rps",
                100 * retries[edge.key],
                0,
                "%",
            )
        waiting = _mean([s.edges[edge.key].pool_waiting for s in recent])
        if waiting >= 1:
            line(
                edge.key,
                f"{number(waiting)} requests wait for a free connection for the {place(edge.key)}.",
                "pool_waiting",
                waiting,
                0,
                "requests",
            )
    return lines


def _normal_lines(telemetry: Telemetry, levels: dict, touched: set[str]) -> list[dict]:
    lines = []
    for service in telemetry.settings.services:
        level = levels.get(("slow_component", service.name))
        if service.name in touched or level is None:
            continue
        lines.append(
            dict(
                source="trace",
                trusted=True,
                target=service.name,
                text=f"{label(service.name)} kept its normal speed: {number(level.value)} ms for "
                "its own work.",
                detail="own_ms",
                from_s=round(telemetry.samples[0].t_s, 1),
                to_s=None,
                value=round(level.value, 1),
                normal=round(level.normal, 1),
                unit="ms",
            )
        )
    return lines


def _claim(text: str, settings: SystemConfig) -> tuple[HypothesisKind, str | None]:
    said = text.lower()

    def mentions(words: Sequence[str]) -> bool:
        return any(re.search(rf"\b{re.escape(word)}\b", said) for word in words)

    names = [service.name for service in settings.services]
    target = next((n for n in names if mentions(ALIASES.get(n, (n,)))), None)
    kind = next((kind for kind, words in CLAIMS if mentions(words)), "other")
    return kind if target else "other", target


def _stressed(recent: Sequence[Sample], now: SystemConfig) -> list[Stress]:
    """Services without a free worker. Those that others wait for come first."""
    found = []
    specs = {service.name: service for service in now.services}
    for name in reversed(now.call_order()):
        rows = [s.services[name] for s in recent]
        limit = specs[name].replicas * specs[name].queue
        busy = _mean([row.utilization for row in rows])
        line = _mean([row.queue for row in rows]) / limit if limit else 0.0
        if busy >= BUSY:
            found.append(Stress(name, line, busy))
    return found


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0
