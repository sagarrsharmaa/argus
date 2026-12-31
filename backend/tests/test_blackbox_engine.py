import math
from itertools import pairwise

import pytest

from blackbox.config import CircuitBreaker, Edge, Fault, Mitigation, Scenario, Service, SystemConfig
from blackbox.engine import Simulation, simulate
from blackbox.flagship import retry_storm, shop
from blackbox.metrics import Result, health

START, END = 10.0, 30.0


def fault(kind: str, target: str, magnitude: float = 1.0, **extra) -> Fault:
    return Fault(kind=kind, target=target, magnitude=magnitude, start_s=START, end_s=END, **extra)


def run(*faults: Fault, duration_s: float = 60.0, **extra) -> Result:
    return simulate(Scenario(config=shop(), faults=faults, duration_s=duration_s, **extra))


def at(result: Result, name: str, time_s: float):
    rows = result.services.get(name) or result.edges.get(name) or result.users
    return rows[round(time_s * 1000 / result.scenario.tick_ms)]


def pair(rps: float = 100, breaker: CircuitBreaker | None = None, **edge) -> SystemConfig:
    """A front service that calls one back service."""
    return SystemConfig(
        rps=rps,
        services=(
            Service(name="front", workers=1000, queue=100, latency_ms=10),
            Service(name="back", workers=20, queue=100, latency_ms=50),
        ),
        edges=(
            Edge(caller="users", callee="front", timeout_ms=5000),
            Edge(caller="front", callee="back", timeout_ms=500, breaker=breaker, **edge),
        ),
    )


EXTREME = {
    "crash_all": tuple(
        fault("crash", name) for name in ("gateway", "auth", "orders", "payments", "postgres")
    ),
    "flood": (fault("traffic", "users", 1000),),
    "no_traffic": (fault("traffic", "users", 0),),
    "frozen": (fault("latency", "postgres", 1e9), fault("latency", "orders->redis", 1e9)),
    "all_lost": (fault("packet_loss", "payments", 1), fault("packet_loss", "gateway->auth", 1)),
    "no_pool": (fault("pool", "orders->postgres", 1), fault("cache_failure", "redis", 1)),
    "no_workers": (fault("capacity", "orders", 1), fault("error_rate", "gateway", 1)),
}


def test_same_scenario_gives_the_same_result():
    assert simulate(retry_storm()) == simulate(retry_storm())


@pytest.mark.parametrize("faults", [retry_storm().faults, *EXTREME.values()])
def test_every_request_ends_as_success_failure_or_open(faults):
    result = run(*faults, duration_s=120)
    for ledger in (result.user_ledger, *result.service_ledgers.values()):
        ended = ledger.succeeded + ledger.failed + ledger.open
        assert ended == pytest.approx(ledger.entered, rel=1e-9, abs=1e-6)
    offered = sum(row.offered_rps for row in result.users) * 0.1
    assert result.user_ledger.entered == pytest.approx(offered)


def test_load_that_leaves_a_caller_arrives_at_the_callee():
    result = run(*retry_storm().faults)
    calls = result.edges["orders->payments"]
    for i, lost in ((50, 0.0), (290, 0.0), (500, 0.05)):
        arrived = result.services["payments"][i].arrival_rps
        assert arrived == pytest.approx(calls[i].attempts_rps * (1 - lost / 2))


@pytest.mark.parametrize("name", EXTREME)
def test_extreme_faults_never_give_nan_or_negative_values(name):
    result = run(*EXTREME[name])
    tables = [result.users, *result.services.values(), *result.edges.values()]
    for row in (row for table in tables for row in table):
        for field, value in zip(row._fields, row, strict=True):
            if isinstance(value, float):
                assert math.isfinite(value) and value >= 0, (field, value)
            if field.endswith("_rate") or field == "utilization":
                assert value <= 1 + 1e-9, (field, value)


