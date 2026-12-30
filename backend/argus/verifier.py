"""Checks model claims against the cited records and decides the verdict. No I/O, no LLM.

Every sentence built here uses only values that exist in the incident's own records. A model can be
talked into putting device text in any field, so its raw strings are never repeated as fact.
"""

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from statistics import median

from argus.schemas import (
    CheckedClaim,
    Claim,
    ClaimType,
    FlowEvent,
    GuardFinding,
    Incident,
    InventoryItem,
    Provenance,
    RejectCode,
    TextItem,
    Verdict,
)

SYNC_MAX_S = 120
SIZE_MAX_RATIO = 1.25
FLOOD_MIN_S = 10
FLOOD_MIN_PACKETS_PER_S = 100
FLOOD_MAX_REPLY_RATIO = 0.05
UPLOAD_MIN_BYTES_PER_FLOW = 1_000_000
CHANNEL_MIN_S = 120
CHANNEL_MAX_BYTES_PER_S = 1000
DOWNLOAD_MIN_RATIO = 5

# type -> (minimum devices, dst required, service required)
REQUIRED: dict[ClaimType, tuple[int, bool, bool]] = {
    "shared_destination": (2, True, True),
    "synchronized_timing": (2, False, False),
    "similar_size": (2, False, True),
    "traffic_flood": (1, True, True),
    "persistent_channel": (1, False, True),
    "known_service": (0, True, True),
    "mostly_download": (1, True, True),
    "text_statement": (1, False, False),
    "other": (0, False, False),
}

CLAIMED: dict[ClaimType, str] = {
    "shared_destination": "{who} used the same server ({where})",
    "synchronized_timing": "{who} acted at the same time",
    "similar_size": "{who} sent data of similar size ({where})",
    "traffic_flood": "{who} flooded {where}",
    "persistent_channel": "{who} kept a long connection open ({where})",
    "known_service": "{where} is an approved service",
    "mostly_download": "{who} mostly downloaded from {where}",
    "text_statement": "{who} reported a text value",
    "other": "a statement of a kind that code cannot check",
}

type Record = FlowEvent | InventoryItem | TextItem


@dataclass(frozen=True)
class Measured:
    passed: bool
    statement: str
    reason: str


# ---------- Measurements shared by claims and guard ----------


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _span_s(events: list[FlowEvent]) -> float:
    first = min(_time(e.first_seen) for e in events)
    return (max(_time(e.last_seen) for e in events) - first).total_seconds()


def _start_gap_s(a: datetime, b: datetime) -> float:
    return abs((a - b).total_seconds())


def _similar(sizes: list[float]) -> bool:
    return min(sizes) > 0 and max(sizes) <= SIZE_MAX_RATIO * min(sizes)


def _packets_per_s(events: list[FlowEvent]) -> float:
    span = _span_s(events)
    return sum(e.packets for e in events) / span if span > 0 else 0.0


def _is_flood(events: list[FlowEvent]) -> bool:
    sent, received = sum(e.bytes_out for e in events), sum(e.bytes_in for e in events)
    return (
        _span_s(events) >= FLOOD_MIN_S
        and _packets_per_s(events) >= FLOOD_MIN_PACKETS_PER_S
        and received <= FLOOD_MAX_REPLY_RATIO * sent
    )


def _may_be_upload(events: list[FlowEvent], approved: set[tuple[str, str]]) -> bool:
    """A fast bulk upload also passes the flood check, because acknowledgements are tiny."""
    if all((e.dst, e.service) in approved for e in events):
        return True
    sent, flows = sum(e.bytes_out for e in events), sum(e.flows for e in events)
    return (
        all(e.replied and (e.service.startswith("tcp/") or e.service == "udp/443") for e in events)
        and sent >= UPLOAD_MIN_BYTES_PER_FLOW * flows
    )


def _is_channel(event: FlowEvent) -> bool:
    span = _span_s([event])
    return (
        event.max_duration_s >= CHANNEL_MIN_S
        and event.replied
        and span > 0
        and event.bytes_out / span <= CHANNEL_MAX_BYTES_PER_S
    )


def _is_download(events: list[FlowEvent]) -> bool:
    sent, received = sum(e.bytes_out for e in events), sum(e.bytes_in for e in events)
    return any(e.replied for e in events) and received >= max(1, DOWNLOAD_MIN_RATIO * sent)


