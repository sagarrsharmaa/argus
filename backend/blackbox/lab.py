"""Experiments on copies. Trusted code builds a Lab; the investigator can only use it.

try_now: a copy of the shop as it is this instant, queues and open calls included. Hidden outside
conditions stay in it exactly as they are now: they are rewritten to "always so", because when
they end is something nobody could know. The copy says how customers and services fare, never why.

replay: a fresh, healthy shop with the documented settings, fed only with disturbances estimated
from measurements. It never reads the hidden conditions.
"""

from collections.abc import Sequence
from dataclasses import replace

from blackbox.case import Outcome, SettingChange
from blackbox.config import Fault, Mitigation, Scenario, SystemConfig
from blackbox.engine import Simulation, Snapshot, _Node
from blackbox.metrics import UNHEALTHY_FAILURES, UNHEALTHY_SLOWDOWN, Result
from blackbox.recorder import ConfigChange, Disturbance
from blackbox.score import STABLE_S, SUSTAINED_S

WINDOW_S = 120.0
FOREVER_S = 1e9
WARM_UP_S = 5.0
TICK_MS = 100.0
# Old changes and new ones all happen in the first tick of a copy, but in their real order.
STEP_S = 1e-10


class LabError(Exception):
    """An experiment was not possible. The message never says anything about the shop's inside."""


class Lab:
    """Holds the copy in a closure: no attribute, repr, error or pickle leads to it by accident.

    This keeps honest code honest. It is not a security border against code that inspects frames.
    """

    __slots__ = ("_run", "__weakref__")

    def __init__(self, snapshot: Snapshot) -> None:
        frozen, changed = _freeze(snapshot)

        def run(changes: Sequence[SettingChange], emptied: Sequence[str]) -> Outcome:
            mitigations = [
                Mitigation(
                    kind=change.kind,
                    target=change.target,
                    at_s=(changed + i) * STEP_S,
                    changes=change.changes,
                )
                for i, change in enumerate(changes, start=1)
            ]
            start = _without_lines(frozen, emptied)
            return _outcome(Simulation.resume(start, mitigations, WINDOW_S).run().result(), 0.0)

        self._run = run

    def __repr__(self) -> str:
        return "Lab()"

    def __reduce__(self):
        raise TypeError("a lab cannot be copied")

    def try_now(
        self, changes: Sequence[SettingChange] = (), empty_line: str | Sequence[str] | None = None
    ) -> Outcome:
        """Two minutes from now, if these settings are changed and nothing else happens.

        `empty_line` drops everybody who waits in line at one service, or at several, once.
        """
        try:
            return self._run(changes, _names(empty_line))
        except Exception:
            pass
        # Raised outside the handler, so that no traceback leads into the copy.
        raise LabError("This change cannot be tried on a copy.")

    def replay(
        self,
        disturbances: Sequence[Disturbance],
        settings: SystemConfig,
        changes: Sequence[ConfigChange] = (),
        *,
        since_s: float,
        until_s: float,
        judge_from_s: float | None = None,
        empty_line: str | Sequence[str] | None = None,
    ) -> Outcome:
        """The time from since_s to until_s again, with only these inputs and settings.

        Only what happens from judge_from_s on counts; lines are emptied at that moment. Times in
        the outcome are on the same clock as the measurements.
        """
        judged_s = since_s if judge_from_s is None else judge_from_s
        emptied = _names(empty_line)
        try:
            return _replay(disturbances, settings, changes, since_s, until_s, judged_s, emptied)
        except Exception as error:
            raise LabError(f"The replay is not possible ({type(error).__name__}).") from None


def _freeze(snapshot: Snapshot) -> tuple[Snapshot, int]:
    """The same moment at time 0, with what holds now holding forever. Also how many settings were
    changed before, so that new changes can come after them."""
    old = snapshot.scenario
    now = snapshot.time_s + 1e-6
    active = [f for f in old.faults if f.start_s <= now < f.end_s]
    deploys = [f for f in active if f.kind == "deploy"]
    done = [m for m in old.mitigations if m.at_s <= now]
    # The same order as in Scenario.config_at. The original settings stay, for later rollbacks.
    steps = sorted([(f.start_s, f) for f in deploys] + [(m.at_s, m) for m in done], key=_first)
    faults = [
        f.model_copy(update={"start_s": 0.0, "end_s": FOREVER_S})
        for f in active
        if f.kind != "deploy"
    ]
    mitigations = []
    for i, (_, step) in enumerate(steps, start=1):
        if isinstance(step, Fault):
            faults.append(step.model_copy(update={"start_s": i * STEP_S, "end_s": FOREVER_S}))
        else:
            mitigations.append(step.model_copy(update={"at_s": i * STEP_S}))
    scenario = Scenario(
        config=old.config,
        faults=tuple(faults),
        mitigations=tuple(mitigations),
        duration_s=WINDOW_S,
        tick_ms=old.tick_ms,
    )
    history = {key: () for key in snapshot.history}
    return replace(snapshot, scenario=scenario, tick=0, history=history), len(steps)