def test_without_faults_nothing_changes_and_nothing_fails():
    result = run()
    assert at(result, "users", 5) == pytest.approx(at(result, "users", 59))
    assert at(result, "users", 59).success_rps == pytest.approx(800)
    assert result.user_ledger.failed == pytest.approx(0, abs=1e-3)
    assert all(rows[-1].status == "healthy" for rows in result.services.values())


def test_littles_law_holds_in_steady_state():
    # The second case has a standing queue: the storm after its faults have ended.
    for result in (run(), simulate(retry_storm())):
        for rows in result.services.values():
            row = rows[-1]
            inside = row.in_flight + row.queue
            assert inside == pytest.approx(row.throughput_rps * row.latency_ms / 1000, rel=1e-6)


def test_a_slow_callee_holds_workers_and_connections_of_its_caller():
    result = run(fault("latency", "postgres", 100), fault("traffic", "users", 0.25))
    before, during = at(result, "orders", 5), at(result, "orders", 29)
    assert during.in_flight / during.throughput_rps > 1.8 * before.in_flight / before.throughput_rps
    calls = at(result, "orders->postgres", 29)
    assert calls.pool_in_use == pytest.approx(calls.attempts_rps * calls.latency_ms / 1000)


def test_a_timed_out_call_is_still_worked_on():
    config = pair(rps=20)
    slow = Fault(kind="latency", target="back", magnitude=5000, start_s=5, end_s=60)
    result = simulate(Scenario(config=config, faults=(slow,), duration_s=60))
    assert at(result, "front->back", 50).attempt_failure_rate > 0.99
    assert at(result, "back", 50).throughput_rps > 0
    assert at(result, "back", 50).utilization == pytest.approx(1)


def test_a_full_queue_turns_requests_away():
    result = simulate(Scenario(config=pair(rps=1000), duration_s=30))
    back = result.services["back"][-1]
    assert back.queue == pytest.approx(100)
    assert back.throughput_rps == pytest.approx(400, rel=0.01)
    assert back.error_rate == pytest.approx(1 - 400 / back.arrival_rps, rel=0.01)


def test_retries_add_load_and_a_budget_limits_it():
    loss = Fault(kind="packet_loss", target="back", magnitude=0.5, start_s=5, end_s=60)

    def attempts(**edge) -> float:
        scenario = Scenario(config=pair(**edge), faults=(loss,), duration_s=60)
        return simulate(scenario).edges["front->back"][-1].attempts_rps

    assert attempts() == pytest.approx(100)
    assert attempts(attempts=3) == pytest.approx(100 * (1 + 0.5 + 0.25), rel=0.01)
    assert attempts(attempts=3, retry_budget=0.1) == pytest.approx(110, rel=0.01)


def test_backoff_delays_the_retry():
    loss = Fault(kind="packet_loss", target="back", magnitude=1, start_s=10, end_s=60)

    def early_retries(backoff_ms: float) -> float:
        config = pair(attempts=2, backoff_ms=backoff_ms)
        rows = simulate(Scenario(config=config, faults=(loss,), duration_s=60)).edges["front->back"]
        assert rows[-1].retry_rps == pytest.approx(100, rel=0.01)
        return sum(row.retry_rps for row in rows[100:120])

    assert early_retries(5000) < 0.5 * early_retries(0)


def all_lost(**edge) -> Result:
    loss = Fault(kind="packet_loss", target="back", magnitude=1, start_s=5, end_s=60)
    return simulate(Scenario(config=pair(**edge), faults=(loss,), duration_s=60))


def test_a_retry_waits_for_the_timeout_first():
    result = all_lost(attempts=2)
    # 100 calls a second, each open for two timeouts of half a second.
    assert result.edges["front->back"][-1].pending == pytest.approx(100, rel=0.001)


