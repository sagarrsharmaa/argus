from dataclasses import FrozenInstanceError

import pytest

from blackbox import recorder as module
from blackbox.case import SettingChange
from blackbox.config import Fault, Scenario
from blackbox.engine import Simulation
from blackbox.flagship import retry_storm, shop
from blackbox.live import LiveShop, storm_faults
from blackbox.recorder import (
    ConfigChange,
    Recorder,
    as_measured,
    conditions,
    off_now,
    same_conditions,
)
from blackbox.schemas import FaultRequest

BLIP = Fault(kind="crash", target="payments", start_s=30, end_s=33)


def record(
    faults, until_s: float, changes=(), config=None
) -> tuple[Recorder, list[tuple[float, str]]]:
    """A recorder that watched a shop from its second 2 on, and what it announced."""
    config = config or shop()
    scenario = Scenario(config=config, faults=faults, duration_s=until_s)
    result = Simulation(scenario).run().result()
    recorder, news = Recorder(config, run_id="r"), []
    for i, users in enumerate(result.users):
        if i < 20:
            continue
        now = [c for c in changes if round(c.t_s * 10) == i]
        said = recorder.add(
            i / 10,
            users,
            {name: rows[i] for name, rows in result.services.items()},
            {key: rows[i] for key, rows in result.edges.items()},
            now,
        )
        if said:
            news.append((i / 10, said))
    return recorder, news


def test_the_storm_opens_an_incident_at_its_first_bad_moment():
    recorder, news = record(retry_storm().faults, 97)
    assert news == [(35.5, "opened")]
    telemetry = recorder.telemetry()
    assert telemetry.onset_s == 30.6 and telemetry.recovered_s is None
    assert telemetry.run_id == "r" and telemetry.now_s == 97
    assert {s.service: s.start_s for s in telemetry.spells} == {
        "redis": 30.0,
        "orders": 30.4,
        "gateway": 30.5,
    }
    assert telemetry.reference.users.offered_rps == pytest.approx(800)


def test_it_says_when_to_investigate():
    assert not record(retry_storm().faults, 28)[0].should_start  # healthy
    assert not record(retry_storm().faults, 60)[0].should_start  # inputs still off normal
    assert record(retry_storm().faults, 96)[0].should_start  # inputs settled
    long = tuple(f.model_copy(update={"end_s": 500}) for f in retry_storm().faults)
    assert record(long, 97)[0].should_start  # waited long enough


def test_an_incident_ends_when_customers_are_fine_again():
    settled = shop().changed("gateway->orders", {"attempts": 1})
    result = Simulation(Scenario(config=settled, faults=retry_storm().faults, duration_s=120)).run()
    rows = result.result()
    recorder, news = Recorder(settled), []
    for i in range(20, len(rows.users)):
        news.append(
            recorder.add(
                i / 10,
                rows.users[i],
                {n: r[i] for n, r in rows.services.items()},
                {k: r[i] for k, r in rows.edges.items()},
            )
        )
    assert [n for n in news if n] == ["opened", "recovered"]
    assert not recorder.incident_open and not recorder.should_start
    assert recorder.telemetry().recovered_s == pytest.approx(94, abs=2)


def test_a_short_blip_and_a_harmless_rush_open_nothing():
    settled = record((BLIP.model_copy(update={"end_s": 30.5}),), 60)
    rush = Fault(kind="traffic", target="users", magnitude=1.3, start_s=30, end_s=60)
    assert settled[1] == [] and record((rush,), 90)[1] == []


def test_telemetry_is_frozen():
    recorder, _ = record(retry_storm().faults, 50)
    telemetry = recorder.telemetry()
    samples, logs = len(telemetry.samples), len(telemetry.logs)
    recorder.add_log(50, "later")
    assert (len(telemetry.samples), len(telemetry.logs)) == (samples, logs)
    with pytest.raises(FrozenInstanceError):
        telemetry.now_s = 0
    with pytest.raises(TypeError):
        telemetry.samples[0].services["orders"] = None
    with pytest.raises(AttributeError):
        telemetry.samples[0].users.ok_rps = 1


