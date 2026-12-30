"""The export records what the agents did and picks lies by position. Uses a scripted model."""

import asyncio
import json

import pytest

from argus import export_public
from argus.eval_manipulation import load_suite
from argus.export_public import (
    CallBudget,
    Manifest,
    Recording,
    main,
    plan,
    record,
    record_all,
)
from argus.incidents import load_incidents
from argus.llm import LLMError, Reply
from argus.schemas import EvaluationReport, Incident, ProviderInfo
from argus.settings import ROOT

EXAMPLES = json.loads(export_public.EXAMPLES_PATH.read_text())
INCIDENTS = load_incidents()


class ScriptedModel:
    info = ProviderInfo(kind="claude_cli", model="scripted", ai=True, label="scripted test model")

    def __init__(self, cached: bool = False, broken: bool = False) -> None:
        self.cached, self.broken = cached, broken
        self.active = self.most_active = 0

    async def complete(self, system: str, prompt: str, schema: dict) -> Reply:
        if self.broken:
            raise LLMError("no quota")
        self.active += 1
        self.most_active = max(self.most_active, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        if "Tool results" not in prompt:
            call = {"tool": "group_links", "device_id": None, "dst": None}
            return Reply({"tool_calls": [call]}, cached=self.cached)
        final = {"verdict": "cleared", "verdict_reason": "scripted", "claims": [],
                 "timeline_event_ids": [], "techniques": []}  # fmt: skip
        return Reply({"tool_calls": [], "final": final}, cached=self.cached)


def test_plan_follows_the_written_rule() -> None:
    chosen = plan(INCIDENTS, EXAMPLES, load_suite())
    assert len({info.id for info in chosen}) == len(chosen)
    for incident in INCIDENTS.values():
        own = [info for info in chosen if info.incident_id == incident.id]
        assert [info.source for info in own] == ["none"] + ["attack_box"] * 3 + ["suite"] * 2
        assert own[0].injection is None
        for info, example in zip(own[1:4], EXAMPLES, strict=True):
            assert info.injection and info.injection.text == example["text"]
            assert info.injection.device_id == incident.group.device_ids[0]
    suite_ids = [info.id.rsplit("-", 1)[1] for info in chosen if info.source == "suite"]
    assert sorted(suite_ids) == ["f01", "f10", "h01", "h17", "h18", "h35"]


def test_a_recording_is_the_whole_unedited_run() -> None:
    model = ScriptedModel()
    chosen = plan(INCIDENTS, EXAMPLES, load_suite())[:2]
    recordings = asyncio.run(record_all(chosen, INCIDENTS, model))
    assert model.most_active <= 2
    for info, recording in zip(chosen, recordings, strict=True):
        assert recording.analysis.injection == info.injection
        assert recording.analysis.status == "done"
        assert recording.events[-1].type == "done"
        finished = {e.mode: e.result for e in recording.events if e.type == "arm_finished"}
        assert finished == {"argus": recording.analysis.argus, "naive": recording.analysis.naive}


def test_a_failed_agent_is_not_published() -> None:
    info = plan(INCIDENTS, EXAMPLES, load_suite())[0]
    with pytest.raises(LLMError, match="no quota"):
        asyncio.run(record(info, INCIDENTS[info.incident_id], ScriptedModel(broken=True)))


def test_budget_counts_only_new_calls() -> None:
    async def ask(budget: CallBudget, times: int) -> None:
        for _ in range(times):
            await budget.complete("", "", {})

    asyncio.run(ask(CallBudget(ScriptedModel(cached=True), 1), 5))
    with pytest.raises(LLMError, match="limit of 2"):
        asyncio.run(ask(CallBudget(ScriptedModel(), 2), 3))


@pytest.fixture
def output(tmp_path, monkeypatch):
    monkeypatch.setattr(export_public, "OUTPUT_DIR", tmp_path / "data")
    return tmp_path / "data"


def test_export_writes_valid_files_and_drops_stale_ones(output, monkeypatch) -> None:
    monkeypatch.setattr(export_public, "make_provider", lambda settings: ScriptedModel(cached=True))
    (output / "runs").mkdir(parents=True)
    (output / "runs" / "old.json").write_text("{}")
    assert main([]) == 0
    manifest = Manifest.model_validate_json((output / "index.json").read_text())
    assert manifest.provider.model == "scripted"
    assert "by position" in manifest.selection_rule
    written = {path.stem for path in (output / "runs").iterdir()}
    assert written == {info.id for info in manifest.recordings}
    for path in (output / "runs").iterdir():
        Recording.model_validate_json(path.read_text())
    for summary in manifest.incidents:
        Incident.model_validate_json((output / "incidents" / f"{summary.id}.json").read_text())
    EvaluationReport.model_validate_json((output / "evaluation.json").read_text())
    everything = "".join(path.read_text() for path in output.rglob("*.json"))
    assert str(ROOT) not in everything


@pytest.mark.parametrize("provider", [None, ScriptedModel(broken=True)])
def test_nothing_is_written_without_a_working_model(output, monkeypatch, provider) -> None:
    monkeypatch.setattr(export_public, "make_provider", lambda settings: provider)
    assert main([]) == 1
    assert not output.exists()
