"""The only place where the running product touches the simulator.

A Simulation is told its faults before it starts and keeps every row. A live shop gets faults and
fixes at any moment and runs for hours. So after every step it goes on from its own snapshot, with
what is known by then and without the old rows. The numbers are the same as in one long run.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from blackbox.case import SettingChange
from blackbox.config import USERS, Fault, Mitigation, Scenario, SystemConfig
from blackbox.engine import Simulation, Snapshot
from blackbox.flagship import retry_storm
from blackbox.lab import Lab
from blackbox.metrics import EdgeTick, ServiceTick, UserTick
from blackbox.recorder import ConfigChange
from blackbox.schemas import FaultRequest

FOREVER_S = 1e9
WARM_UP_S = 2.0  # an empty shop answers nobody in its first moments; that is not shown


@dataclass(frozen=True)
class Tick:
    """What was measured in one step of the simulator, and the settings changed at its start."""

    t_s: float
    users: UserTick
    services: dict[str, ServiceTick]
    edges: dict[str, EdgeTick]
    changes: tuple[ConfigChange, ...] = ()


@dataclass(frozen=True)
class Active:
    fault: FaultRequest
    ends_in_s: float


def storm_faults() -> list[FaultRequest]:
    return [
        FaultRequest(
            kind=fault.kind,
            target=fault.target,
            magnitude=fault.magnitude,
            duration_s=fault.end_s - fault.start_s,
        )
        for fault in retry_storm().faults
    ]


def shop_config() -> SystemConfig:
    return retry_storm().config


class LiveShop:
    def __init__(self) -> None:
        storm = retry_storm()
        self.tick_s = storm.tick_ms / 1000
        self._sim = Simulation(
            Scenario(config=storm.config, duration_s=FOREVER_S, tick_ms=storm.tick_ms)
        )
        self._changes: list[ConfigChange] = []  # made since the last tick
        self.normal_latency_ms = self._sim.result().normal_latency_ms
        self.warm_up = self.advance(round(WARM_UP_S / self.tick_s))

    @property
    def time_s(self) -> float:
        return self._sim.time_s - WARM_UP_S

    @property
    def config(self) -> SystemConfig:
        """The settings in force now."""
        return self._sim.scenario.config_at(self._sim.time_s)

    def advance(self, ticks: int) -> list[Tick]:
        if ticks <= 0:
            return []
        start_s = self.time_s
        self._sim.run(self._sim.time_s + ticks * self.tick_s)
        snapshot = self._sim.snapshot()
        services = [service.name for service in snapshot.scenario.config.services]
        edges = [edge.key for edge in snapshot.scenario.config.edges]
        rows = [
            Tick(
                round(start_s + i * self.tick_s, 6),
                users,
                {name: snapshot.history[name][i] for name in services},
                {key: snapshot.history[key][i] for key in edges},
                () if i else tuple(self._changes),
            )
            for i, users in enumerate(snapshot.history[USERS])
        ]
        self._changes.clear()
        # A fault is kept one tick longer than it lasts, so that the engine sees it end.
        kept = [f for f in snapshot.scenario.faults if f.end_s > snapshot.time_s - 2 * self.tick_s]
        self._go_on(snapshot, kept)
        return rows

    def inject(self, faults: Sequence[FaultRequest]) -> None:
        """Start these faults now. ValueError if the simulator refuses one."""
        snapshot = self._sim.snapshot()
        now = snapshot.time_s
        new = [
            Fault(
                kind=fault.kind,
                target=fault.target,
                magnitude=fault.magnitude,
                start_s=now,
                end_s=now + fault.duration_s,
            )
            for fault in faults
        ]
        self._go_on(snapshot, [*snapshot.scenario.faults, *new])

    def active(self) -> list[Active]:
        """Only what was injected. A deployment is a change that everybody can see."""
        now = self._sim.time_s
        return [
            Active(
                FaultRequest(
                    kind=fault.kind,
                    target=fault.target,
                    magnitude=fault.magnitude,
                    duration_s=fault.end_s - fault.start_s,
                ),
                fault.end_s - now,
            )
            for fault in self._sim.scenario.faults
            if fault.kind != "deploy" and fault.end_s > now + 1e-6
        ]

    def apply(self, changes: Sequence[SettingChange]) -> None:
        """Change settings now, all or none. ValueError if the simulator refuses one."""
        snapshot = self._sim.snapshot()
        new = [
            Mitigation(
                kind=change.kind,
                target=change.target,
                at_s=snapshot.time_s,
                changes=change.changes,
            )
            for change in changes
        ]
        self._go_on(snapshot, snapshot.scenario.faults, new)
        self._changes += [
            ConfigChange(round(self.time_s, 6), change.kind, change.target, dict(change.changes))
            for change in changes
        ]

    def deploy(self, target: str, changes: dict[str, Any]) -> None:
        """A new version with other settings goes live now. For evaluation and tests."""
        snapshot = self._sim.snapshot()
        fault = Fault(
            kind="deploy",
            target=target,
            start_s=snapshot.time_s,
            end_s=FOREVER_S,
            changes=changes,
        )
        self._go_on(snapshot, [*snapshot.scenario.faults, fault])
        self._changes.append(ConfigChange(round(self.time_s, 6), "deploy", target, dict(changes)))

    def lab(self) -> Lab:
        """For experiments on copies of the shop as it is now."""
        return Lab(self._sim.snapshot())

    def _go_on(
        self, snapshot: Snapshot, faults: Sequence[Fault], changes: Sequence[Mitigation] = ()
    ) -> None:
        old = snapshot.scenario
        scenario = Scenario(
            config=old.config,
            faults=tuple(faults),
            mitigations=(*old.mitigations, *changes),
            duration_s=old.duration_s,
            tick_ms=old.tick_ms,
        )
        history = {key: () for key in snapshot.history}
        self._sim = Simulation.resume(replace(snapshot, scenario=scenario, history=history))