def _first(step: tuple) -> float:
    return step[0]


def _names(line: str | Sequence[str] | None) -> Sequence[str]:
    if line is None:
        return ()
    return (line,) if isinstance(line, str) else line


def _without_lines(snapshot: Snapshot, emptied: Sequence[str]) -> Snapshot:
    if not set(emptied) <= {s.name for s in snapshot.scenario.config.services}:
        raise ValueError("no such service")
    state = dict(snapshot.state)
    for service in emptied:
        values = list(state[service])
        values[_Node.STATE.index("waiting")] = 0.0
        state[service] = tuple(values)
    return replace(snapshot, state=state)


def _replay(
    disturbances: Sequence[Disturbance],
    settings: SystemConfig,
    changes: Sequence[ConfigChange],
    since_s: float,
    until_s: float,
    judged_s: float,
    emptied: Sequence[str],
) -> Outcome:
    begin_s = since_s - WARM_UP_S  # on the clock of the measurements

    def fault(kind: str, target: str, start_s: float, end_s: float | None, **what) -> Fault | None:
        start_s = max(0.0, start_s - begin_s)
        end_s = FOREVER_S if end_s is None else end_s - begin_s
        if end_s <= start_s:
            return None
        return Fault(kind=kind, target=target, start_s=start_s, end_s=end_s, **what)

    faults = [
        fault(_physical(d), d.target, d.start_s, d.end_s, magnitude=d.magnitude)
        for d in disturbances
    ]
    faults += [
        fault("deploy", c.target, c.t_s, None, changes=dict(c.changes))
        for c in sorted(changes, key=lambda change: change.t_s)
    ]
    scenario = Scenario(
        config=settings,
        faults=tuple(f for f in faults if f is not None),
        duration_s=until_s - begin_s,
        tick_ms=TICK_MS,
    )
    simulation = Simulation(scenario)
    if emptied:
        before = simulation.run(judged_s - begin_s).snapshot()
        simulation = Simulation.resume(_without_lines(before, emptied))
    return _outcome(simulation.run().result(), judged_s - begin_s, judged_s)


def _physical(disturbance: Disturbance) -> str:
    """What the simulator calls a measured disturbance."""
    kind = {
        "traffic_surge": "traffic",
        "slow_component": "latency",
        "lost_calls": "packet_loss",
        "capacity_loss": "capacity",
        "pool_limit": "pool",
        "component_errors": "error_rate",
        "cache_misses": "cache_failure",
    }[disturbance.kind]
    if kind == "capacity" and disturbance.magnitude >= 1:
        kind = "crash"
    return kind


def _outcome(result: Result, since_s: float, clock_s: float = 0.0) -> Outcome:
    """What users and services went through from since_s on. `clock_s` is what since_s is called."""
    dt = result.scenario.tick_ms / 1000
    first = round(since_s / dt)
    users = result.users[first:]
    normal_ms = result.normal_latency_ms
    bad = []
    for row in users:
        done = row.success_rps + row.failed_rps
        failing = done > 0 and row.failed_rps / done >= UNHEALTHY_FAILURES
        bad.append(failing or row.latency_ms >= UNHEALTHY_SLOWDOWN * normal_ms)
    last_bad = max((i for i, flag in enumerate(bad, start=1) if flag), default=0)
    stable = (len(bad) - last_bad) * dt >= STABLE_S - dt / 2
    size = min(len(users), round(STABLE_S / dt))
    waits = [row.latency_ms for row in users]
    means = [sum(waits[i : i + size]) / size for i in range(0, max(1, len(waits) - size + 1), 10)]
    onset = _long_spell(bad, dt)
    sick = {}
    for name, rows in result.services.items():
        start = _long_spell([row.status != "healthy" for row in rows[first:]], dt)
        if start is not None:
            sick[name] = round(clock_s + start * dt, 1)
    return Outcome(
        failed_pct=_failed_pct(users),
        final_failed_pct=_failed_pct(users[-size:]),
        recovery_s=round(last_bad * dt, 1) if stable else None,
        slowdown=round(max(means) / normal_ms, 2),
        bad_s=round(sum(bad) * dt, 1),
        onset_s=None if onset is None else round(clock_s + onset * dt, 1),
        sick=sick,
    )


def _failed_pct(rows: Sequence) -> float:
    failed = sum(row.failed_rps for row in rows)
    done = failed + sum(row.success_rps for row in rows)
    return round(100 * failed / done, 2) if done > 0 else 0.0


def _long_spell(flags: Sequence[bool], dt: float) -> int | None:
    """The first of enough bad ticks in a row."""
    needed = SUSTAINED_S / dt - 0.5  # rounded
    length = 0
    for i, flag in enumerate(flags):
        length = length + 1 if flag else 0
        if length >= needed:
            return i - length + 1
    return None
