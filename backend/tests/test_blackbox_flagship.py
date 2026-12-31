import time
from itertools import combinations

import pytest

from blackbox.config import Fault, Mitigation, Scenario
from blackbox.engine import Simulation, simulate
from blackbox.flagship import FAULT_END_S, PAYMENT_LOSS, REDIS_LATENCY, TRAFFIC, retry_storm, shop
from blackbox.score import _worst_average, classify, compare, score

FAULTS = (TRAFFIC, REDIS_LATENCY, PAYMENT_LOSS)


@pytest.fixture(scope="module")
def storm():
    return simulate(retry_storm())


def test_healthy_before_the_faults(storm):
    assert all(row.failed_rps < 1e-3 for row in storm.users[:300])
    assert all(rows[299].status == "healthy" for rows in storm.services.values())


@pytest.mark.parametrize("fault", FAULTS, ids=lambda f: f.kind)
def test_each_fault_alone_is_survived(fault):
    found = score(simulate(retry_storm((fault,))))
    assert found.severity in ("harmless", "localized", "degraded")
    assert found.recovery_s is not None and found.recovery_s < 10


@pytest.mark.parametrize("faults", list(combinations(FAULTS, 2)))
def test_two_faults_are_survived(faults):
    found = score(simulate(retry_storm(faults)))
    assert found.severity in ("harmless", "localized", "degraded")


def test_all_three_collapse_and_stay_down_after_the_faults_end(storm):
    found = score(storm)
    assert found.severity == "catastrophic"
    assert found.recovery_s is None
    assert found.final_failed_pct > 50
    orders = storm.edges["gateway->orders"][-1]
    assert orders.retry_rps > orders.calls_rps  # most of the load is retries


def test_nothing_is_broken_any_more_yet_it_stays_down(storm):
    """The same system, the same load, no faults: only the history differs."""
    fresh = simulate(retry_storm(()))
    assert storm.users[-1].offered_rps == fresh.users[-1].offered_rps
    assert storm.services["payments"][-1].latency_ms == pytest.approx(
        fresh.services["payments"][-1].latency_ms
    )
    assert storm.users[-1].success_rps < 0.5 * fresh.users[-1].success_rps


def test_without_retries_the_system_recovers():
    config = shop()
    for edge in config.edges:
        config = config.changed(edge.key, {"attempts": 1})
    scenario = Scenario(config=config, faults=FAULTS, duration_s=240)
    found = score(simulate(scenario))
    assert found.recovery_s is not None and found.recovery_s < 30
    assert found.final_failed_pct < 1


def test_turning_retries_off_after_the_collapse_ends_it():
    snapshot = Simulation(retry_storm()).run(120).snapshot()
    off = Mitigation(
        kind="retry_policy", target="gateway->orders", at_s=120, changes={"attempts": 1}
    )
    found = score(Simulation.resume(snapshot, [off]).run().result())
    assert found.recovery_s is not None
    assert 120 - FAULT_END_S < found.recovery_s < 120 - FAULT_END_S + 30


def test_half_the_tick_gives_the_same_story(storm):
    whole = score(storm)
    half = score(simulate(retry_storm().model_copy(update={"tick_ms": 50.0})))
    assert half.severity == whole.severity
    assert half.recovery_s == whole.recovery_s
    assert half.affected == whole.affected
    assert half.failed_pct == pytest.approx(whole.failed_pct, abs=0.5)
    assert half.latency_increase == pytest.approx(whole.latency_increase, rel=0.01)