def test_backoff_doubles_with_every_attempt():
    result = all_lost(attempts=3, backoff_ms=100)
    open_s = 3 * 0.5 + 0.1 + 0.2
    assert result.edges["front->back"][-1].pending == pytest.approx(100 * open_s, rel=0.001)
    assert result.services["front"][-1].latency_ms == pytest.approx(10 + 1000 * open_s)


def test_a_good_answer_takes_the_response_time():
    calls = simulate(Scenario(config=pair(), duration_s=20)).edges["front->back"][-1]
    assert calls.pending == pytest.approx(100 * 0.051, rel=0.001)


def test_the_wait_in_a_full_line_is_certain_and_only_the_work_varies():
    # 100 waiting requests at 400 a second: everybody waits 250 ms.
    def late(timeout_ms: float) -> float:
        config = pair(rps=1000).changed("front->back", {"timeout_ms": timeout_ms})
        return simulate(Scenario(config=config, duration_s=30)).edges["front->back"][-1]

    assert late(250).timeout_rate == 1
    assert late(250 + 51).timeout_rate == pytest.approx(0.433, abs=0.001)
    assert late(1000).timeout_rate < 1e-6


def test_calls_that_nobody_waits_for_are_counted_as_wasted():
    config = pair(rps=1000).changed("front->back", {"timeout_ms": 250})
    result = simulate(Scenario(config=config, duration_s=30))
    assert result.edges["front->back"][-1].wasted_rps == pytest.approx(400, rel=0.01)
    healthy = simulate(Scenario(config=pair(), duration_s=30))
    assert healthy.edges["front->back"][-1].wasted_rps == pytest.approx(0, abs=1e-3)
    # Half of the lost calls are lost on the way back, after the work was done.
    loss = Fault(kind="packet_loss", target="back", magnitude=0.5, start_s=5, end_s=30)
    lossy = simulate(Scenario(config=pair(), faults=(loss,), duration_s=30))
    assert lossy.edges["front->back"][-1].wasted_rps == pytest.approx(25, rel=0.01)


def test_a_rate_limit_turns_the_rest_away():
    config = pair().changed("back", {"rate_limit_rps": 40})
    back = simulate(Scenario(config=config, duration_s=30)).services["back"][-1]
    assert back.throughput_rps == pytest.approx(40)
    assert back.error_rate == pytest.approx(0.6)


def test_a_full_connection_pool_makes_callers_wait_and_then_give_up():
    result = simulate(Scenario(config=pair(pool=2, pool_timeout_ms=800), duration_s=60))
    calls = result.edges["front->back"][-1]
    connected_rps = 2 / 0.051
    refused = 1 - connected_rps / 100
    assert calls.pool_in_use == pytest.approx(2)
    assert calls.pool_waiting == pytest.approx(0.8 * connected_rps, rel=0.01)
    assert calls.attempt_failure_rate == pytest.approx(refused, rel=0.01)
    assert calls.latency_ms == pytest.approx(refused * 800 + (1 - refused) * 851, rel=0.01)


def test_the_retry_budget_counts_for_the_outcome_too():
    loss = Fault(kind="packet_loss", target="back", magnitude=0.5, start_s=5, end_s=60)
    config = pair(attempts=3, retry_budget=0.1)
    result = simulate(Scenario(config=config, faults=(loss,), duration_s=60))
    # 110 attempts a second, half of them work.
    assert result.edges["front->back"][-1].call_failure_rate == pytest.approx(0.45, abs=0.005)
    assert result.users[-1].failed_rps == pytest.approx(45, rel=0.02)


