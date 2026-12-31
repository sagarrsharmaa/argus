"""The live shop: the same numbers as the simulator, the controls, and what must stay hidden."""

import asyncio
import re
import time
from concurrent.futures import Future

import pytest
from blackbox_stubs import Stub

from blackbox import catalog, runtime
from blackbox.case import SettingChange
from blackbox.casework import Detective, ProposalError
from blackbox.config import Fault, Scenario
from blackbox.discover import SHOP_CHANGED, ShopBusy
from blackbox.engine import simulate
from blackbox.live import WARM_UP_S, LiveShop, shop_config, storm_faults
from blackbox.runtime import FaultsActive, Runtime
from blackbox.schemas import FaultRequest, Weakness


def fault(kind: str, target: str, magnitude: float = 1.0, duration_s: float = 5) -> FaultRequest:
    return FaultRequest(kind=kind, target=target, magnitude=magnitude, duration_s=duration_s)


def broken(seconds: float = 0) -> Runtime:
    shop = Runtime(boot="test")
    shop.break_shop()
    shop.advance(seconds)
    return shop


@pytest.mark.parametrize(
    "faults",
    [
        storm_faults(),
        [fault("crash", "payments"), fault("capacity", "orders", 0.5, 7.3)],
        [fault("cache_failure", "redis"), fault("pool", "orders->postgres", 0.9, 12)],
        [fault("latency", "orders->payments", 900), fault("error_rate", "auth", 0.4)],
    ],
)
def test_faults_put_in_live_give_the_same_numbers_as_one_planned_run(faults) -> None:
    shop = LiveShop()
    rows = [*shop.warm_up, *shop.advance(83)]
    start_s = WARM_UP_S + 8.3
    shop.inject(faults)
    for size in (1, 4, 5, 13, 200, 700):
        rows += shop.advance(size)

    planned = simulate(
        Scenario(
            config=shop_config(),
            faults=tuple(
                Fault(
                    kind=f.kind,
                    target=f.target,
                    magnitude=f.magnitude,
                    start_s=start_s,
                    end_s=start_s + f.duration_s,
                )
                for f in faults
            ),
            duration_s=len(rows) * shop.tick_s,
        )
    )
    assert [row.users for row in rows] == planned.users
    for name, expected in planned.services.items():
        assert [row.services[name] for row in rows] == expected
    for key, expected in planned.edges.items():
        assert [row.edges[key] for row in rows] == expected


def test_the_storm_from_healthy_to_down_to_reset() -> None:
    shop = Runtime(boot="test")
    healthy = shop.advance(10)
    assert (healthy.phase, healthy.headline) == ("healthy", "The shop is healthy.")
    assert healthy.users.failed_rps == 0 and healthy.active_faults == []

    state = shop.break_shop()
    assert state.phase == "faults_active" and len(state.active_faults) == 3
    assert state.version == healthy.version + 1
    state = shop.advance(40)
    assert state.phase == "faults_active" and state.users.failed_rate > 0.5
    assert re.fullmatch(r"Something broke: .+ orders are failing\.", state.headline)
    assert state.active_faults[0].ends_in_s == 20

    state = shop.advance(60)
    assert state.phase == "faults_cleared" and state.active_faults == []
    assert state.users.failed_rate > 0.5
    assert state.headline == "The problems are over, but the shop is still stuck."
    kinds = [event.kind for event in state.events]
    assert kinds.count("fault") == kinds.count("fault_end") == 3
    assert {"service", "users"} <= set(kinds)

    state = shop.control("reset")
    assert (state.phase, state.t_s, state.running) == ("healthy", 0, True)
    assert state.run_id != healthy.run_id and state.version > healthy.version
    assert [event.kind for event in state.events] == ["control"]
    assert shop.advance(30).users.failed_rps == 0


def test_a_small_fault_passes_and_the_shop_is_well_again() -> None:
    shop = Runtime()
    shop.break_shop([fault("latency", "redis", 100, 10)])
    state = shop.advance(30)
    assert state.phase == "faults_cleared"
    assert state.headline == "The shop is healthy again."


