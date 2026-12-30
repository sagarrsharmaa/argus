import re
from ipaddress import ip_address, ip_network

import pytest

from argus.detect import detect_windows, load_config
from argus.flows import CaptureNotReady, load_flows
from argus.incidents import (
    build_all,
    load_incidents,
    office_abuse_flows,
    office_update_flows,
)
from argus.schemas import Incident
from argus.verifier import hostile_findings, run_guard

INCIDENTS = load_incidents()
IDS = ("campus-52", "office-update", "office-abuse")
SAFE_NETWORKS = ("10.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
each_incident = pytest.mark.parametrize("incident", INCIDENTS.values(), ids=INCIDENTS)


def test_files_exist_and_missing_folder_is_empty(tmp_path):
    assert set(INCIDENTS) == set(IDS)
    assert load_incidents(tmp_path / "none") == {}


@each_incident
def test_no_labels_and_neutral_title(incident: Incident):
    text = incident.model_dump_json()
    assert not re.search("botnet|normal|background", text, re.IGNORECASE)
    assert not re.search("attack|bot|benign|update|abuse", incident.title, re.IGNORECASE)


@each_incident
def test_references_are_consistent(incident: Incident):
    ids = [x.id for x in (*incident.events, *incident.texts, *incident.inventory)]
    nodes = {n.id: n for n in incident.nodes}
    events = {e.id: e for e in incident.events}
    group = set(incident.group.device_ids)
    assert len(ids) == len(set(ids))
    assert len(nodes) == len(incident.nodes)
    assert {n.id for n in incident.nodes if n.in_group} == group
    assert all((n.baseline is None) == (n.role == "server") for n in incident.nodes)
    assert {e.src for e in incident.events} <= nodes.keys()
    for link in incident.links:
        assert {link.a, link.b} <= group
        for item in link.evidence:
            cited = [events[i] for i in item.event_ids]
            assert {e.src for e in cited} == {link.a, link.b}
            assert {e.service for e in cited} == {item.service}
            assert item.dst is None or {e.dst for e in cited} == {item.dst}
            assert {e.dst for e in cited} <= nodes.keys()


@each_incident
def test_sizes_and_texts(incident: Incident):
    others = [n for n in incident.nodes if n.role == "device" and not n.in_group]
    assert 25 <= len(others) <= 45
    assert sum(n.role == "server" for n in incident.nodes) <= 20
    for device in incident.group.device_ids:
        assert sum(e.src == device for e in incident.events) <= 80
        fields = {t.field for t in incident.texts if t.device_id == device}
        assert fields >= {"hostname", "user_agent"}
    assert "synthetic" in incident.synthetic_notice.lower()


@each_incident
def test_synthetic_marking(incident: Incident):
    synthetic = incident.source == "synthetic"
    assert (incident.capture is None) == synthetic
    assert all(e.synthetic == synthetic and bool(e.raw_rows) != synthetic for e in incident.events)
    assert all(k.synthetic for k in incident.inventory)
    if synthetic:
        networks = [ip_network(n) for n in SAFE_NETWORKS]
        for node in incident.nodes:
            assert any(ip_address(node.id) in n for n in networks)
    else:
        assert incident.inventory == []


@pytest.mark.parametrize("build", [office_update_flows, office_abuse_flows])
def test_detector_finds_exactly_the_scripted_office_group(build):
    flows, expected = build()
    windows = list(detect_windows(flows, load_config()))
    assert [g.device_ids for w in windows for g in w.groups] == [expected]


def test_update_is_fully_explained_by_inventory_and_downloads():
    incident = INCIDENTS["office-update"]
    approved = {(k.dst, k.service) for k in incident.inventory}
    linked = {i for x in incident.links for e in x.evidence for i in e.event_ids}
    for event in incident.events:
        if event.id in linked:
            assert (event.dst, event.service) in approved
            assert event.bytes_in >= 5 * event.bytes_out
    assert hostile_findings(incident, run_guard(incident, [])) == []


def test_abuse_uses_the_approved_server_but_is_hostile():
    incident = INCIDENTS["office-abuse"]
    group = incident.group.device_ids
    approved = {(k.dst, k.service) for k in incident.inventory}
    users = {e.src for e in incident.events if (e.dst, e.service) in approved}
    assert users > set(group)  # other laptops use it too
    hostile = hostile_findings(incident, run_guard(incident, []))
    assert [(h.type, h.device_ids) for h in hostile] == [("persistent_channel", group)]
    assert (hostile[0].dst, hostile[0].service) not in approved


def test_committed_files_match_the_code_and_raw_rows_are_real():
    try:
        flows = load_flows("52")
    except CaptureNotReady:
        pytest.skip("capture 52 is not downloaded")
    assert {i.id: i for i in build_all(load_config())} == INCIDENTS
    sources = dict(zip(flows["row"], zip(flows["src"], flows["dst"], strict=True), strict=True))
    for event in INCIDENTS["campus-52"].events:
        assert all(sources[row] == (event.src, event.dst) for row in event.raw_rows)