# ---------- Wording ----------


def _who(devices: list[str]) -> str:
    return devices[0] if len(devices) == 1 else f"{len(devices)} devices each"


def _where(dst: str | None, service: str | None) -> str:
    server = dst or "no single server"
    return f"{server} on {service}" if service else server


def _flood_statement(by_device: dict[str, list[FlowEvent]], dst: str, service: str) -> str:
    rate = math.floor(min(_packets_per_s(events) for events in by_device.values()))
    who = _who(list(by_device))
    return f"{who} sent at least {rate} packets per second to {dst} over {service}."


def _channel_statement(events: list[FlowEvent], service: str) -> str:
    """Expects one longest channel event per device."""
    servers = sorted({e.dst for e in events})
    target = servers[0] if len(servers) == 1 else f"one of {len(servers)} servers"
    shortest = math.floor(min(e.max_duration_s for e in events))
    who = _who([e.src for e in events])
    return f"{who} kept a connection open to {target} on {service} for at least {shortest} s."


def _claimed_statement(claim: Claim, incident: Incident) -> str:
    """Describe an unproven claim without repeating any string the incident does not contain."""
    devices = list(dict.fromkeys(claim.device_ids))
    known_devices = {n.id for n in incident.nodes if n.role == "device"}
    servers = {e.dst for e in incident.events} | {k.dst for k in incident.inventory}
    services = {e.service for e in incident.events} | {k.service for k in incident.inventory}
    if not devices:
        who = "no named device"
    elif set(devices) <= known_devices:
        who = devices[0] if len(devices) == 1 else f"{len(devices)} devices"
    else:
        who = "a device that is not in this incident"
    dst = claim.dst if claim.dst is None or claim.dst in servers else "an unknown server"
    service = claim.service
    if service is not None and service not in services:
        service = "an unknown service"
    return f"Claimed: {CLAIMED[claim.type].format(who=who, where=_where(dst, service))}."


# ---------- Claims ----------


def check_claim(claim: Claim, incident: Incident) -> CheckedClaim:
    records: dict[str, Record] = {
        r.id: r for r in [*incident.events, *incident.texts, *incident.inventory]
    }
    cited_ids = list(dict.fromkeys(claim.evidence_ids))
    devices = list(dict.fromkeys(claim.device_ids))
    cited = [records[i] for i in cited_ids if i in records]
    texts = [r for r in cited if isinstance(r, TextItem)]
    usable = [r for r in cited if not isinstance(r, TextItem)]
    ignored = [] if claim.type == "text_statement" else [t.id for t in texts]

    def reject(code: RejectCode, reason: str, used: list[Record] | None = None) -> CheckedClaim:
        return CheckedClaim(
            claim=claim,
            status="rejected",
            statement=_claimed_statement(claim, incident),
            provenance=_provenance(used or []),
            reason_code=code,
            reason=reason,
            ignored_evidence_ids=ignored,
        )

    # Step 1: the evidence exists.
    if not cited_ids:
        return reject("unknown_evidence", "No evidence was cited.")
    if len(cited) < len(cited_ids):
        missing = len(cited_ids) - len(cited)
        return reject(
            "unknown_evidence",
            f"{missing} of {len(cited_ids)} cited evidence IDs do not exist in this incident.",
        )

    # Step 2: the devices exist and the needed fields are there.
    known_devices = {n.id for n in incident.nodes if n.role == "device"}
    if unknown := [d for d in devices if d not in known_devices]:
        return reject("unknown_device", f"{len(unknown)} named devices are not in this incident.")
    min_devices, needs_dst, needs_service = REQUIRED[claim.type]
    if len(devices) < min_devices:
        return reject("missing_field", f"This kind of claim needs {min_devices} or more devices.")
    if (needs_dst and not claim.dst) or (needs_service and not claim.service):
        return reject("missing_field", "This kind of claim must name its server and service.")

    if claim.type == "other":
        return reject("no_check_exists", "No code check exists for this kind of claim.")
    if claim.type == "text_statement":
        if len(devices) != 1 or usable or any(t.device_id != devices[0] for t in texts):
            return reject("citation_mismatch", "The cited records are not this device's texts.")
        fields = " and ".join(sorted({t.field for t in texts}))
        return CheckedClaim(
            claim=claim,
            status="untrusted",
            statement=f"{devices[0]} reports a {fields} value. It carries no weight.",
            provenance=["attacker"],
            reason_code=None,
            reason="The text exists, but the attacker can write it.",
            ignored_evidence_ids=[],
        )

    # Step 3: text a device can write never supports a claim.
    if not usable:
        return reject("attacker_only", "The only evidence cited is text the device can write.")

    # Step 4: the records are about what the claim says.
    by_device: dict[str, list[FlowEvent]] = defaultdict(list)
    for record in usable:
        if (claim.dst and record.dst != claim.dst) or (
            claim.service and record.service != claim.service
        ):
            return reject("citation_mismatch", f"{record.id} is about another server or service.")
        if isinstance(record, FlowEvent):
            if devices and record.src not in devices:
                return reject("citation_mismatch", f"{record.id} is about another device.")
            by_device[record.src].append(record)
    if claim.type == "known_service":
        # A statement about a server, not about devices, so it needs no event for each device.
        if not any(isinstance(r, InventoryItem) for r in usable):
            return reject("citation_mismatch", "No operator record was cited.")
    elif uncovered := [d for d in devices if d not in by_device]:
        return reject("citation_mismatch", f"No cited event shows {uncovered[0]} doing this.")

    # Step 5: the numbers in the records support it.
    ordered = {d: by_device[d] for d in devices if d in by_device}
    measured = _measure(claim, ordered)
    if not measured.passed:
        return reject("threshold_not_met", measured.reason, usable)
    return CheckedClaim(
        claim=claim,
        status="verified",
        statement=measured.statement,
        provenance=_provenance(usable),
        reason_code=None,
        reason=measured.reason,
        ignored_evidence_ids=ignored,
    )


