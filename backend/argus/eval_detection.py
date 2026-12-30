"""Score ARGUS and the baseline against dataset labels. The only module that reads labels.

Tune on captures 52 and 53, freeze, then measure captures 50 and 51 once.
"""

import argparse
import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Literal

import polars as pl

from argus.baseline import rank_devices
from argus.detect import CONFIG_PATH, DetectConfig, detect_windows, load_config
from argus.flows import HELDOUT, TUNE, CaptureNotReady, load_flows, load_ground_truth
from argus.schemas import CaptureScore, DetectionReport, Group, MethodScore

ROOT = Path(__file__).resolve().parents[2]
REPORT_PATH = ROOT / "reports" / "detection.json"
LOCK_PATH = ROOT / "config" / "detection.lock.json"
MEASURED_CODE = ("flows.py", "detect.py", "baseline.py", "eval_detection.py")
Split = Literal["tune", "heldout"]
Truth = dict[str, Literal["bot", "normal"]]
GENERAL_NOTES = [
    "Tuned on captures 52 and 53. Captures 50 and 51 are held out and measured once after a "
    "freeze.",
    "Background devices are unlabelled traffic: neither confirmed benign nor counted as false "
    "alarms.",
    "In every window the Isolation Forest flags exactly as many devices as ARGUS. Totals over a "
    "capture count distinct devices, so they can differ.",
    "All four captures come from one university network in 2011.",
]


class EvalError(Exception):
    """The evaluation refuses to run."""


@dataclass(frozen=True)
class ScoredWindow:
    baseline_ranks: dict[str, int]  # every active device, 1 = most unusual
    groups: list[Group]  # highest risk first
    baseline: set[str]

    @property
    def devices(self) -> set[str]:
        return set(self.baseline_ranks)

    @property
    def argus(self) -> set[str]:
        return {device for group in self.groups for device in group.device_ids}


def score_windows(flows: pl.DataFrame, config: DetectConfig) -> Iterable[ScoredWindow]:
    for window in detect_windows(flows, config):
        flagged = {device for group in window.groups for device in group.device_ids}
        ranking = rank_devices(window.flows, len(flagged))
        if set(ranking) != set(window.devices):
            raise EvalError(f"The two methods saw different devices in window {window.start}.")
        chosen = {device for device, result in ranking.items() if result.flagged}
        yield ScoredWindow({d: r.rank for d, r in ranking.items()}, window.groups, chosen)


def _method_score(flagged: set[str], truth: Truth) -> MethodScore:
    labels = [truth.get(device) for device in flagged]
    return MethodScore(
        devices_flagged=len(flagged),
        bots_caught=labels.count("bot"),
        normal_flagged=labels.count("normal"),
        background_flagged=labels.count(None),
    )


def summarise(
    capture: str, split: Split, windows: list[ScoredWindow], truth: Truth, seconds: float
) -> tuple[CaptureScore, list[str]]:
    """Counts for one capture, plus per-window notes the totals would hide."""
    bots = {device for device, label in truth.items() if label == "bot"}
    seen = set().union(*(w.devices for w in windows))
    ranks = [
        rank
        for w in windows
        for rank, group in enumerate(w.groups, start=1)
        if bots & set(group.device_ids)
    ]
    score = CaptureScore(
        capture=capture,
        split=split,
        windows=len(windows),
        bots_total=len(bots),
        normal_total=len(truth) - len(bots),
        background_total=len(seen - set(truth)),
        groups_reported=sum(len(w.groups) for w in windows),
        groups_with_bots=len(ranks),
        best_bot_group_rank=min(ranks, default=None),
        argus=_method_score(set().union(*(w.argus for w in windows)), truth),
        baseline=_method_score(set().union(*(w.baseline for w in windows)), truth),
        seconds=round(seconds, 1),
    )
    active = sum(len(bots & w.devices) for w in windows)
    alerts = sum(len(w.argus) for w in windows)
    argus_hits = sum(len(bots & w.argus) for w in windows)
    baseline_hits = sum(len(bots & w.baseline) for w in windows)
    several = sum(len(bots & set(g.device_ids)) >= 2 for w in windows for g in w.groups)
    notes = [
        f"{capture}: over {len(windows)} windows each method raised {alerts} device alerts. "
        f"Bots were active in {active} device-windows: ARGUS flagged {argus_hits}, "
        f"the baseline {baseline_hits}.",
        f"{capture}: {several} reported groups held two or more bots.",
    ]
    if bot_ranks := [w.baseline_ranks[bot] for w in windows for bot in bots & w.devices]:
        typical = median(len(w.devices) for w in windows)
        notes.append(
            f"{capture}: the baseline ranked active bots {min(bot_ranks)} to {max(bot_ranks)} "
            f"(median {median(bot_ranks):g}) among about {typical:.0f} devices in a window, so a "
            "larger alert budget would catch more of them."
        )
    if unseen := bots - seen:
        notes.append(f"{capture}: {len(unseen)} bots had no usable flow, so neither could see it.")
    return score, notes