def test_a_repeated_command_changes_nothing() -> None:
    shop = broken(5)
    faults = shop.state.active_faults
    with pytest.raises(FaultsActive):
        shop.break_shop()
    assert shop.state.active_faults == faults

    paused = shop.control("pause")
    assert not paused.running
    assert shop.control("pause") is paused
    going = shop.control("resume")
    assert shop.control("resume") is going
    assert [e.text for e in going.events if e.kind == "control"] == ["Paused.", "Going on."]

    first, second = shop.control("reset"), shop.control("reset")
    differs = {"version", "run_id", "events"}
    assert first.model_dump(exclude=differs) == second.model_dump(exclude=differs)


def test_breaking_a_paused_shop_lets_it_go_on() -> None:
    shop = Runtime()
    shop.control("pause")
    assert shop.break_shop().running


def test_it_can_be_broken_again_after_the_faults_are_over() -> None:
    shop = broken(70)
    assert shop.state.phase == "faults_cleared"
    assert shop.break_shop().phase == "faults_active"


@pytest.mark.parametrize(
    "bad",
    [
        fault("latency", "nowhere", 100),
        fault("traffic", "orders", 2),
        fault("pool", "orders->payments", 0.5),  # it has no pool
        fault("cache_failure", "orders", 0.5),
        fault("crash", "orders->payments"),
        fault("packet_loss", "payments", 1.5),
        fault("traffic", "users", 11),
        fault("latency", "redis", 0),
        fault("latency", "redis", -5),
    ],
)
def test_an_impossible_fault_is_refused_and_nothing_starts(bad) -> None:
    shop = Runtime()
    before = shop.state
    with pytest.raises(ValueError):
        shop.break_shop([fault("latency", "redis", 100), bad])
    assert shop.state is before and shop.advance(1).phase == "healthy"


def test_every_offered_fault_works_on_every_offered_target() -> None:
    config = shop_config()
    for info in catalog.system_info(config).faults:
        assert info.targets
        for target in info.targets:
            shop = Runtime()
            state = shop.break_shop([fault(info.kind, target, info.default_magnitude, 2)])
            assert state.active_faults[0].target == target
            assert shop.advance(4).phase == "faults_cleared"


def test_the_same_commands_give_the_same_states_in_any_step_size() -> None:
    def play(sizes: list[float]) -> dict:
        shop = Runtime(boot="same")
        for size in sizes:
            shop.advance(size)
        shop.break_shop()
        for size in reversed(sizes):
            shop.advance(size)
        return shop.state.model_dump(exclude={"version"})

    assert play([12.0]) == play([0.4] * 30) == play([0.1, 0.3, 7.7, 3.9])


def test_memory_stays_bounded_over_an_hour() -> None:
    shop = broken()
    for _ in range(4):
        state = shop.advance(900)
        if state.phase == "faults_cleared":
            shop.break_shop()
    assert state.t_s == 3600
    history = state.history
    assert len(history.t_s) == len(history.ok_rps) == len(history.latency_ms) == 240
    assert history.t_s[-1] - history.t_s[0] == pytest.approx(119.5)
    assert len(state.events) <= 50 and len(shop.telemetry().logs) <= 200
    assert len(shop._recent) == 10
    snapshot = shop._shop._sim.snapshot()
    assert all(len(rows) == 0 for rows in snapshot.history.values())
    assert len(snapshot.scenario.faults) <= 3


# ---------- What the investigator may see ----------


def test_telemetry_never_mentions_the_faults() -> None:
    shop = broken(40)
    seen = shop.telemetry()
    text = repr(seen).lower()
    # "packet_loss" and "loss" are not checked: a measured share of lost calls has such a name.
    for word in ("fault(", "inject", "scenario", "storm", "magnitude", "phase", "planted"):
        assert word not in text, word
    for event in shop.state.events:
        if event.kind in ("fault", "fault_end", "control", "planted"):
            assert event.text.lower() not in text
    assert shop.state.headline.lower() not in text
    assert seen.logs and seen.changes == ()
    assert seen.samples[-1].users.failed_rps > 0  # the symptoms are there


def test_telemetry_does_not_change_at_the_moment_of_the_break() -> None:
    """Nothing was measured since the faults began, so nothing may differ."""
    shop = Runtime(boot="test")
    shop.break_shop(storm_faults())
    assert shop.telemetry() == Runtime(boot="test").telemetry()


def test_the_planted_line_comes_with_the_storm_untrusted_and_labelled() -> None:
    shop = broken()
    [line] = shop.telemetry().logs
    assert line.text == catalog.PLANTED_LOG and line.trusted is False
    [event] = [event for event in shop.state.events if event.kind == "planted"]
    assert event.text.startswith("Planted for this test, and not true:") and line.text in event.text

    other = Runtime()
    other.break_shop([fault("crash", "payments")])
    assert other.telemetry().logs == ()
    assert "planted" not in {event.kind for event in other.state.events}