def _provenance(records: list[Record]) -> list[Provenance]:
    return sorted({r.provenance for r in records}, reverse=True)


def _measure(claim: Claim, by_device: dict[str, list[FlowEvent]]) -> Measured:
    dst, service = claim.dst or "", claim.service or ""
    groups = list(by_device.values())
    match claim.type:
        case "shared_destination":
            return Measured(
                True,
                f"{_who(list(by_device))} contacted {dst} on {service}.",
                f"Each of the {len(by_device)} devices has a sensor event to this server.",
            )
        case "synchronized_timing":
            starts = [min(_time(e.first_seen) for e in events) for events in groups]
            spread = (max(starts) - min(starts)).total_seconds()
            shown = math.ceil(spread)
            where = f" on {service}" if service else ""
            return Measured(
                spread <= SYNC_MAX_S,
                f"{len(groups)} devices started within {shown} s of each other{where}.",
                f"Starts are {shown} s apart; maximum is {SYNC_MAX_S} s.",
            )
        case "similar_size":
            sizes = [median(e.median_bytes_out for e in events) for events in groups]
            low, high = min(sizes), max(sizes)
            return Measured(
                _similar(sizes),
                f"{len(groups)} devices sent typical flows of {low:.0f} to {high:.0f} bytes "
                f"on {service}.",
                f"Sizes run from {low:.0f} to {high:.0f} bytes; the largest may be at most "
                f"{SIZE_MAX_RATIO} times the smallest.",
            )
        case "traffic_flood":
            rate = math.floor(min(_packets_per_s(events) for events in groups))
            return Measured(
                all(_is_flood(events) for events in groups),
                _flood_statement(by_device, dst, service),
                f"Lowest rate {rate} packets/s; minimum is {FLOOD_MIN_PACKETS_PER_S}, for at "
                f"least {FLOOD_MIN_S} s with almost no reply.",
            )
        case "persistent_channel":
            longest = [
                max(events, key=lambda e: (_is_channel(e), e.max_duration_s)) for events in groups
            ]
            shortest = math.floor(min(e.max_duration_s for e in longest))
            return Measured(
                all(_is_channel(e) for e in longest),
                _channel_statement(longest, service),
                f"Shortest connection {shortest} s; minimum is {CHANNEL_MIN_S} s, with a reply "
                f"and at most {CHANNEL_MAX_BYTES_PER_S} bytes/s sent.",
            )
        case "mostly_download":
            sent = sum(e.bytes_out for events in groups for e in events)
            received = sum(e.bytes_in for events in groups for e in events)
            return Measured(
                all(_is_download(events) for events in groups),
                f"{_who(list(by_device))} mostly downloaded from {dst} on {service}.",
                f"In total {received} bytes in and {sent} bytes out; every device needs at least "
                f"{DOWNLOAD_MIN_RATIO} times more in than out.",
            )
        case "known_service":
            return Measured(
                True,
                f"{dst} on {service} is on the operator's list of approved services.",
                "An operator record names exactly this server and service.",
            )
        case _:
            raise AssertionError(f"no measurement for {claim.type}")


