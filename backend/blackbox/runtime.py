"""The live shop: one simulation in accelerated time, what people see of it, and the controls.

Everything runs on one event loop and no method awaits half-way, so nothing needs a lock. What
happens depends only on the commands and the simulated moment they came, never on the wall clock.
"""

import asyncio
import logging
import uuid
from collections import deque
from collections.abc import Sequence
from typing import Literal

from blackbox import catalog
from blackbox.casework import Casework, Detective
from blackbox.discover import SHOP_CHANGED, Search, ShopBusy
from blackbox.live import Active, LiveShop, Tick, storm_faults
from blackbox.metrics import Status
from blackbox.recorder import Telemetry
from blackbox.schemas import (
    ActiveFault,
    ControlAction,
    EdgeState,
    EventItem,
    FaultRequest,
    History,
    Phase,
    ServiceState,
    State,
    Users,
)

STEP_S = 0.1  # real time between two steps; one step takes about a millisecond
PUBLISH_S = 0.5  # real time between two states while running
MAX_CATCH_UP_S = 0.5  # after a stall or a closed laptop the shop does not race to catch up
SAMPLE_TICKS = 5
HISTORY_POINTS = 240  # with one sample per half second, two minutes
MAX_EVENTS = 50

log = logging.getLogger(__name__)


class FaultsActive(Exception):
    """The shop is being broken right now, so it cannot be broken again."""


def mean_users(rows: Sequence[Tick]) -> Users:
    ok = sum(row.users.success_rps for row in rows) / len(rows)
    failed = sum(row.users.failed_rps for row in rows) / len(rows)
    done = ok + failed
    return Users(
        ok_rps=round(ok, 1),
        failed_rps=round(failed, 1),
        failed_rate=round(failed / done, 4) if done > 0 else 0.0,
        latency_ms=round(sum(row.users.latency_ms for row in rows) / len(rows), 1),
    )


class Observer:
    """Tells what is new from measurements alone. It is never told about faults."""

    def __init__(self, normal_latency_ms: float) -> None:
        self._normal_latency_ms = normal_latency_ms
        self._logged: dict[str, Status | catalog.Condition] = {}
        self._previous: dict[str, Status | catalog.Condition] = {}

    def look(self, users: Users, tick: Tick) -> list[tuple[str, str]]:
        """(kind, text) of what changed and stayed so for two samples."""
        now: dict[str, Status | catalog.Condition] = {
            name: row.status for name, row in tick.services.items()
        }
        now["users"] = catalog.condition(
            users.failed_rate, users.latency_ms, self._normal_latency_ms
        )
        lines = []
        for name, value in now.items():
            if value != self._previous.get(name) or value == self._logged.get(name, value):
                self._logged.setdefault(name, value)
                continue
            self._logged[name] = value
            if name == "users":
                lines.append(("users", catalog.CONDITION_TEXT[value]))
            else:
                lines.append(("service", f"{catalog.label(name)} {catalog.STATUS_TEXT[value]}"))
        self._previous = now
        return lines