def test_a_breaker_blocks_retries_as_well():
    rule = CircuitBreaker(window_s=2, open_s=5, half_open_s=1, probe_ratio=0.1)
    loss = Fault(kind="packet_loss", target="back", magnitude=0.6, start_s=5, end_s=60)
    config = pair(attempts=3, breaker=rule)
    result = simulate(Scenario(config=config, faults=(loss,), duration_s=60))
    states = result.edges["front->back"]
    for before, row in pairwise(states):
        assert row.retry_rps <= row.attempts_rps
        if before.breaker == "open":
            assert row.attempts_rps == row.retry_rps == 0
            assert row.call_failure_rate == 1
        if before.breaker == "half_open":
            again = 0.1 * 0.6  # let through, and failed
            works = 0.1 * 0.4 * (1 + again + again**2)
            assert row.call_failure_rate == pytest.approx(1 - works, abs=1e-4)
            assert row.attempts_rps - row.retry_rps == pytest.approx(10)
    assert {"open", "half_open"} <= {row.breaker for row in states}


@pytest.mark.parametrize("victim", ["gateway", "orders"])
@pytest.mark.parametrize("down_s", [0.5, 10])
def test_a_crash_with_a_full_line_loses_the_same_requests_for_users_and_service(victim, down_s):
    slow = Fault(kind="capacity", target=victim, magnitude=0.98, start_s=5, end_s=20)
    crash = Fault(kind="crash", target=victim, start_s=20, end_s=20 + down_s)
    scenario = Scenario(config=shop(), faults=(slow, crash), duration_s=60)
    result = simulate(scenario)
    assert result.services[victim][198].queue > 1000
    users, gateway = result.user_ledger, result.service_ledgers["gateway"]
    assert users.failed > 2500
    assert users.succeeded == pytest.approx(gateway.succeeded, abs=40)
    assert users.failed == pytest.approx(gateway.failed, abs=40)


@pytest.mark.parametrize(
    ("errors", "slowdown", "waits", "expected"),
    [
        (0, 1, 0, "healthy"),
        (0.009, 1.9, 0.9, "healthy"),
        (0.01, 1, 0, "degraded"),
        (0, 2, 0, "degraded"),
        (0.2, 21, 20, "saturated"),
        (0.5, 1, 0, "critical"),
        (0.5, 21, 20, "critical"),
    ],
)
def test_health(errors, slowdown, waits, expected):
    assert health(errors, slowdown, waits) == expected


@pytest.mark.parametrize("target", ["redis", "postgres", "payments", "orders->payments"])
def test_more_latency_never_helps(target):
    others = (fault("traffic", "users", 1.3), fault("packet_loss", "payments", 0.05))
    failed, waits = [], []
    for ms in (0, 20, 50, 100, 200, 400, 800):
        result = run(*others, fault("latency", target, ms))
        failed.append(result.user_ledger.failed)
        waits.append(at(result, "orders", 29).latency_ms)
    assert all(b >= a - 1e-6 * (1 + a) for a, b in pairwise(failed))
    # An order that fails at the database skips its payment, which frees the worker a bit earlier.
    assert all(b >= a * (1 - 1e-3) for a, b in pairwise(waits))


def test_traffic_fault():
    result = run(fault("traffic", "users", 1.5))
    assert at(result, "users", 9.9).offered_rps == 800
    assert at(result, "users", 10).offered_rps == pytest.approx(1200)
    assert at(result, "users", 30).offered_rps == 800


def test_latency_fault_on_a_service_and_on_a_call():
    on_service = run(fault("latency", "auth", 40))
    assert at(on_service, "auth", 20).latency_ms == pytest.approx(50)
    on_call = run(fault("latency", "gateway->auth", 40))
    assert at(on_call, "auth", 20).latency_ms == pytest.approx(10)
    assert at(on_call, "gateway->auth", 20).latency_ms == pytest.approx(51, rel=0.01)


def test_packet_loss_fault():
    result = run(fault("packet_loss", "payments", 0.2))
    calls = at(result, "orders->payments", 20)
    assert calls.attempt_failure_rate == pytest.approx(0.2, abs=1e-3)
    assert calls.call_failure_rate == pytest.approx(0.2**3, abs=1e-3)


def test_capacity_fault():
    result = run(fault("capacity", "auth", 0.95))
    assert at(result, "auth", 5).status == "healthy"
    assert at(result, "auth", 29).throughput_rps == pytest.approx(500, rel=0.01)
    assert at(result, "auth", 29).queue > 0