def test_one_run_is_fast():
    # About 90 ms on a laptop. The limit is loose so that a busy machine does not fail it.
    started = time.perf_counter()
    simulate(retry_storm())
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    ("failed", "final", "slowdown", "sick", "spread", "expected"),
    [
        (0.0, 0.0, 1.0, False, False, "harmless"),
        (0.009, 0.0, 1.99, False, False, "harmless"),
        (0.0, 0.0, 1.0, True, True, "localized"),
        (0.01, 0.0, 1.0, False, False, "degraded"),
        (0.0, 0.0, 2.0, False, False, "degraded"),
        (0.1, 0.0, 1.0, True, False, "degraded"),
        (0.09, 0.0, 1.0, True, True, "degraded"),
        (0.1, 0.0, 1.0, True, True, "cascading"),
        (0.5, 0.0, 1.0, False, False, "catastrophic"),
        (0.2, 0.5, 1.0, False, False, "catastrophic"),
    ],
)
def test_severity_thresholds(failed, final, slowdown, sick, spread, expected):
    assert classify(failed, final, slowdown, sick, spread) == expected


def test_score_of_a_crash():
    crash = Fault(kind="crash", target="payments", start_s=20, end_s=40)
    config = shop().changed("gateway->orders", {"attempts": 1})
    found = score(simulate(Scenario(config=config, faults=(crash,), duration_s=90)))
    # Down for 20 of the 70 seconds that count, plus the time to work off the line.
    assert 100 * 20 / 70 < found.failed_pct < 100 * 25 / 70
    assert found.affected == ("gateway", "orders", "payments")
    assert found.blast_radius_pct == pytest.approx(100 * 2 / 6)
    assert found.spread_path == ("payments", "orders", "gateway")
    assert found.spread_depth == 2
    assert found.severity == "cascading"
    assert 0 < found.recovery_s < 10


def test_the_storm_spreads_from_the_faults_to_orders_to_the_gateway(storm):
    assert score(storm).spread_path == ("redis", "orders", "gateway")
    orders = storm.services["orders"][-1]
    assert orders.status == "saturated"
    assert storm.edges["gateway->orders"][-1].wasted_rps > 0.9 * orders.throughput_rps


def test_worst_average_finds_the_worst_stretch():
    assert _worst_average([1, 1, 5, 7, 1, 1], 2) == 6
    assert _worst_average([1, 3], 10) == 2


def fork(*changes: Mitigation):
    snapshot = Simulation(retry_storm()).run(120).snapshot()
    return Simulation.resume(snapshot, changes, duration_s=240).run().result()


def test_a_working_fix_scores_better_than_doing_nothing(storm):
    off = Mitigation(
        kind="retry_policy", target="gateway->orders", at_s=120, changes={"attempts": 1}
    )
    found = compare({"nothing": storm, "retries off": fork(off)}, since_s=120)
    assert found["nothing"].severity == "catastrophic"
    assert found["nothing"].failed_pct > 99 and found["nothing"].recovery_s is None
    fixed = found["retries off"]
    assert fixed.failed_pct < 5 and fixed.severity == "degraded"
    assert 0 < fixed.recovery_s < 10  # counted from the change


def test_only_equal_periods_can_be_compared(storm):
    short = Simulation(retry_storm()).run(150).result()
    with pytest.raises(ValueError, match="same period"):
        compare({"long": storm, "short": short}, since_s=120)


def test_a_short_good_spell_is_not_a_recovery():
    again = Fault(kind="crash", target="payments", start_s=60, end_s=62)
    slow = Fault(kind="crash", target="payments", start_s=20, end_s=22)
    config = shop().changed("gateway->orders", {"attempts": 1})
    result = simulate(Scenario(config=config, faults=(slow, again), duration_s=100))
    assert score(result, since_s=30).recovery_s > 30


def test_no_recovery_is_claimed_when_the_faults_outlast_the_run():
    slow = Fault(kind="latency", target="auth", magnitude=5, start_s=20, end_s=100)
    found = score(simulate(Scenario(config=shop(), faults=(slow,), duration_s=60)))
    assert found.recovery_s is None


def test_score_of_a_run_without_faults():
    found = score(simulate(Scenario(config=shop(), duration_s=5)))
    assert found.severity == "harmless" and found.recovery_s == 0
    assert found.affected == () and found.blast_radius_pct == 0