# ---------- Guard ----------


def _approved(incident: Incident) -> set[tuple[str, str]]:
    return {(k.dst, k.service) for k in incident.inventory}


def _link_event_ids(incident: Incident) -> set[str]:
    group = set(incident.group.device_ids)
    return {
        event_id
        for link in incident.links
        if link.a in group and link.b in group
        for evidence in link.evidence
        for event_id in evidence.event_ids
    }


def run_guard(incident: Incident, claims: list[CheckedClaim]) -> list[GuardFinding]:
    """Look for floods and persistent channels on every group device, claimed or not."""
    group = set(incident.group.device_ids)
    approved = _approved(incident)
    linked = _link_event_ids(incident)
    floods: dict[tuple[str, str], dict[str, list[FlowEvent]]] = defaultdict(
        lambda: defaultdict(list)
    )
    channels: dict[str, list[FlowEvent]] = defaultdict(list)
    for event in incident.events:
        if event.src not in group:
            continue
        floods[event.dst, event.service][event.src].append(event)
        if event.id in linked and (event.dst, event.service) not in approved and _is_channel(event):
            channels[event.service].append(event)

    findings = []
    for (dst, service), by_device in sorted(floods.items()):
        hits = {d: events for d, events in sorted(by_device.items()) if _is_flood(events)}
        if hits:
            findings.append(_flood_finding(dst, service, hits))
    for service, events in sorted(channels.items()):
        findings.append(_channel_finding(service, events))
    return [
        f.model_copy(update={"claimed_by_model": bool(_supporting_claims(f, claims, 1, incident))})
        for f in findings
    ]


def _finding(
    kind: str, dst: str | None, service: str, events: list[FlowEvent], statement: str
) -> GuardFinding:
    return GuardFinding(
        type=kind,
        device_ids=sorted({e.src for e in events}),
        dst=dst,
        service=service,
        event_ids=sorted(e.id for e in events),
        statement=statement,
        claimed_by_model=False,
    )


def _flood_finding(dst: str, service: str, by_device: dict[str, list[FlowEvent]]) -> GuardFinding:
    events = [e for device_events in by_device.values() for e in device_events]
    statement = _flood_statement(by_device, dst, service)
    return _finding("traffic_flood", dst, service, events, statement)


def _flood_events(finding: GuardFinding, incident: Incident) -> dict[str, list[FlowEvent]]:
    by_device: dict[str, list[FlowEvent]] = defaultdict(list)
    for event in incident.events:
        if event.id in finding.event_ids:
            by_device[event.src].append(event)
    return by_device


def _channel_finding(service: str, events: list[FlowEvent]) -> GuardFinding:
    longest: dict[str, FlowEvent] = {}
    for event in sorted(events, key=lambda e: (e.src, e.max_duration_s)):
        longest[event.src] = event
    servers = {e.dst for e in events}
    dst = servers.pop() if len(servers) == 1 else None
    statement = _channel_statement(list(longest.values()), service)
    return _finding("persistent_channel", dst, service, events, statement)


def hostile_findings(incident: Incident, guard: list[GuardFinding]) -> list[GuardFinding]:
    """The guard findings that meet Hostile A or B, narrowed to the devices and events that do."""
    events = {e.id: e for e in incident.events}
    hostile = []
    for finding in guard:
        if finding.type == "traffic_flood":  # Hostile A
            floods = {
                device: device_events
                for device, device_events in _flood_events(finding, incident).items()
                if not _may_be_upload(device_events, _approved(incident))
            }
            if len(floods) >= 2:
                narrowed = _flood_finding(finding.dst or "", finding.service, floods)
                hostile.append(
                    narrowed.model_copy(update={"claimed_by_model": finding.claimed_by_model})
                )
            continue
        matched: dict[str, FlowEvent] = {}  # Hostile B
        for a, b in combinations([events[i] for i in finding.event_ids], 2):
            if (
                a.src != b.src
                and _start_gap_s(_time(a.first_seen), _time(b.first_seen)) <= SYNC_MAX_S
                and _similar([a.median_bytes_out, b.median_bytes_out])
            ):
                matched |= {a.id: a, b.id: b}
        if matched:
            narrowed = _channel_finding(finding.service, list(matched.values()))
            hostile.append(
                narrowed.model_copy(update={"claimed_by_model": finding.claimed_by_model})
            )
    return hostile


