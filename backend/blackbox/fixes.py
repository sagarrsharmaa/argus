"""Which changes are tried on copies, what each one costs, and the one rule that ranks them.

The list comes from the settings and from where the shop is short of workers. It holds changes
that are known to fail as well, and it is the same whatever the suspects are.
"""

from collections.abc import Sequence
from math import ceil

from blackbox.case import Experiment, SettingChange
from blackbox.catalog import label
from blackbox.config import CircuitBreaker, Edge, Mitigation, SystemConfig
from blackbox.evidence import Picture, number

MACHINE_COST = 2
CLOSE_PCT = 2.0  # differences below this are not worth a more expensive change
MAX_IDEAS = 3  # from the AI
RULE = (
    "Of the fixes that keep customers served to the end of the same 120 seconds, take those "
    "within 2 points of the fewest failed requests, then the cheapest change, then the fewest "
    "failures."
)
RISKS = {
    "retry_policy": "A customer whose first try fails gets fewer or later second tries.",
    "circuit_breaker": "While the breaker is open, every request behind it fails at once.",
    "pool_size": "The database has to serve more connections at the same time.",
    "scale_out": "More machines cost money, and real ones need time to start.",
    "load_shedding": "In a rush, some customers are turned away at once instead of waiting.",
    "rollback": "Whatever the change was meant to improve is gone as well.",
}

Fix = tuple[SettingChange, ...]