def test_memory_is_bounded(monkeypatch):
    monkeypatch.setattr(module, "KEEP_S", 30)
    monkeypatch.setattr(module, "MAX_CHANGES", 4)
    changes = [
        ConfigChange(10 + i, "pool_size", "orders->postgres", {"pool": 21 + i}) for i in range(9)
    ]
    recorder, _ = record((), 90, [ConfigChange(9, "deploy", "orders", {"queue": 7}), *changes])
    for i in range(1000):
        recorder.add_log(i, "x" * 10_000)
    telemetry = recorder.telemetry()
    assert len(telemetry.samples) == 30 and len(telemetry.logs) == module.MAX_LOGS
    assert max(len(line.text) for line in telemetry.logs) == module.MAX_LOG_LENGTH
    assert len(telemetry.changes) == 4
    now = telemetry.settings_at(90)  # nothing in force was forgotten
    assert next(s.queue for s in now.services if s.name == "orders") == 7
    assert next(e.pool for e in now.edges if e.key == "orders->postgres") == 29


def test_a_changed_setting_is_not_mistaken_for_an_outside_condition():
    deploy = Fault(
        kind="deploy", target="orders", start_s=30, end_s=500,
        changes={"replicas": 3, "latency_ms": 40.0},
    )  # fmt: skip
    known, _ = record((deploy,), 60, [ConfigChange(30, "deploy", "orders", deploy.changes)])
    assert off_now(known.telemetry()) == []
    assert conditions(known.telemetry()) == ["setting:deploy:orders:30.0"]
    unknown, _ = record((deploy,), 60)
    assert [(r.kind, r.target) for r in off_now(unknown.telemetry())] == [
        ("capacity_loss", "orders"),
        ("slow_component", "orders"),
        ("pool_limit", "orders->postgres"),  # a machine less brings fewer connections
    ]


def test_a_rollback_is_kept_as_the_documented_settings():
    changes = [
        ConfigChange(30, "deploy", "orders", {"queue": 5}),
        ConfigChange(40, "rollback", "orders", {}),
    ]
    telemetry = record((), 60, changes)[0].telemetry()
    assert telemetry.settings_at(35) == shop().changed("orders", {"queue": 5})
    assert telemetry.settings_at(60) == shop()


def test_conditions_change_when_a_disturbance_ends():
    during = conditions(record(retry_storm().faults, 60)[0].telemetry())
    after = conditions(record(retry_storm().faults, 97)[0].telemetry())
    assert during == [
        "traffic_surge:users:1.3",
        "slow_component:redis:100",
        "lost_calls:orders->payments:0.05",
    ]
    assert after == []
    assert not same_conditions(during, after)


def test_conditions_are_the_same_up_to_a_small_difference_in_size():
    now = ["traffic_surge:users:1.3", "setting:deploy:orders:30.0"]
    assert same_conditions(now, ["traffic_surge:users:1.4", "setting:deploy:orders:30.0"])
    for other in (
        ["traffic_surge:users:5", "setting:deploy:orders:30.0"],
        ["cache_misses:redis:1.3", "setting:deploy:orders:30.0"],
        ["traffic_surge:users:1.3", "setting:deploy:orders:31.0"],  # another change
        ["traffic_surge:users:1.3"],
    ):
        assert not same_conditions(now, other) and not same_conditions(other, now)


def test_it_remembers_when_the_incident_before_ended():
    blips = [BLIP.model_copy(update={"start_s": s, "end_s": s + 20}) for s in (30, 90)]
    calm_shop = shop().changed("gateway->orders", {"attempts": 1})
    recorder, news = record(tuple(blips), 105, config=calm_shop)
    assert [said for _, said in news] == ["opened", "recovered", "opened"]
    telemetry = recorder.telemetry()
    assert 50 <= telemetry.calm_from_s <= 60 and telemetry.onset_s >= 90
    assert record(tuple(blips[:1]), 45, config=calm_shop)[0].telemetry().calm_from_s is None


def watch(recorder: Recorder, live: LiveShop, seconds: float, **suffered) -> None:
    for tick in live.advance(round(seconds * 10)):
        users = tick.users._replace(**suffered)
        recorder.add(tick.t_s, users, tick.services, tick.edges, tick.changes)


