"""Suggest the fewest devices to isolate. This only builds a record: nothing touches a network."""

from argus.schemas import Containment, GuardFinding, Incident, Verdict
from argus.verifier import hostile_findings


def propose(incident: Incident, verdict: Verdict, guard: list[GuardFinding]) -> Containment | None:
    """Each hostile event has one source, so its sources are the smallest set that stops them all.

    The API replaces proposal_id with one that is unique to the analysis.
    """
    if verdict != "coordinated_attack":
        return None
    group = set(incident.group.device_ids)
    hostile_ids = {i for finding in hostile_findings(incident, guard) for i in finding.event_ids}
    events = [e for e in incident.events if e.id in hostile_ids and e.src in group]
    if not events:
        return None
    sources = {event.src for event in events}
    rows = "1 hostile event row" if len(events) == 1 else f"{len(events)} hostile event rows"
    return Containment(
        proposal_id=f"P-{incident.id}",
        isolate=[device for device in incident.group.device_ids if device in sources],
        not_isolated={
            device: "In the group, but none of its traffic was measured as part of the attack."
            for device in incident.group.device_ids
            if device not in sources
        },
        effect=(
            f"Simulated: {rows} would stop ({sum(e.packets for e in events):,} packets, "
            f"{sum(e.bytes_out for e in events):,} bytes sent)."
        ),
        status="pending",
    )
