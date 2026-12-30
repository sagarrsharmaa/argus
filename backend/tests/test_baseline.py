import polars as pl
import pytest

from argus.baseline import device_features, rank_devices


def flow(src: str, **changes) -> dict:
    row = {
        "src": src,
        "dst": "198.51.100.1",
        "service": "tcp/443",
        "state": "FSPA_FSPA",
        "duration_s": 1.0,
        "packets": 10,
        "bytes_out": 500,
        "bytes_in": 5000,
    }
    return row | changes


@pytest.fixture
def window() -> pl.DataFrame:
    rows = [flow(f"10.0.0.{i}", bytes_out=500 + i) for i in range(1, 30)]
    rows += [
        flow("10.0.0.99", dst=f"203.0.113.{i}", service="icmp", bytes_out=90000, bytes_in=0)
        for i in range(50)
    ]
    return pl.DataFrame(rows)


def test_flags_exactly_the_budget_and_finds_an_obvious_outlier(window):
    result = rank_devices(window, 3)
    assert sum(r.flagged for r in result.values()) == 3
    assert result["10.0.0.99"].rank == 1
    assert sorted(r.rank for r in result.values()) == list(range(1, 31))
    assert {r.of for r in result.values()} == {30}


def test_does_not_depend_on_row_order(window):
    assert rank_devices(window, 3) == rank_devices(window.sample(fraction=1, shuffle=True), 3)


@pytest.mark.parametrize(("budget", "flagged"), [(0, 0), (30, 30), (500, 30)])
def test_budget_limits(window, budget, flagged):
    assert sum(r.flagged for r in rank_devices(window, budget).values()) == flagged


def test_empty_window_single_device_and_bad_budget(window):
    assert rank_devices(window.clear(), 2) == {}
    assert rank_devices(pl.DataFrame([flow("10.0.0.1")]), 1)["10.0.0.1"].flagged
    with pytest.raises(ValueError):
        rank_devices(window, -1)


def test_failed_fraction_counts_silence_and_refusals():
    rows = [
        flow("a"),
        flow("a", bytes_in=0, state="S_"),
        flow("a", bytes_in=60, state="S_RA"),
        flow("a", state="SRPA_SPA"),
    ]
    assert device_features(pl.DataFrame(rows))["failed_fraction"].to_list() == [0.5]