def test_pool_fault():
    result = run(fault("pool", "orders->postgres", 0.95))
    calls = at(result, "orders->postgres", 29)
    assert calls.pool_size == pytest.approx(4)
    assert calls.pool_waiting > 0
    assert at(result, "postgres", 29).in_flight < 4


def test_crash_fault_and_restart():
    result = run(fault("crash", "payments"))
    during = at(result, "payments", 20)
    assert during.status == "down" and during.throughput_rps == 0 and during.in_flight == 0
    assert at(result, "users", 20).success_rps == pytest.approx(0, abs=1)
    assert at(result, "payments", 59).status == "healthy"


def test_crash_of_a_degradable_service_does_not_fail_users():
    result = run(fault("crash", "notifications"))
    assert at(result, "notifications", 20).status == "down"
    assert result.user_ledger.failed == pytest.approx(0, abs=1e-3)


def test_error_rate_fault():
    result = run(fault("error_rate", "postgres", 0.3))
    assert at(result, "postgres", 20).error_rate == pytest.approx(0.3)
    assert at(result, "orders", 20).error_rate > 0.05


@pytest.mark.parametrize(
    "broken", [fault("cache_failure", "redis"), fault("crash", "redis")], ids=lambda f: f.kind
)
def test_without_the_cache_every_lookup_lands_on_the_database(broken):
    result = run(broken)
    # One write per order, plus a read for the tenth of lookups that miss, or for all of them.
    assert at(result, "postgres", 5).arrival_rps == pytest.approx(800 * 1.1, rel=0.01)
    assert at(result, "postgres", 20).arrival_rps == pytest.approx(800 * 2, rel=0.01)


def test_a_deploy_changes_settings_is_logged_and_can_be_rolled_back():
    deploy = fault("deploy", "orders", changes={"latency_ms": 60})
    rollback = Mitigation(kind="rollback", target="orders", at_s=20)
    scenario = Scenario(config=shop(), faults=(deploy,), mitigations=(rollback,), duration_s=60)
    result = simulate(scenario)
    normal = at(result, "orders", 5).latency_ms
    assert at(result, "orders", 15).latency_ms == pytest.approx(normal + 40)
    assert at(result, "orders", 25).latency_ms == pytest.approx(normal)
    assert [(e.time_s, e.kind, e.target) for e in result.events][:2] == [
        (10, "deploy", "orders"),
        (20, "rollback", "orders"),
    ]


def test_injected_faults_are_not_in_the_operators_event_log():
    assert run(*retry_storm().faults).events == []


def test_breaker_opens_probes_and_closes():
    rule = CircuitBreaker(window_s=2, open_s=5, half_open_s=1, probe_ratio=0.1)
    down = Fault(kind="crash", target="back", start_s=10, end_s=20)
    config = pair(breaker=rule)
    rows = simulate(Scenario(config=config, faults=(down,), duration_s=40)).edges["front->back"]
    states = [rows[0].breaker]
    for row in rows:
        if row.breaker != states[-1]:
            states.append(row.breaker)
    # Two probes while the service is still down fail and open it again.
    assert states == ["closed", *["open", "half_open"] * 2, "closed"]
    opened = next(i for i, row in enumerate(rows) if row.breaker == "open")
    assert 101 <= opened <= 120
    assert all(row.breaker == "open" for row in rows[opened : opened + 50])
    assert rows[opened + 50].breaker == "half_open"
    let_through = {"closed": 1.0, "open": 0.0, "half_open": 0.1}
    for before, row in pairwise(rows):
        assert row.attempts_rps == pytest.approx(100 * let_through[before.breaker])