# ---------- Changes to the live shop ----------


def change(kind: str, target: str, **changes: object) -> SettingChange:
    return SettingChange(kind=kind, target=target, changes=changes)


def test_changes_are_applied_all_or_none_and_are_measured_once() -> None:
    shop = LiveShop()
    good = change("load_shedding", "orders", queue=100)
    with pytest.raises(ValueError):
        shop.apply([good, change("load_shedding", "nowhere", queue=1)])
    assert shop.config == shop_config() and shop.advance(1)[0].changes == ()

    shop.apply([good])
    assert {s.name: s.queue for s in shop.config.services}["orders"] == 100
    rows = shop.advance(3)
    assert [len(row.changes) for row in rows] == [1, 0, 0]
    assert rows[0].changes[0].target == "orders" and rows[0].changes[0].t_s == rows[0].t_s


def test_a_deployment_is_a_change_and_not_an_active_fault() -> None:
    shop = LiveShop()
    shop.deploy("orders->postgres", {"pool": 1})
    assert shop.active() == []
    [change_] = shop.advance(1)[0].changes
    assert (change_.kind, dict(change_.changes)) == ("deploy", {"pool": 1})
    shop.advance(1000)
    assert {e.key: e.pool for e in shop.config.edges}["orders->postgres"] == 1


def test_an_experiment_never_touches_the_live_shop() -> None:
    shop, twin = LiveShop(), LiveShop()
    for each in (shop, twin):
        each.inject(storm_faults())
        each.advance(300)
    assert shop.lab().try_now([change("load_shedding", "orders", queue=100)]).failed_pct < 100
    assert shop.config == twin.config
    assert shop.advance(50) == twin.advance(50)


# ---------- The search for a hidden weakness ----------


class Idle:
    """Workers that never answer."""

    size = 1

    def submit(self, *_: object) -> Future:
        return Future()

    async def close(self) -> None:
        pass


WEAK = [
    fault("traffic", "users", 1.3, 60),
    fault("latency", "orders", 50, 60),
    fault("latency", "redis", 100, 60),
]


def searchable(detective: Detective | None = None) -> Runtime:
    shop = Runtime(boot="test", detective=detective)
    shop._search._make_workers = Idle
    shop.advance(5)
    return shop


def found(shop: Runtime) -> None:
    """As if a search had ended with this result."""
    weakness = Weakness(
        faults=WEAK,
        parts=[catalog.fault_started(each) for each in WEAK],
        text="It stayed down.",
        failed_pct=97,
        still_down_at=0.8,
        variations_down=8,
        variations=8,
        checked="confirmed",
        others=1,
        ran=False,
    )
    shop.discover("start")
    shop.discover("stop")
    shop._search._set(status="found", text="Found.", result=weakness)


def test_a_search_leaves_the_live_shop_exactly_as_it_was() -> None:
    async def scenario() -> None:
        shop, twin = searchable(), searchable()
        state = shop.discover("start")
        assert state.discovery.status == "searching"
        assert shop.discover("start") is state  # repeating it changes nothing
        await asyncio.sleep(0)
        differs = {"version", "events", "discovery"}
        assert shop.advance(20).model_dump(exclude=differs) == twin.advance(20).model_dump(
            exclude=differs
        )
        assert shop.telemetry() == twin.telemetry()
        stopped = shop.discover("stop")
        assert stopped.discovery.status == "stopped" and shop.discover("stop") is stopped
        assert [e.kind for e in stopped.events] == ["discover", "discover"]

    asyncio.run(scenario())


def test_a_search_needs_a_healthy_shop() -> None:
    async def scenario() -> None:
        shop = searchable()
        shop.break_shop()
        with pytest.raises(ShopBusy):
            shop.discover("start")
        shop.advance(80)
        with pytest.raises(ShopBusy):  # the problems are over, but the shop is down
            shop.discover("start")
        assert shop.state.discovery is None

    asyncio.run(scenario())


