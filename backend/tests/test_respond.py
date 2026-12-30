from itertools import combinations

import pytest

from argus.respond import propose
from argus.schemas import FlowEvent, Group, GuardFinding, Incident

VICTIM = "203.0.113.50"


def event(id: str, src: str, dst: str = VICTIM, **changes) -> FlowEvent:
    values = {
        "synthetic": True,
        "service": "icmp",
        "first_seen": "2000-01-01T10:00:00",
        "last_seen": "2000-01-01T10:05:00",
        "flows": 1,
        "packets": 1000,
        "bytes_out": 5000,
        "bytes_in": 0,
        "median_bytes_out": 1000.0,
        "max_duration_s": 300.0,
        "replied": False,
        "raw_rows": [],
    }
    return FlowEvent(id=id, src=src, dst=dst, **(values | changes))


def channel(id: str, src: str, start: str = "10:00:00", size: float = 1000.0) -> FlowEvent:
    return event(
        id,
        src,
        dst=f"198.51.100.{id[-1]}",
        service="tcp/6667",
        first_seen=f"2000-01-01T{start}",
        median_bytes_out=size,
        replied=True,
    )


def incident(events: list[FlowEvent], devices: str = "abc") -> Incident:
    return Incident(
        id="test",
        title="Test",
        source="synthetic",
        capture=None,
        window_start="2000-01-01T10:00:00",
        window_end="2000-01-01T10:15:00",
        synthetic_notice="Synthetic test data.",
        group=Group(id="G1", device_ids=list(devices), risk=50, reasons=[]),
        nodes=[],
        links=[],
        events=events,
        texts=[],
        inventory=[],
    )


def finding(kind: str, events: list[FlowEvent]) -> GuardFinding:
    return GuardFinding(
        type=kind,
        device_ids=sorted({e.src for e in events}),
        dst=None,
        service=events[0].service,
        event_ids=[e.id for e in events],
        statement="",
        claimed_by_model=False,
    )


def test_shared_flood_isolates_only_its_sources():
    events = [event("E1", "a"), event("E2", "b"), event("E3", "c", dst="192.0.2.1")]
    result = propose(incident(events), "coordinated_attack", [finding("traffic_flood", events[:2])])
    assert result.isolate == ["a", "b"]
    assert list(result.not_isolated) == ["c"]
    assert result.simulated and result.status == "pending"
    assert "2 hostile event rows" in result.effect and "2,000 packets" in result.effect


@pytest.mark.parametrize("verdict", ["cleared", "needs_review"])
def test_no_proposal_without_an_attack_verdict(verdict):
    events = [event("E1", "a"), event("E2", "b")]
    assert propose(incident(events), verdict, [finding("traffic_flood", events)]) is None


def test_floods_of_different_servers_are_not_one_attack():
    events = [event("E1", "a"), event("E2", "b", dst="192.0.2.1")]
    guard = [finding("traffic_flood", [e]) for e in events]
    assert propose(incident(events), "coordinated_attack", guard) is None


def test_channels_need_close_starts_and_similar_sizes():
    events = [
        channel("E1", "a"),
        channel("E2", "b", start="10:02:00", size=1250),
        channel("E3", "c", start="10:09:00"),
        channel("E4", "d", size=9000),
    ]
    guard = [finding("persistent_channel", events)]
    result = propose(incident(events, "abcd"), "coordinated_attack", guard)
    assert result.isolate == ["a", "b"]
    assert list(result.not_isolated) == ["c", "d"]


def test_devices_outside_the_group_are_never_isolated():
    events = [event("E1", "a"), event("E2", "b"), event("E3", "x")]
    result = propose(incident(events), "coordinated_attack", [finding("traffic_flood", events)])
    assert result.isolate == ["a", "b"]


def test_isolation_is_the_smallest_set_that_stops_every_hostile_event():
    events = [event("E1", "a"), event("E2", "b"), channel("E3", "b"), channel("E4", "c")]
    guard = [finding("traffic_flood", events[:2]), finding("persistent_channel", events[2:])]
    result = propose(incident(events, "abcd"), "coordinated_attack", guard)
    sources = {e.src for e in events}
    smallest = next(
        set(chosen)
        for size in range(5)
        for chosen in combinations("abcd", size)
        if sources <= set(chosen)
    )
    assert set(result.isolate) == smallest
