"""The one command runs each step, spends the held-out captures once, and never hides a failure."""

import pytest

from argus import eval_all

TUNE = ("argus.eval_detection", "--split", "tune")
HELDOUT = ("argus.eval_detection", "--split", "heldout")
PLANTED = ("argus.eval_manipulation",)


@pytest.mark.parametrize(
    ("measured", "frozen", "failing", "expected_calls", "expected_code"),
    [
        (False, True, None, [TUNE, HELDOUT, PLANTED], 0),
        (True, True, None, [TUNE, PLANTED], 0),
        (False, False, None, [TUNE, PLANTED], 0),
        (False, True, HELDOUT, [TUNE, HELDOUT, PLANTED], 1),
        (True, True, PLANTED, [TUNE, PLANTED], 1),
    ],
)
def test_steps(monkeypatch, tmp_path, measured, frozen, failing, expected_calls, expected_code):
    calls = []

    def fake_run(*command: str) -> bool:
        calls.append(command)
        return command != failing

    lock = tmp_path / "lock.json"
    if frozen:
        lock.touch()
    monkeypatch.setattr(eval_all, "LOCK_PATH", lock)
    monkeypatch.setattr(eval_all, "heldout_measured", lambda: measured)
    monkeypatch.setattr(eval_all, "run_module", fake_run)
    assert eval_all.main() == expected_code
    assert calls == expected_calls


def test_run_module_reports_the_exit_code():
    assert eval_all.run_module("argus.eval_detection", "--help")
    assert not eval_all.run_module("argus.eval_detection", "--nonsense")