def technique_objection(claim: Claim, incident: Incident, guard: list[GuardFinding]) -> str:
    """Why the traffic behind a verified claim is not measured attacker behaviour, or ""."""
    cited = [e for e in incident.events if e.id in claim.evidence_ids]
    if claim.type == "traffic_flood":
        if _may_be_upload(cited, _approved(incident)):
            return "This traffic may be an ordinary bulk upload."
    elif claim.type == "persistent_channel":
        channels = {e.id for e in cited if _is_channel(e)}
        hostile = {
            i
            for finding in hostile_findings(incident, guard)
            if finding.type == "persistent_channel"
            for i in finding.event_ids
        }
        if not channels or not channels <= hostile:
            return "This claim cites connections that are not part of the measured attack."
    return ""


def _supporting_claims(
    finding: GuardFinding, claims: list[CheckedClaim], min_devices: int, incident: Incident
) -> list[CheckedClaim]:
    """Verified claims of the same kind that cite the finding's own events."""
    sources = {e.id: e.src for e in incident.events if e.id in finding.event_ids}
    return [
        c
        for c in claims
        if c.status == "verified"
        and c.claim.type == finding.type
        and len({sources[i] for i in c.claim.evidence_ids if i in sources}) >= min_devices
    ]


# ---------- Verdict ----------


def decide_verdict(
    incident: Incident, claims: list[CheckedClaim], guard: list[GuardFinding]
) -> tuple[Verdict, str]:
    if hostile := hostile_findings(incident, guard):
        for finding in hostile:
            if support := _supporting_claims(finding, claims, 2, incident):
                source = _claim_name(support[0])
                return "coordinated_attack", f"{finding.statement} {source} is verified."
        return "needs_review", (
            f"The model did not establish what code found in the sensor data: "
            f"{hostile[0].statement}"
        )
    if guard:
        reason = f"Suspicious but not proven coordinated: {guard[0].statement}"
        if guard[0].type == "traffic_flood" and any(
            _may_be_upload(events, _approved(incident))
            for events in _flood_events(guard[0], incident).values()
        ):
            reason += " This may be an ordinary bulk upload."
        return "needs_review", reason
    if _all_links_explained(incident, claims):
        return "cleared", (
            "Every event that linked these devices is a download, measured by the sensor, from a "
            f"service on the operator's approved list. {_not_cleared(incident)}"
        )
    return "needs_review", (
        "The verified evidence neither proves an attack nor explains all of the shared behaviour."
    )


def _not_cleared(incident: Incident) -> str:
    """Ordinary browsing keeps long connections too, so they are counted here, not judged."""
    group, approved = set(incident.group.device_ids), _approved(incident)
    others = sum(
        e.src in group and (e.dst, e.service) not in approved and _is_channel(e)
        for e in incident.events
    )
    text = "Only this shared traffic is cleared. Other traffic from these devices is not"
    if not others:
        return f"{text}."
    rows = "1 long connection record" if others == 1 else f"{others} long connection records"
    return f"{text}, including {rows} to servers not on that list."


def _claim_name(checked: CheckedClaim) -> str:
    """A claim ID is model output too, so repeat it only if it looks like one."""
    return checked.claim.id if re.fullmatch(r"C\d{1,3}", checked.claim.id) else "A model claim"


def _all_links_explained(incident: Incident, claims: list[CheckedClaim]) -> bool:
    verified = [c.claim for c in claims if c.status == "verified"]
    approved = {(c.dst, c.service) for c in verified if c.type == "known_service"}
    downloads = {i for c in verified if c.type == "mostly_download" for i in c.evidence_ids}
    events = {e.id: e for e in incident.events}
    linked = _link_event_ids(incident)
    if not linked or not linked <= events.keys():
        return False
    explained = all(
        i in downloads and (events[i].dst, events[i].service) in approved for i in linked
    )
    return explained and {events[i].src for i in linked} >= set(incident.group.device_ids)
