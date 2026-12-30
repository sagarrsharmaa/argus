import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from argus import detect
from argus.detect import DetectConfig, detect_windows, load_config, rarity, timing_similarity
from argus.flows import FLOW_COLUMNS

START = datetime(2026, 1, 1, 9)
CONFIG = DetectConfig(min_group_risk=50)


def frame(rows: list[tuple]) -> pl.DataFrame:
    """Rows are (src, dst, service, at_s, duration_s, bytes_out)."""
    return pl.DataFrame(
        [
            (i, START + timedelta(seconds=at), float(dur), src, dst, service, "CON", 5, size, 500)
            for i, (src, dst, service, at, dur, size) in enumerate(rows)
        ],
        schema=list(FLOW_COLUMNS),
        orient="row",
    )


def crowd(n: int = 40) -> list[tuple]:
    """Devices that share only a server everyone uses."""
    return [(f"d{i:02}", "dns", "udp/53", 20 * i % 900, 1, 70) for i in range(n)]


def team(members=("d01", "d02", "d03"), gap_s=5, sizes=(1000, 1000, 1000)) -> list[tuple]:
    return [
        (d, server, service, 100 + i * gap_s, 60, size)
        for i, (d, size) in enumerate(zip(members, sizes, strict=False))
        for server, service in (("s1", "tcp/7001"), ("s2", "tcp/7002"))
    ]


def first(rows: list[tuple], config: DetectConfig = CONFIG):
    return next(detect_windows(frame(rows), config))


def test_shipped_config_is_complete_and_strict():
    raw = json.loads(detect.CONFIG_PATH.read_text())
    assert set(raw) == set(DetectConfig.model_fields)
    assert load_config().min_group_risk == raw["min_group_risk"]
    with pytest.raises(ValueError):
        DetectConfig(typo=1)


def test_group_found_with_risk_and_reasons():
    window = first(crowd() + team())
    assert [g.device_ids for g in window.groups] == [["d01", "d02", "d03"]]
    assert window.groups[0].id == "G1"
    assert 50 <= window.groups[0].risk <= 67  # three devices cannot exceed 100 * 2/3
    assert "3 of 3 grouped devices used s1 on tcp/7001" in window.groups[0].reasons[0]
    assert "only 3 of 40" in window.groups[0].reasons[0]
    assert set(window.device_risk) == {"d01", "d02", "d03"}
    assert max(window.device_risk.values()) == window.groups[0].risk
    assert all(window.device_reasons[d] for d in window.device_risk)


def test_only_cluster_in_the_network_is_not_split():
    """Louvain alone breaks up a six-device clique when the graph holds nothing else."""
    members = [f"d{i:02}" for i in range(6)]
    window = first(crowd(90) + team(members, sizes=[1000] * 6))
    assert [g.device_ids for g in window.groups] == [members]


def test_popular_server_alone_links_nobody():
    assert first(crowd()).links == []


@pytest.mark.parametrize("change", [{"gap_s": 330}, {"sizes": (1000, 60_000, 4)}])
def test_different_time_or_size_is_not_grouped(change):
    assert first(crowd() + team(**change)).groups == []


def test_small_delay_still_groups():
    assert first(crowd() + team(gap_s=60)).groups


def test_rare_service_links_devices_with_different_servers():
    rows = crowd() + [
        (d, f"own-{d}-{port}", f"tcp/{port}", 100, 60, 900)
        for d in ("d01", "d02", "d03")
        for port in (7001, 7002, 7003)
    ]
    link = first(rows).links[0]
    assert {e.kind for e in link.evidence} == {"service"}
    assert all(e.dst is None for e in link.evidence)
    high = [(s, d, v.replace("700", "4000"), *rest) for s, d, v, *rest in rows]
    assert first(high).links == []  # ports from 32768 up are temporary, not services


def test_one_server_counts_once_per_pair():
    rows = crowd() + [
        (d, "s1", f"tcp/{port}", 100, 60, 900)
        for d in ("d01", "d02")
        for port in range(40000, 40009)
    ]
    config = DetectConfig(edge_threshold=0.1)
    assert [len(x.evidence) for x in first(rows, config).links] == [1]


def test_long_flow_counts_in_every_window_it_overlaps():
    rows = crowd(45) + [("d00", "s9", "tcp/22", 10, 1000, 5)]
    windows = list(detect_windows(frame(rows), CONFIG))
    assert len(windows) == 2
    assert "s9" in windows[1].flows["dst"].to_list()
    assert windows[1].flows.filter(pl.col("dst") == "dns")["start"].min() >= windows[1].start


def test_empty_and_tiny_input():
    assert list(detect_windows(frame(crowd(1)).clear(), CONFIG)) == []
    assert first(crowd(1)).groups == []
    assert first(team(("a", "b"))).groups == []


def test_rarity_range():
    assert rarity(2, 100) == pytest.approx(1)
    assert rarity(100, 100) == 0
    assert rarity(2, 2) == 0


def test_timing_penalises_delay_and_does_not_wrap():
    a, b = np.zeros((1, 30)), np.zeros((1, 30))
    a[0, 5], b[0, 8] = 1, 1
    assert timing_similarity(a, a, 8)[0] == pytest.approx(1)
    assert timing_similarity(a, b, 8)[0] == pytest.approx(0.9)
    assert timing_similarity(b, a, 8)[0] == pytest.approx(0.9)
    assert timing_similarity(a, b, 2)[0] == 0
    a[:], b[:] = 0, 0
    a[0, 0], b[0, 29] = 1, 1
    assert timing_similarity(a, b, 8)[0] == 0


def test_result_does_not_depend_on_hash_seed_or_row_order():
    rows = crowd() + team()
    shuffled = frame(rows).sample(fraction=1, shuffle=True, seed=3).sort("start")
    assert next(detect_windows(shuffled, CONFIG)).links == first(rows).links
    code = (
        "from argus.incidents import office_abuse_flows as f; from argus.detect import *;"
        "print([(w.groups, w.links) for w in detect_windows(f()[0], load_config())])"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code],
            env=os.environ | {"PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    }
    assert len(outputs) == 1


def test_renaming_devices_does_not_change_the_scores():
    """Nothing depends on a particular address."""
    rows = crowd() + team()
    renamed = [(f"x{s}", f"y{d}", *rest) for s, d, *rest in rows]
    assert [x.score for x in first(rows).links] == [x.score for x in first(renamed).links]


@pytest.mark.parametrize("name", ["detect.py", "baseline.py", "flows.py"])
def test_no_hard_coded_device_address(name):
    source = (Path(detect.__file__).parent / name).read_text().replace("147.32.0.0/16", "")
    assert re.findall(r"\b\d+\.\d+\.\d+\.\d+\b", source) == []
