import json
from datetime import datetime
from types import SimpleNamespace

import polars as pl
import pytest

from argus import eval_detection as ev
from argus.schemas import Group

TRUTH = {"b1": "bot", "b2": "bot", "n1": "normal", "n2": "normal"}
DEVICES = {"u1": 1, "u2": 2, "b1": 3, "n1": 4, "b2": 5}  # device -> baseline rank


def group(*devices: str) -> Group:
    return Group(id="G", device_ids=list(devices), risk=50, reasons=[])


def test_summary_counts_distinct_devices_and_separates_background():
    windows = [
        ev.ScoredWindow(DEVICES, [group("u1", "u2"), group("b1", "n1")], {"b1", "u1", "u2", "n1"}),
        ev.ScoredWindow(DEVICES, [group("b1", "u1")], {"u1", "u2"}),
    ]
    score, notes = ev.summarise("52", "tune", windows, TRUTH, 1.0)
    assert (score.bots_total, score.normal_total, score.background_total) == (2, 2, 2)
    assert (score.groups_reported, score.groups_with_bots) == (3, 2)
    assert score.best_bot_group_rank == 1
    assert score.argus.model_dump() == {
        "devices_flagged": 4,
        "bots_caught": 1,
        "normal_flagged": 1,
        "background_flagged": 2,
    }
    assert "4 device-windows: ARGUS flagged 2, the baseline 1" in notes[0]
    assert "0 reported groups held two or more" in notes[1]
    assert "ranked active bots 3 to 5 (median 4) among about 5 devices" in notes[2]


def test_summary_when_nothing_is_found_and_a_bot_is_invisible():
    score, notes = ev.summarise("52", "tune", [ev.ScoredWindow({"u1": 1}, [], set())], TRUTH, 0)
    assert score.best_bot_group_rank is None
    assert score.argus.devices_flagged == score.baseline.devices_flagged == 0
    assert "2 bots had no usable flow" in notes[-1]


def _window_flows() -> tuple[pl.DataFrame, SimpleNamespace]:
    start = datetime(2011, 8, 18, 10, 0)
    flows = pl.DataFrame(
        [
            {
                "start": start,
                "duration_s": 1.0,
                "src": device,
                "dst": "s",
                "service": "tcp/80",
                "state": "",
                "packets": i + 1,
                "bytes_out": 10,
                "bytes_in": 10,
            }
            for i, device in enumerate(sorted(DEVICES))
        ]
    )
    window = SimpleNamespace(
        start=start,
        end=start.replace(minute=15),
        devices=sorted(DEVICES),
        groups=[group("b1", "b2"), group("b2", "u1")],
        flows=flows,
    )
    return flows, window


def test_baseline_gets_the_same_budget_and_devices(monkeypatch):
    flows, window = _window_flows()
    monkeypatch.setattr(ev, "detect_windows", lambda *_: iter([window]))
    [scored] = ev.score_windows(flows, None)
    assert len(scored.baseline) == len(scored.argus) == 3

    window.devices = window.devices[1:]
    with pytest.raises(ev.EvalError, match="different devices"):
        list(ev.score_windows(flows, None))


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Runner with its own config and report, and no access to real captures."""
    config = tmp_path / "detection.json"
    config.write_text("{}")
    monkeypatch.setattr(ev, "CONFIG_PATH", config)
    monkeypatch.setattr(ev, "REPORT_PATH", tmp_path / "reports" / "detection.json")
    monkeypatch.setattr(ev, "LOCK_PATH", tmp_path / "detection.lock.json")
    monkeypatch.setattr(ev, "load_config", lambda: None)
    measured = []

    def fake_evaluate(capture, split, config):
        measured.append(capture)
        return ev.summarise(capture, split, [ev.ScoredWindow({"u1": 1}, [], set())], {}, 0)

    monkeypatch.setattr(ev, "evaluate", fake_evaluate)
    return SimpleNamespace(config=config, measured=measured)


def test_heldout_needs_a_freeze_and_an_unchanged_config(sandbox):
    with pytest.raises(ev.EvalError, match="Freeze first"):
        ev.run("heldout")
    ev.freeze()
    sandbox.config.write_text('{"changed": 1}')
    with pytest.raises(ev.EvalError, match="config_sha256 differs"):
        ev.run("heldout")
    assert sandbox.measured == []


def test_heldout_refuses_changed_code(sandbox):
    ev.freeze()
    lock = json.loads(ev.LOCK_PATH.read_text())
    ev.LOCK_PATH.write_text(json.dumps(lock | {"code_sha256": "other"}))
    with pytest.raises(ev.EvalError, match="code_sha256 differs"):
        ev.run("heldout")


def test_heldout_runs_once_and_splits_do_not_overwrite_each_other(sandbox):
    ev.run("tune")
    ev.freeze()
    ev.run("heldout")
    report = ev.run("tune")
    assert [c.capture for c in report.captures] == ["50", "51", "52", "53"]
    for capture in ("50", "51", "52", "53"):
        assert sum(n.startswith(f"{capture}: over") for n in report.notes) == 1

    before = list(sandbox.measured)
    with pytest.raises(ev.EvalError, match="only once"):
        ev.run("heldout")
    with pytest.raises(ev.EvalError, match="refrozen"):
        ev.freeze()
    sandbox.config.write_text('{"changed": 1}')
    with pytest.raises(ev.EvalError, match="config_sha256 changed"):
        ev.run("tune")
    assert sandbox.measured == before


def test_changed_code_never_shares_a_report_with_older_numbers(sandbox, monkeypatch):
    def use_code(version: str) -> None:
        monkeypatch.setattr(
            ev, "fingerprint", lambda: {"config_sha256": "same", "code_sha256": version}
        )

    use_code("v1")
    ev.run("tune")
    use_code("v2")
    ev.freeze()
    with pytest.raises(ev.EvalError, match="Measure them again first"):
        ev.run("heldout")
    assert sandbox.measured == ["52", "53"]

    ev.run("tune")
    assert ev.run("heldout").code_sha256 == "v2"
    use_code("v3")
    before, report = list(sandbox.measured), ev.REPORT_PATH.read_text()
    with pytest.raises(ev.EvalError, match="code_sha256 changed after the held-out run"):
        ev.run("tune")
    assert sandbox.measured == before
    assert ev.REPORT_PATH.read_text() == report


def test_nothing_is_written_if_the_config_changes_during_a_run(sandbox, monkeypatch):
    evaluate = ev.evaluate

    def edit_then_evaluate(*args):
        sandbox.config.write_text('{"changed": 1}')
        return evaluate(*args)

    monkeypatch.setattr(ev, "evaluate", edit_then_evaluate)
    with pytest.raises(ev.EvalError, match="during the run"):
        ev.run("tune")
    assert not ev.REPORT_PATH.exists()