def evaluate(capture: str, split: Split, config: DetectConfig) -> tuple[CaptureScore, list[str]]:
    began = time.perf_counter()
    windows = list(score_windows(load_flows(capture), config))
    seconds = time.perf_counter() - began
    return summarise(capture, split, windows, load_ground_truth(capture), seconds)


def _sha256(*paths: Path) -> str:
    return hashlib.sha256(b"\0".join(path.read_bytes() for path in paths)).hexdigest()


def fingerprint() -> dict[str, str]:
    folder = Path(__file__).parent
    return {
        "config_sha256": _sha256(CONFIG_PATH),
        "code_sha256": _sha256(*(folder / name for name in MEASURED_CODE)),
    }


def read_report() -> DetectionReport | None:
    if not REPORT_PATH.exists():
        return None
    return DetectionReport.model_validate_json(REPORT_PATH.read_text())


def _heldout_done(report: DetectionReport | None) -> bool:
    return report is not None and any(c.split == "heldout" for c in report.captures)


def freeze() -> None:
    if _heldout_done(read_report()):
        raise EvalError("The held-out captures were already measured, so nothing can be refrozen.")
    LOCK_PATH.parent.mkdir(exist_ok=True)
    lock = fingerprint() | {"frozen_at": datetime.now(UTC).isoformat(timespec="seconds")}
    LOCK_PATH.write_text(json.dumps(lock, indent=2) + "\n")


def _check_may_run(split: Split, report: DetectionReport | None) -> None:
    now = fingerprint()
    # One report must never mix captures measured with different settings or code.
    changed = [key for key, value in now.items() if report and getattr(report, key) != value]
    if split == "tune":
        if _heldout_done(report) and changed:
            raise EvalError(
                f"{' and '.join(changed)} changed after the held-out run. Restore what was frozen."
            )
        return
    if _heldout_done(report):
        raise EvalError("The held-out captures were already measured. They are measured only once.")
    if not LOCK_PATH.exists():
        raise EvalError("Freeze first: uv run python -m argus.eval_detection --freeze")
    lock = json.loads(LOCK_PATH.read_text())
    for key, value in now.items():
        if lock.get(key) != value:
            raise EvalError(f"{key} differs from the frozen value. Freeze again before measuring.")
    if changed:
        raise EvalError(
            f"The tuning captures were measured with another {' and '.join(changed)}. "
            "Measure them again first."
        )


def run(split: Split) -> DetectionReport:
    """Measure one split and replace only that split in the report."""
    old = read_report()
    _check_may_run(split, old)
    before = fingerprint()
    config = load_config()
    captures = TUNE if split == "tune" else HELDOUT
    results = [evaluate(capture, split, config) for capture in captures]
    if fingerprint() != before:
        raise EvalError("The config or code changed during the run. Nothing was written.")

    kept = [c for c in old.captures if c.split != split] if old else []
    kept_names = tuple(f"{c.capture}: " for c in kept)
    kept_notes = [n for n in old.notes if n.startswith(kept_names)] if kept else []
    report = DetectionReport(
        config_sha256=before["config_sha256"],
        code_sha256=before["code_sha256"],
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        captures=sorted([*kept, *(score for score, _ in results)], key=lambda c: c.capture),
        notes=[*GENERAL_NOTES, *kept_notes, *(note for _, notes in results for note in notes)],
    )
    REPORT_PATH.parent.mkdir(exist_ok=True)
    temporary = REPORT_PATH.with_suffix(".tmp")
    temporary.write_text(report.model_dump_json(indent=2) + "\n")
    temporary.replace(REPORT_PATH)
    return report


def format_report(report: DetectionReport) -> str:
    lines = []
    for c in report.captures:
        lines.append(
            f"\nCapture {c.capture} ({c.split}): {c.windows} windows, {c.groups_reported} groups, "
            f"{c.groups_with_bots} with a bot, best bot group rank {c.best_bot_group_rank}, "
            f"{c.seconds} s"
        )
        for name, m in (("ARGUS", c.argus), ("Isolation Forest", c.baseline)):
            lines.append(
                f"  {name:<17} bots {m.bots_caught} of {c.bots_total}, "
                f"normal flagged {m.normal_flagged} of {c.normal_total}, "
                f"background flagged {m.background_flagged} of {c.background_total} (unlabelled)"
            )
    return "\n".join([*lines, "", *(f"- {note}" for note in report.notes)])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--split", choices=["tune", "heldout"])
    action.add_argument("--freeze", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.freeze:
            freeze()
            print(f"Frozen in {LOCK_PATH}")
        else:
            print(format_report(run(args.split)))
    except (EvalError, CaptureNotReady) as error:
        raise SystemExit(f"Refused: {error}") from error


if __name__ == "__main__":
    main()