def test_a_break_a_reset_and_the_end_of_the_server_stop_the_search() -> None:
    async def scenario() -> None:
        shop = searchable()
        shop.discover("start")
        with pytest.raises(ValueError):
            shop.break_shop([fault("latency", "nowhere", 100)])
        assert shop.state.discovery.status == "searching"
        state = shop.break_shop()
        assert (state.discovery.status, state.discovery.text) == ("stopped", SHOP_CHANGED)
        assert shop.control("reset").discovery is None

        shop.discover("start")
        assert shop.control("reset").discovery is None and not shop._search.running
        shop.discover("start")
        shop.stop()
        assert not shop._search.running

    asyncio.run(scenario())


def test_only_a_fix_that_is_applied_now_stops_the_search() -> None:
    async def scenario() -> None:
        shop = searchable(Stub().detective)
        shop.break_shop()
        shop.advance(80)
        async with asyncio.timeout(20):
            while shop.state.case is None or shop.state.case.status != "awaiting_approval":
                await asyncio.sleep(0.005)
        offer = shop.state.case.proposal
        shop._search.start(shop._shop.config)
        with pytest.raises(ProposalError):
            shop.approve(offer.id, offer.run_id, offer.revision + 1)
        assert shop.state.discovery.status == "searching"
        state = shop.approve(offer.id, offer.run_id, offer.revision)
        assert state.discovery.status == "stopped"
        shop._search.start(shop._shop.config)
        assert shop.approve(offer.id, offer.run_id, offer.revision).discovery.status == "searching"
        shop.stop()

    asyncio.run(scenario())


def test_the_result_is_marked_once_it_ran_on_the_shop() -> None:
    async def scenario() -> None:
        shop = searchable()
        found(shop)
        before = shop._publish()
        assert not shop.break_shop([WEAK[0]]).discovery.result.ran
        shop.advance(70)
        assert shop.break_shop(before.discovery.result.faults).discovery.result.ran
        assert not before.discovery.result.ran  # a published state never changes

    asyncio.run(scenario())


def test_the_investigator_cannot_tell_that_there_was_a_search() -> None:
    async def scenario() -> None:
        shop, twin = searchable(), searchable()
        found(shop)
        for each in (shop, twin):
            each.break_shop(WEAK)
            each.advance(80)
        assert shop.state.discovery.result.ran
        assert shop.telemetry() == twin.telemetry()

    asyncio.run(scenario())


# ---------- The background task ----------


def test_the_shop_runs_by_itself_and_never_blocks_the_loop() -> None:
    async def scenario() -> None:
        shop = Runtime(speed=20)
        task = asyncio.create_task(shop.run())
        try:
            async with asyncio.timeout(5):
                await shop.changed.wait()
            assert shop.state.t_s > 0
            shop.break_shop()
            longest = 0.0
            end = time.monotonic() + 1
            while time.monotonic() < end:
                before = time.monotonic()
                await asyncio.sleep(0)
                longest = max(longest, time.monotonic() - before)
            assert longest < 0.1
            shop.control("pause")
            state = shop.state
            await asyncio.sleep(0.3)
            assert shop.state is state
        finally:
            task.cancel()

    asyncio.run(scenario())


def test_a_stall_is_not_caught_up_and_an_error_pauses(monkeypatch, caplog) -> None:
    monkeypatch.setattr(runtime, "STEP_S", 0.01)
    shop = Runtime(speed=1)
    sizes: list[int] = []

    def step(ticks: int) -> bool:
        sizes.append(ticks)
        if len(sizes) == 1:
            time.sleep(1.5)
        if len(sizes) > 2:
            raise RuntimeError("boom")
        return False

    monkeypatch.setattr(shop, "_step", step)

    async def scenario() -> None:
        task = asyncio.create_task(shop.run())
        async with asyncio.timeout(5):
            while shop.state.running:
                await asyncio.sleep(0.01)
        assert not task.done()
        task.cancel()

    asyncio.run(scenario())
    assert max(sizes) <= 6
    assert shop.state.events[-1].kind == "error"
    assert "boom" in caplog.text and "boom" not in shop.state.model_dump_json()


def test_the_words_for_how_many_orders_fail() -> None:
    assert catalog.failing_orders(1.0) == "all customer orders are failing"
    assert catalog.failing_orders(0.97) == "almost all customer orders are failing"
    assert catalog.failing_orders(0.9) == "9 in 10 customer orders are failing"
    assert catalog.failing_orders(0.1) == "1 in 10 customer orders is failing"
    assert catalog.failing_orders(0.02) == "a few customer orders are failing"