class Runtime:
    def __init__(
        self, speed: float = 4.0, boot: str | None = None, detective: Detective | None = None
    ) -> None:
        """Without a detective nothing is investigated. With one, use it in an event loop."""
        self.speed = speed
        self._detective = detective
        self.changed = asyncio.Event()  # replaced on every change; take it before reading state
        self.stopped = False
        self.viewers = 0  # open streams
        self._boot = boot or uuid.uuid4().hex[:8]  # a restarted server must not reuse a run_id
        self._runs = self._version = self._last_event = 0
        self._search = Search(self._tell, self._publish)
        self._reset()
        self._publish()

    # ---------- What others may call ----------

    @property
    def state(self) -> State:
        """The latest published state. One version never changes its content."""
        return self._state

    def control(self, action: ControlAction) -> State:
        """Every action may be repeated without a further effect."""
        if action == "reset":
            self._reset()
            self._tell("control", "A fresh, healthy shop.")
        elif self._running != (action == "resume"):
            self._running = action == "resume"
            self._tell("control", "Going on." if self._running else "Paused.")
        else:
            return self._state
        return self._publish()

    def break_shop(self, faults: Sequence[FaultRequest] | None = None) -> State:
        """Start these faults, or the retry storm, now. A paused shop goes on.

        Raises FaultsActive, so a repeated command cannot break it twice, or ValueError.
        """
        if self._shop.active():
            raise FaultsActive
        storm = faults is None
        faults = storm_faults() if faults is None else faults
        for fault in faults:
            catalog.check_fault(fault, self._shop.config)
        self._shop.inject(faults)
        self._casework.broken()
        self._search.shop_broken(faults)
        self._was_broken = self._running = True
        self._known = self._shop.active()
        for fault in faults:
            self._tell("fault", catalog.fault_started(fault))
        if storm:
            self._casework.recorder.add_log(self._time_s(), catalog.PLANTED_LOG)
            self._tell("planted", catalog.PLANTED_TEXT)
        return self._publish()

    def investigate(self, may_wait: bool = False) -> State:
        """Raises NoIncident. Repeating it changes nothing while an answer is on its way.

        With `may_wait`, it begins only after problems that end soon, and an event says so."""
        self._casework.investigate(may_wait)
        return self._publish()

    def approve(self, proposal_id: str, run_id: str, revision: int) -> State:
        """Raises ProposalError, and then nothing was changed. Approving twice applies once."""
        before = self._shop.config
        try:
            self._casework.approve(proposal_id, run_id, revision)
            if self._shop.config != before:
                self._search.stop(SHOP_CHANGED)
        finally:
            self._publish()
        return self._state

    def decline(self, proposal_id: str, run_id: str, revision: int) -> State:
        """Raises ProposalError."""
        try:
            self._casework.decline(proposal_id, run_id, revision)
        finally:
            self._publish()
        return self._state

    def discover(self, action: Literal["start", "stop"]) -> State:
        """Look for a hidden weakness on copies of the shop, or stop looking.

        Raises ShopBusy. Every action may be repeated without a further effect while a search runs.
        """
        if self._search.running == (action == "start"):
            return self._state
        if action == "stop":
            self._search.stop()
        elif self._shop.active() or not self._state.served_normally:
            raise ShopBusy
        else:
            self._search.start(self._shop.config)
        return self._publish()

    def stop(self) -> None:
        """For a server that shuts down: ends the work in the background and the open streams."""
        self.stopped = True
        self._search.stop()
        self._casework.stop()
        self.changed.set()

    def telemetry(self) -> Telemetry:
        """The investigator's view: measurements, setting changes and logs, but no faults."""
        return self._casework.recorder.telemetry()

    def advance(self, seconds: float) -> State:
        """Move on by simulated seconds, whether paused or not, and publish."""
        self._step(round(seconds / self._shop.tick_s))
        return self._publish()

    async def run(self) -> None:
        """Keep the shop going until cancelled."""
        clock = asyncio.get_running_loop().time
        last = published = clock()
        owed = 0.0
        while True:
            await asyncio.sleep(STEP_S)
            now = clock()
            elapsed, last = min(now - last, MAX_CATCH_UP_S), now
            if not self._running:
                owed = 0.0
                continue
            owed += elapsed * self.speed / self._shop.tick_s
            ticks = int(owed)
            owed -= ticks
            try:
                news = self._step(ticks)
            except Exception:
                log.exception("the simulation failed")
                self._running = False
                self._tell("error", "The simulation stopped with an error. Start over to go on.")
                news = True
            if news or now - published >= PUBLISH_S - STEP_S / 2:
                self._publish()
                published = now

    # ---------- Inside ----------

    def _reset(self) -> None:
        if self._runs:
            self._casework.stop()
            self._search.clear()
        self._runs += 1
        self._shop = LiveShop()
        self._casework = Casework(
            self._shop,
            self._run_id,
            self._detective,
            self._tell,
            self._publish,
            lambda: self.viewers > 0,
            self.speed,
        )
        self._casework.record(self._shop.warm_up[-round(1 / self._shop.tick_s) :])
        self._running = True
        self._was_broken = False
        self._known: list[Active] = []
        self._ticks = 0
        self._recent: deque[Tick] = deque(self._shop.warm_up, maxlen=2 * SAMPLE_TICKS)
        self._samples: deque[tuple[float, Users]] = deque(maxlen=HISTORY_POINTS)
        self._events: deque[EventItem] = deque(maxlen=MAX_EVENTS)
        self._observer = Observer(self._shop.normal_latency_ms)
        self._sample()

    def _step(self, ticks: int) -> bool:
        """Returns whether something was worth telling. Samples fall on fixed simulated moments."""
        told = self._last_event
        while ticks > 0:
            size = min(ticks, SAMPLE_TICKS - self._ticks % SAMPLE_TICKS)
            rows = self._shop.advance(size)
            self._recent.extend(rows)
            self._casework.record(rows)
            self._ticks += size
            ticks -= size
            if self._ticks % SAMPLE_TICKS == 0:
                self._sample()
                self._casework.review()
        return self._last_event != told

    def _sample(self) -> None:
        users = mean_users(list(self._recent)[-SAMPLE_TICKS:])
        self._samples.append((self._time_s(), users))
        active = self._shop.active()
        for ended in self._known[:]:
            if ended.fault not in [other.fault for other in active]:
                self._tell("fault_end", catalog.fault_ended(ended.fault))
        self._known = active
        for kind, text in self._observer.look(users, self._recent[-1]):
            self._tell(kind, text)

    def _tell(self, kind: str, text: str) -> None:
        self._last_event += 1
        self._events.append(
            EventItem(id=self._last_event, t_s=self._time_s(), kind=kind, text=text)
        )

    def _publish(self) -> State:
        self._version += 1
        users = mean_users(self._recent)
        active = self._shop.active()
        phase: Phase = "healthy"
        if self._was_broken:
            phase = "faults_active" if active else "faults_cleared"
        condition = catalog.condition(
            users.failed_rate, users.latency_ms, self._shop.normal_latency_ms
        )
        self._state = State(
            version=self._version,
            run_id=self._run_id,
            phase=phase,
            running=self._running,
            speed=self.speed,
            t_s=self._time_s(),
            users=users,
            services=self._services(),
            edges=self._edges(),
            active_faults=[
                ActiveFault(
                    kind=item.fault.kind,
                    target=item.fault.target,
                    magnitude=item.fault.magnitude,
                    ends_in_s=round(item.ends_in_s, 1),
                )
                for item in active
            ],
            events=list(self._events),
            history=self._history(),
            headline=catalog.headline(
                phase, condition, users.failed_rate, self._casework.fix_worked
            ),
            served_normally=condition == "fine",
            discovery=self._search.discovery,
            case=self._casework.case,
        )
        self.changed.set()
        self.changed = asyncio.Event()
        return self._state

    @property
    def _run_id(self) -> str:
        return f"{self._boot}-{self._runs}"

    def _time_s(self) -> float:
        return round(self._shop.time_s, 1)

    def _services(self) -> list[ServiceState]:
        rows = self._recent[-1].services
        return [
            ServiceState(
                name=service.name,
                status=rows[service.name].status,
                latency_ms=round(rows[service.name].latency_ms, 1),
                error_rate=round(rows[service.name].error_rate, 4),
                in_flight=round(rows[service.name].in_flight, 1),
                capacity=service.replicas * service.workers,
                queue=round(rows[service.name].queue, 1),
                queue_limit=service.replicas * service.queue,
            )
            for service in self._shop.config.services
        ]

    def _edges(self) -> list[EdgeState]:
        rows = self._recent[-1].edges
        return [
            EdgeState(
                source=edge.caller,
                target=edge.callee,
                attempts_rps=round(rows[edge.key].attempts_rps, 1),
                retry_rps=round(rows[edge.key].retry_rps, 1),
                timeout_rate=round(rows[edge.key].timeout_rate, 4),
                pool_in_use=None if edge.pool is None else round(rows[edge.key].pool_in_use, 1),
                pool_size=None if edge.pool is None else rows[edge.key].pool_size,
                breaker=None if edge.breaker is None else rows[edge.key].breaker,
            )
            for edge in self._shop.config.edges
        ]

    def _history(self) -> History:
        return History(
            t_s=[t_s for t_s, _ in self._samples],
            ok_rps=[users.ok_rps for _, users in self._samples],
            failed_rps=[users.failed_rps for _, users in self._samples],
            latency_ms=[users.latency_ms for _, users in self._samples],
        )