def test_breaker_stays_closed_below_its_minimum_of_calls():
    rule = CircuitBreaker(window_s=2, min_calls=500)
    down = Fault(kind="crash", target="back", start_s=10, end_s=20)
    result = simulate(Scenario(config=pair(breaker=rule), faults=(down,), duration_s=40))
    assert {row.breaker for row in result.edges["front->back"]} == {"closed"}


@pytest.mark.parametrize("cut_s", [0, 15.3, 30, 45, 120])
def test_going_on_from_a_snapshot_equals_one_long_run(cut_s):
    breaker = {"breaker": CircuitBreaker().model_dump()}
    mitigation = Mitigation(
        kind="circuit_breaker", target="gateway->orders", at_s=40, changes=breaker
    )
    scenario = retry_storm().model_copy(update={"mitigations": (mitigation,)})
    snapshot = Simulation(scenario).run(cut_s).snapshot()
    assert Simulation.resume(snapshot).run().result() == simulate(scenario)


def test_a_fork_does_not_touch_the_original():
    original = Simulation(retry_storm()).run(120)
    snapshot = original.snapshot()
    before = original.result()
    fix = Mitigation(
        kind="retry_policy", target="gateway->orders", at_s=120, changes={"attempts": 1}
    )
    fork = Simulation.resume(snapshot, [fix]).run().result()
    assert original.result() == before
    assert original.snapshot() == snapshot
    assert original.run().result() == simulate(retry_storm())
    assert fork.users[:1200] == before.users
    assert fork.users[-1].failed_rps < 1 < before.users[-1].failed_rps


def test_nothing_handed_out_can_change_the_original():
    deploy = fault("deploy", "orders", changes={"latency_ms": 60})
    fix = Mitigation(kind="scale_out", target="orders", at_s=12, changes={"replicas": 5})
    scenario = Scenario(config=shop(), faults=(deploy,), mitigations=(fix,), duration_s=40)
    expected = simulate(scenario)
    original = Simulation(scenario).run(15)
    snapshot = original.snapshot()
    fork = Simulation.resume(snapshot)
    for shared in (scenario, fork.scenario, original.result().scenario, original.result().events):
        items = shared if isinstance(shared, list) else (*shared.faults, *shared.mitigations)
        for item in items:
            item.changes["queue"] = 1
    assert Simulation.resume(snapshot).run().result() == expected
    assert original.run().result() == expected


def test_a_fork_cannot_change_the_past():
    snapshot = Simulation(retry_storm()).run(50).snapshot()
    late = Mitigation(kind="scale_out", target="orders", at_s=40, changes={"replicas": 8})
    with pytest.raises(ValueError, match="before the snapshot"):
        Simulation.resume(snapshot, [late])


def test_scaling_out_brings_more_connections_too():
    more = Mitigation(kind="scale_out", target="orders", at_s=10, changes={"replicas": 8})
    result = simulate(Scenario(config=shop(), mitigations=(more,), duration_s=20))
    assert at(result, "orders->postgres", 5).pool_size == 80
    assert at(result, "orders->postgres", 15).pool_size == 160


@pytest.mark.parametrize(
    "bad",
    [
        lambda: fault("packet_loss", "payments", 1.5),
        lambda: fault("deploy", "orders"),
        lambda: fault("traffic", "orders", 2),
        lambda: Fault(kind="crash", target="orders", start_s=5, end_s=5),
        lambda: Mitigation(kind="scale_out", target="orders", at_s=1, changes={"pool": 3}),
        lambda: run(fault("crash", "nowhere")),
        lambda: run(fault("pool", "gateway->auth", 0.5)),
        lambda: run(fault("deploy", "orders", changes={"wrokers": 3})),
        lambda: pair(fallback_for="front"),
        lambda: SystemConfig(
            rps=1,
            services=shop().services,
            edges=(*shop().edges, Edge(caller="postgres", callee="orders", timeout_ms=1)),
        ),
    ],
)
def test_impossible_input_is_rejected(bad):
    with pytest.raises(ValueError):
        bad()
