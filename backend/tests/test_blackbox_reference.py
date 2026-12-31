"""The flow model against an independent simulation of single requests."""

import pytest

from blackbox.config import Scenario
from blackbox.engine import simulate
from blackbox.experiments import (
    ENTRY_CALL,
    FIX_S,
    FIXES,
    TABLES,
    fixed,
    main,
    single,
    storm_with,
)
from blackbox.flagship import FAULT_END_S, FAULT_START_S, PAYMENT_LOSS, REDIS_LATENCY, retry_storm
from blackbox.reference import follow_requests
from blackbox.score import score

RUNS = {
    "storm": retry_storm(),
    "two faults": retry_storm((REDIS_LATENCY, PAYMENT_LOSS)),
    "1 attempt": storm_with(ENTRY_CALL, attempts=1),
    "2 attempts": storm_with(ENTRY_CALL, attempts=2),
    "line 100": storm_with("orders", queue=100),
    "line 500": storm_with("orders", queue=500),
    "payments down": single("crash", "payments", 1, FAULT_START_S + 20),
}
CHECKED_FIXES = (
    *("Attempts 3 to 2", "Attempts 3 to 1", "Backoff 100 ms to 1 s", "Retry budget 10%"),
    *("Orders replicas 4 to 5", "Orders replicas 4 to 6", "Orders line 1,000 to 100"),
    *("Gateway admits 600/s", "Gateway admits 400/s for 15 s"),
)


def agree(scenario: Scenario, since_s: float, ends_s: float) -> None:
    ours = score(simulate(scenario), None if since_s == FAULT_START_S else since_s)
    theirs = follow_requests(scenario)
    assert ours.failed_pct == pytest.approx(theirs.failed_pct(since_s), abs=4)
    recovery_s = theirs.recovery_s(ends_s)
    assert (ours.recovery_s is None) == (recovery_s is None)
    if recovery_s is not None:
        assert ours.recovery_s == pytest.approx(recovery_s, abs=6)


@pytest.mark.parametrize("name", RUNS)
def test_both_simulations_agree_on_the_outcome(name):
    ends_s = max(fault.end_s for fault in RUNS[name].faults)
    agree(RUNS[name], FAULT_START_S, ends_s)


@pytest.mark.parametrize("name", CHECKED_FIXES)
def test_both_simulations_agree_on_the_fixes(name):
    agree(fixed(FIXES[name]), FIX_S, FIX_S)


def test_the_reference_shows_what_first_come_first_served_costs():
    """Known limit: served in random order, the same storm ends by itself."""
    assert follow_requests(retry_storm()).recovery_s(FAULT_END_S) is None
    assert follow_requests(retry_storm(), order="random").recovery_s(FAULT_END_S) is not None


def test_the_reference_refuses_what_it_does_not_model():
    with pytest.raises(ValueError, match="circuit_breaker"):
        follow_requests(fixed(FIXES["Breaker on gateway to orders"]))


def test_the_tables_can_be_printed(capsys):
    main(["ticks"])
    assert "| 100 ms |" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="unknown table"):
        main(["nothing"])
    assert "fixes" in TABLES
