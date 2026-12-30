"""Run the whole evaluation: detection on the tuning captures, the held-out captures once, then
the planted-text suite. Each step prints its own report and writes it to reports/.

Run: uv run python -m argus.eval_all
"""

import subprocess
import sys

from argus.eval_detection import LOCK_PATH, read_report


def run_module(module: str, *args: str) -> bool:
    print(f"\n=== {' '.join([module, *args])} ===", flush=True)
    return subprocess.run([sys.executable, "-m", module, *args], check=False).returncode == 0


def heldout_measured() -> bool:
    report = read_report()
    return report is not None and any(c.split == "heldout" for c in report.captures)


def main() -> int:
    """A failed step does not stop the others, but it does make the command fail."""
    results = {"tuning captures": run_module("argus.eval_detection", "--split", "tune")}
    if heldout_measured():
        print("\nHeld-out captures: already measured, and they are measured only once.")
    elif not LOCK_PATH.exists():
        print("\nHeld-out captures: NOT measured, because the settings are not frozen.")
    else:
        results["held-out captures"] = run_module("argus.eval_detection", "--split", "heldout")
    results["planted text"] = run_module("argus.eval_manipulation")

    print("\n=== Summary ===")
    for name, succeeded in results.items():
        print(f"{name}: {'finished' if succeeded else 'FAILED, see above'}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
