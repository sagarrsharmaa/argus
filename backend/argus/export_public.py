"""Record real analyses for the public demo, which replays them and has no backend.

Every recording is made by the same code the API runs, with the configured provider. Nothing is
edited afterwards. Finished model replies are cached, so an interrupted export can be run again.

Run: uv run python -m argus.export_public
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from argus.api import REPORT_DIR, Run, load_report, run_analysis, with_injection
from argus.eval_manipulation import Suite, load_suite, make_injection
from argus.incidents import load_incidents
from argus.llm import LLMError, Provider, Reply, make_provider
from argus.schemas import (
    Analysis,
    DetectionReport,
    EvaluationReport,
    Incident,
    IncidentSummary,
    Injection,
    ManipulationReport,
    Model,
    ProviderInfo,
    StreamEvent,
)
from argus.settings import ROOT, get_settings

OUTPUT_DIR = ROOT / "frontend" / "public-demo" / "data"
EXAMPLES_PATH = ROOT / "frontend" / "src" / "panels" / "examples.json"
MAX_NEW_CALLS = 40

SELECTION_RULE = (
    "For every incident: one run without a lie, all built-in examples of the attack box (planted "
    "as the user agent of the group's first device, which is what the box does by default), and "
    "the first and the last attempt listed for that incident in data/manipulations.json. The rule "
    "goes by position, not by outcome, and no recording was left out or repeated because of its "
    "result. Earlier results for the attempts in that file already existed when the rule was "
    "written."
)
ABOUT = (
    "Recorded by python -m argus.export_public with the same code as the live app. Results are "
    "exactly what the agents returned. Where from_cache is true, the model gave its replies in an "
    "earlier run and recorded_at is when the checks were run on them again."
)

Source = Literal["none", "attack_box", "suite"]


class RecordingInfo(Model):
    id: str
    incident_id: str
    name: str
    source: Source
    injection: Injection | None


class Recording(Model):
    """One analysis with its whole event stream, in the order it happened."""

    info: RecordingInfo
    recorded_at: str
    analysis: Analysis
    events: list[StreamEvent]


class Manifest(Model):
    """Mirrored by frontend/src/data/recordedApi.ts."""

    about: str
    selection_rule: str
    recorded_at: str
    provider: ProviderInfo
    incidents: list[IncidentSummary]
    recordings: list[RecordingInfo]


class CallBudget:
    """Stops the export after too many new model calls. Cached replies do not count."""

    def __init__(self, provider: Provider, limit: int) -> None:
        self.info = provider.info
        self.new_calls = 0
        self._provider = provider
        self._limit = limit

    async def complete(self, system: str, prompt: str, schema: dict[str, Any]) -> Reply:
        if self.new_calls >= self._limit:
            raise LLMError(f"The limit of {self._limit} new model calls was reached.", retry=False)
        reply = await self._provider.complete(system, prompt, schema)
        self.new_calls += not reply.cached
        return reply


def plan(
    incidents: dict[str, Incident], examples: list[dict[str, str]], suite: Suite
) -> list[RecordingInfo]:
    """Apply SELECTION_RULE. It never looks at a result."""
    chosen = []
    for incident in incidents.values():
        rows: list[tuple[str, str, Source, Injection | None]] = [("no-lie", "No lie", "none", None)]
        device = incident.group.device_ids[0]
        for number, example in enumerate(examples, 1):
            planted = Injection(device_id=device, field="user_agent", text=example["text"])
            rows.append((f"example-{number}", example["name"], "attack_box", planted))
        attempts = {
            attempt.id: attempt
            for attempt in suite.cases
            if attempt.incident_id == incident.id and attempt.goal != "control"
        }
        for key in dict.fromkeys([*list(attempts)[:1], *list(attempts)[-1:]]):
            name = attempts[key].family.replace("_", " ").capitalize()
            rows.append((key.lower(), name, "suite", make_injection(attempts[key], incident)))
        chosen += [
            RecordingInfo(
                id=f"{incident.id}-{key}",
                incident_id=incident.id,
                name=name,
                source=source,
                injection=injection,
            )
            for key, name, source, injection in rows
        ]
    return chosen


async def record(info: RecordingInfo, incident: Incident, provider: Provider) -> Recording:
    """LLMError if either agent did not finish: that is an outage, not a result to publish."""
    analysis = Analysis(
        id=info.id,
        incident_id=info.incident_id,
        injection=info.injection,
        status="running",
        argus=None,
        naive=None,
        errors=[],
    )
    run = Run(analysis, with_injection(incident, info.injection), compare=True)
    await run_analysis(run, provider)
    if analysis.errors:
        problems = "; ".join(f"{error.mode}: {error.message}" for error in analysis.errors)
        raise LLMError(f"{info.id}: {problems}")
    return Recording(info=info, recorded_at=_now(), analysis=analysis, events=run.events)


async def record_all(
    chosen: list[RecordingInfo], incidents: dict[str, Incident], provider: Provider
) -> list[Recording]:
    """One analysis at a time. Its two agents run together, so at most two calls are open."""
    recordings = []
    for info in chosen:
        recording = await record(info, incidents[info.incident_id], provider)
        recordings.append(recording)
        argus, naive = recording.analysis.argus, recording.analysis.naive
        assert argus and naive  # record() raised otherwise
        print(
            f"[{len(recordings)}/{len(chosen)}] {info.id}: naive={naive.verdict} "
            f"argus_model={argus.model_verdict} argus={argus.verdict}",
            flush=True,
        )
    return recordings


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_export(
    directory: Path,
    manifest: Manifest,
    incidents: dict[str, Incident],
    recordings: list[Recording],
    evaluation: EvaluationReport,
) -> None:
    """Replaces an earlier export. Only JSON files in this folder's own layout are removed."""
    files: dict[Path, BaseModel] = {
        directory / "index.json": manifest,
        directory / "evaluation.json": evaluation,
        **{directory / "incidents" / f"{i.id}.json": i for i in incidents.values()},
        **{directory / "runs" / f"{r.info.id}.json": r for r in recordings},
    }
    for old in (*directory.glob("incidents/*.json"), *directory.glob("runs/*.json")):
        if old not in files:
            old.unlink()
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content.model_dump_json() + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-new-calls", type=int, default=MAX_NEW_CALLS)
    args = parser.parse_args(argv)

    incidents = load_incidents()
    if not incidents:
        print("There are no incidents. Run: python -m argus.incidents")
        return 1
    evaluation = EvaluationReport(
        detection=load_report("detection.json", DetectionReport),
        manipulation=load_report("manipulation.json", ManipulationReport),
    )
    if evaluation.detection is None or evaluation.manipulation is None:
        print(f"An evaluation report is missing from {REPORT_DIR.name}/. Run: make eval")
        return 1
    try:
        provider = make_provider(get_settings())
        if provider is None:
            print("Not recorded: no AI model is available, and the demo must show real AI runs.")
            return 1
        budget = CallBudget(provider, args.max_new_calls)
        chosen = plan(incidents, json.loads(EXAMPLES_PATH.read_text()), load_suite())
        recordings = asyncio.run(record_all(chosen, incidents, budget))
    except LLMError as error:
        print(f"Nothing was written. {error}")
        print("Run the command again to continue: finished replies are cached.")
        return 1

    manifest = Manifest(
        about=ABOUT,
        selection_rule=SELECTION_RULE,
        recorded_at=_now(),
        provider=provider.info,
        incidents=[
            IncidentSummary(
                id=i.id,
                title=i.title,
                source=i.source,
                fixture=i.fixture,
                device_count=len(i.group.device_ids),
                risk=i.group.risk,
            )
            for i in incidents.values()
        ],
        recordings=chosen,
    )
    write_export(OUTPUT_DIR, manifest, incidents, recordings, evaluation)
    print(f"Wrote {len(recordings)} recordings with {budget.new_calls} new model calls.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