def catalogue(picture: Picture) -> list[Fix]:
    """Single changes first, then pairs."""
    settings = picture.settings
    undo = [_rollback(change.target) for change in _undoable(picture)]
    singles: list[SettingChange] = []
    pairs: list[Fix] = []
    for stress in picture.stressed[:2]:
        service = next(s for s in settings.services if s.name == stress.service)
        edge = _busiest_call(stress.service, picture)
        line = _shorter_line(service.name, service.queue) if service.queue >= 20 else None
        budget = None
        if edge.attempts > 1:
            if edge.retry_budget is None or edge.retry_budget > 0.1:
                budget = change("retry_policy", edge.key, retry_budget=0.1)
                singles.append(budget)
            singles.append(change("retry_policy", edge.key, attempts=1))
            if edge.backoff_ms < 1000:
                singles.append(change("retry_policy", edge.key, backoff_ms=1000.0))
        if edge.breaker is None:
            breaker = CircuitBreaker().model_dump()
            singles.append(change("circuit_breaker", edge.key, breaker=breaker))
        if line:
            singles.append(line)
        sizes = sorted({ceil(service.replicas * more) for more in (1.25, 1.5, 2)})
        larger = [change("scale_out", service.name, replicas=size) for size in sizes]
        singles += larger
        singles += [
            change("pool_size", out.key, pool=2 * out.pool)
            for out in settings.edges
            if out.caller == service.name and out.pool
        ]
        for second in (line, budget):
            if second:
                pairs += [(first, second) for first in undo]
        if line:
            pairs += [(larger[len(larger) // 2], line), (larger[-1], line)]
        if line and budget:
            pairs.append((budget, line))
    fixes = [(single,) for single in [*undo, *singles]] + pairs
    if len(undo) > 1:
        fixes.append(tuple(undo))
    return list({_key(fix): fix for fix in fixes}.values())


def from_ideas(ideas: Sequence[dict], picture: Picture) -> list[Fix]:
    """Changes suggested by the AI, if an operator could really make them. They are only tried."""
    parts = {s.name: s for s in picture.settings.services} | {
        e.key: e for e in picture.settings.edges
    }
    allowed = {
        "attempts": ("retry_policy", int, 1, 10),
        "retry_budget": ("retry_policy", float, 0, 1),
        "backoff_ms": ("retry_policy", float, 0, 10_000),
        "pool": ("pool_size", int, 1, 1000),
        "replicas": ("scale_out", int, 1, 20),
        "queue": ("load_shedding", int, 0, 10_000),
        "rate_limit_rps": ("load_shedding", float, 1, 100_000),
    }
    fixes = []
    for idea in ideas[:MAX_IDEAS]:
        target, setting, value = idea["target"], idea["setting"], idea["value"]
        if target not in parts:
            continue
        if setting == "rollback":
            fixes.append((_rollback(target),))
        elif setting in allowed and hasattr(parts[target], setting):
            kind, number_type, low, high = allowed[setting]
            if low <= value <= high and getattr(parts[target], setting) != number_type(value):
                fixes.append((change(kind, target, **{setting: number_type(value)}),))
    return fixes


def cost(fix: Sequence[SettingChange], settings: SystemConfig, base: SystemConfig) -> int:
    """Settings changed, plus 2 per added machine. A rollback counts every setting it restores."""
    total = 0
    for step in fix:
        now, documented = _settings_of(settings, step.target), _settings_of(base, step.target)
        if step.kind == "rollback":
            total += sum(now[key] != documented[key] for key in now)
        total += len(step.changes)
        added = step.changes.get("replicas", 0) - now.get("replicas", 0)
        if "replicas" in step.changes and added > 0:
            total += MACHINE_COST * added
    return total


def describe(fix: Sequence[SettingChange], settings: SystemConfig) -> list[SettingChange]:
    """The same changes with a sentence for each."""
    return [step.model_copy(update={"text": _sentence(step, settings)}) for step in fix]


def title(fix: Sequence[SettingChange]) -> str:
    return "; ".join(step.text for step in fix)


def risk(fix: Sequence[SettingChange]) -> str:
    return " ".join(dict.fromkeys(RISKS[step.kind] for step in fix))


def best(experiments: Sequence[Experiment]) -> Experiment | None:
    """The rule in RULE. None if nothing that was tried keeps customers served."""
    good = [e for e in experiments if e.purpose == "fix" and e.holds]
    if not good:
        return None
    fewest = min(e.outcome.failed_pct for e in good)
    close = [e for e in good if e.outcome.failed_pct <= fewest + CLOSE_PCT]
    return min(close, key=lambda e: (e.cost or 0, e.outcome.failed_pct))


def change(kind: str, target: str, **changes: object) -> SettingChange:
    Mitigation(kind=kind, target=target, at_s=0, changes=changes)  # raises if no operator could
    return SettingChange(kind=kind, target=target, changes=changes)


def _rollback(target: str) -> SettingChange:
    return change("rollback", target)


def _undoable(picture: Picture) -> list:
    """Changes whose target is not set as documented, one per target."""
    last = {item.target: item for item in picture.changes}
    return [item for item in last.values() if item.kind != "rollback"]


def _shorter_line(service: str, queue: int) -> SettingChange:
    return change("load_shedding", service, queue=max(1, queue // 10))


def _busiest_call(service: str, picture: Picture) -> Edge:
    calls = [edge for edge in picture.settings.edges if edge.callee == service]
    return max(calls, key=lambda edge: picture.retries[edge.key])


def _key(fix: Fix) -> str:
    return "|".join(f"{step.kind}:{step.target}:{step.changes}" for step in fix)


def _settings_of(settings: SystemConfig, target: str) -> dict:
    parts = (*settings.services, *settings.edges)
    part = next(p for p in parts if target in (getattr(p, "name", ""), getattr(p, "key", "")))
    return part.model_dump()


def _sentence(step: SettingChange, settings: SystemConfig) -> str:
    now = _settings_of(settings, step.target)
    caller, arrow, callee = step.target.partition("->")
    where = f"from {label(caller)} to {label(callee)}" if arrow else f"at {label(step.target)}"
    if step.kind == "rollback":
        return f"Undo the changed settings {where}"
    if step.kind == "circuit_breaker":
        return f"Stop calls {where} for a while when most of them fail (circuit breaker)"
    return "; ".join(_setting(key, now[key], value, where) for key, value in step.changes.items())


def _setting(key: str, old: float | None, new: float, where: str) -> str:
    if key == "attempts":
        return f"Try calls {where} {new} time{'' if new == 1 else 's'} instead of {old}"
    if key == "retry_budget":
        return f"Allow repeated calls {where} for at most {100 * new:.0f}% of requests"
    if key == "backoff_ms":
        return f"Wait {number(new)} ms before repeating a call {where}"
    if key == "pool":
        return f"Allow {new} instead of {old} connections per machine {where}"
    if key == "replicas":
        return f"Run {new} instead of {old} machines {where}"
    if key == "queue":
        verb = "Shorten" if new < old else "Lengthen"
        return f"{verb} the line {where} from {number(old)} to {number(new)} per machine"
    if key == "rate_limit_rps":
        return f"Let in at most {number(new)} requests a second {where}"
    return f"Set {key} {where} to {new}"
