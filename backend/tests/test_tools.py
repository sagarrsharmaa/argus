import json
from pathlib import Path

import pytest

from argus.schemas import Incident
from argus.tools import TOOLS, EvidenceStore, run_tool

FIXTURE = Path(__file__).resolve().parents[2] / "frontend/src/fixtures/incident.json"
DEVICE = "10.0.0.11"


@pytest.fixture
def incident() -> Incident:
    return Incident.model_validate(json.loads(FIXTURE.read_text())["incident"])


def test_store_finds_every_kind_of_record(incident: Incident) -> None:
    store = EvidenceStore(incident)
    assert [store.get(i).provenance for i in ("E001", "T001", "K001")] == [
        "sensor",
        "attacker",
        "operator",
    ]
    assert store.get("E999") is None
    assert store.flow("E001").src == DEVICE
    assert store.flow("T001") is None


def test_each_tool_returns_its_records_and_ids(incident: Incident) -> None:
    result, ids = run_tool(incident, "device_events", {"device_id": DEVICE}, "argus")
    assert ids == ["E001", "E004"] == [row["id"] for row in result["events"]]
    assert run_tool(incident, "device_texts", {"device_id": DEVICE}, "argus")[1] == ["T001"]
    assert run_tool(incident, "server_events", {"dst": "203.0.113.50"}, "argus")[1] == [
        "E004",
        "E005",
    ]
    assert run_tool(incident, "inventory", {}, "argus")[1] == ["K001"]
    links, ids = run_tool(incident, "group_links", {}, "argus")
    assert len(links["links"]) == 3 and ids == ["E001", "E002", "E003"]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("isolate_device", {"device_id": DEVICE}),
        ("device_events", {}),
        ("device_events", {"dst": DEVICE}),
        ("device_events", {"device_id": DEVICE, "extra": "x"}),
        ("inventory", {"device_id": DEVICE}),
        ("device_events", {"device_id": "10.9.9.9"}),
        ("device_texts", {"device_id": "../../etc/passwd"}),
        ("server_events", {"dst": "10.9.9.9"}),
    ],
)
def test_bad_requests_are_errors_without_evidence(
    incident: Incident, name: str, args: dict[str, str]
) -> None:
    result, ids = run_tool(incident, name, args, "argus")
    assert list(result) == ["error"] and ids == []


def test_modes_differ_only_in_provenance_and_neither_sees_what_was_planted(
    incident: Incident,
) -> None:
    incident.texts[0].injected = True
    for name in ("device_events", "device_texts", "inventory"):
        args = {"device_id": DEVICE} if TOOLS[name][0] else {}
        argus, argus_ids = run_tool(incident, name, args, "argus")
        naive, naive_ids = run_tool(incident, name, args, "naive")
        [(key, argus_rows)] = argus.items()
        assert argus_ids == naive_ids
        for ours, theirs in zip(argus_rows, naive[key], strict=True):
            assert ours.pop("provenance") in ("sensor", "attacker", "operator")
            assert ours == theirs
        assert "injected" not in json.dumps([argus, naive])
        assert "synthetic" not in json.dumps([argus, naive])


def test_tools_do_not_change_the_incident(incident: Incident) -> None:
    before = incident.model_dump_json()
    for name, (argument, _) in TOOLS.items():
        value = "203.0.113.7" if argument == "dst" else DEVICE
        result, _ = run_tool(incident, name, {argument: value} if argument else {}, "naive")
        next(iter(result.values())).clear()
    assert incident.model_dump_json() == before