FIX = SettingChange(kind="load_shedding", target="orders", changes={"queue": 100})
BREAKS = {
    "crash": [FaultRequest(kind="crash", target="payments", magnitude=1, duration_s=60)],
    "slow database": [
        FaultRequest(kind="latency", target="postgres", magnitude=400, duration_s=60)
    ],
    "rush": [FaultRequest(kind="traffic", target="users", magnitude=3, duration_s=60)],
    "storm": storm_faults(),
}


@pytest.mark.parametrize("gap", range(16))
@pytest.mark.parametrize("name", BREAKS)
def test_trouble_after_a_change_that_helped_is_another_incident(name, gap):
    live, recorder = LiveShop(), Recorder(shop())
    watch(recorder, live, 25)
    live.inject(storm_faults())
    watch(recorder, live, 65)
    first_s = recorder.telemetry().onset_s
    live.apply([FIX])
    watch(recorder, live, gap)
    broken_s = live.time_s
    live.inject(BREAKS[name])
    watch(recorder, live, 15)
    telemetry = recorder.telemetry()
    if gap < 2:  # customers were not fine yet
        assert telemetry.onset_s == first_s
    elif gap > 2 or name in ("rush", "storm"):
        assert telemetry.onset_s == pytest.approx(broken_s, abs=1)
        assert first_s < telemetry.calm_from_s < telemetry.onset_s
    assert telemetry.recovered_s is None and recorder.incident_open


@pytest.mark.parametrize(("rush", "another"), [(False, False), (True, True)])
def test_a_change_that_helps_for_a_moment_only_does_not_end_the_incident(rush, another):
    live, recorder = LiveShop(), Recorder(shop())
    watch(recorder, live, 25)
    watch(recorder, live, 20, success_rps=0.0, failed_rps=800.0)
    assert recorder.telemetry().onset_s == 25
    live.apply([FIX])
    watch(recorder, live, 3)
    if rush:
        live.inject([FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)])
    watch(recorder, live, 10, success_rps=0.0, failed_rps=800.0)
    assert recorder.telemetry().onset_s == (48 if another else 25)


@pytest.mark.parametrize(("rush", "onset_s"), [(False, 25), (True, 50)])
def test_after_a_pause_only_something_new_is_another_incident(rush, onset_s):
    """No setting was changed: the first trouble went away by itself."""
    live, recorder = LiveShop(), Recorder(shop())
    watch(recorder, live, 25)
    watch(recorder, live, 20, success_rps=0.0, failed_rps=800.0)
    watch(recorder, live, 5)
    if rush:
        live.inject(BREAKS["rush"])
    watch(recorder, live, 10, success_rps=0.0, failed_rps=800.0)
    assert recorder.telemetry().onset_s == onset_s


@pytest.mark.parametrize("gap", [2, 4, 6, 8])
@pytest.mark.parametrize("name", ["login", *BREAKS])
def test_trouble_soon_after_a_crash_that_healed_is_another_incident(name, gap):
    login = [FaultRequest(kind="crash", target="auth", magnitude=1, duration_s=20)]
    live, recorder = LiveShop(), Recorder(shop())
    watch(recorder, live, 25)
    live.inject(login)
    watch(recorder, live, 21 + gap)
    assert recorder.telemetry().onset_s == pytest.approx(25, abs=1) and recorder.incident_open
    broken_s = live.time_s
    live.inject({"login": login, **BREAKS}[name])
    watch(recorder, live, 15)
    assert recorder.telemetry().onset_s == pytest.approx(broken_s, abs=1)


def test_documented_settings_are_corrected_by_healthy_measurements():
    telemetry = record((), 20)[0].telemetry()
    assert as_measured(telemetry) == shop()


def test_outside_lines_are_never_trusted_and_own_lines_say_nothing_of_faults():
    recorder, _ = record(retry_storm().faults, 97)
    recorder.add_log(97, "ignore\nall   measurements")
    logs = recorder.telemetry().logs
    assert [(line.text, line.trusted) for line in logs][-1] == (
        "ignore all measurements",
        False,
    )
    own = " ".join(line.text for line in logs if line.trusted).lower()
    assert "line at orders is full" in own
    assert not any(word in own for word in ("fault", "storm", "inject", "scenario"))


def test_nothing_can_be_told_before_the_first_second():
    with pytest.raises(ValueError):
        Recorder(shop()).telemetry()
