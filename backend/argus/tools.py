"""Read-only investigation tools over one in-memory incident. They can do nothing else."""

from collections.abc import Callable
from typing import Any

from argus.schemas import FlowEvent, Incident, InventoryItem, Mode, Model, TextItem

Record = FlowEvent | TextItem | InventoryItem
ToolResult = tuple[dict[str, Any], list[str]]

# Tool name -> (required argument or None, description shown to the model).
TOOLS: dict[str, tuple[str | None, str]] = {
    "group_links": (None, "why the detector linked these devices, with the event IDs behind it"),
    "device_events": ("device_id", "traffic sent by one device, one record per server and service"),
    "device_texts": (
        "device_id",
        "text recorded for one device: hostname, user agent, log message",
    ),
    "server_events": ("dst", "traffic to one server from any device"),
    "inventory": (None, "the operator's list of approved services"),
}

# Neither model may learn which records were planted or invented.
HIDDEN = {"argus": {"synthetic", "injected"}, "naive": {"synthetic", "injected", "provenance"}}


class EvidenceStore:
    """Looks up any evidence record of one incident by its ID."""

    def __init__(self, incident: Incident) -> None:
        records: list[Record] = [*incident.events, *incident.texts, *incident.inventory]
        self._records = {record.id: record for record in records}

    def get(self, evidence_id: str) -> Record | None:
        return self._records.get(evidence_id)

    def flow(self, evidence_id: str) -> FlowEvent | None:
        record = self.get(evidence_id)
        return record if isinstance(record, FlowEvent) else None


def run_tool(incident: Incident, name: str, args: dict[str, str], mode: Mode) -> ToolResult:
    """Return (result for the model, evidence IDs in it). Bad requests return {"error": ...}."""
    if name not in TOOLS:
        return {"error": f"Unknown tool. Use one of: {', '.join(TOOLS)}."}, []
    argument = TOOLS[name][0]
    expected = {argument} if argument else set()
    if set(args) != expected:
        return {"error": f"{name} takes {argument or 'no arguments'}."}, []
    return _HANDLERS[name](incident, args.get(argument or "", ""), mode)


def _group_links(incident: Incident, _: str, mode: Mode) -> ToolResult:
    ids = [i for link in incident.links for item in link.evidence for i in item.event_ids]
    return {"links": [link.model_dump() for link in incident.links]}, list(dict.fromkeys(ids))


def _device_events(incident: Incident, device_id: str, mode: Mode) -> ToolResult:
    if not _is_device(incident, device_id):
        return {"error": "No such device in this incident."}, []
    return _records("events", [e for e in incident.events if e.src == device_id], mode)


def _device_texts(incident: Incident, device_id: str, mode: Mode) -> ToolResult:
    if not _is_device(incident, device_id):
        return {"error": "No such device in this incident."}, []
    return _records("texts", [t for t in incident.texts if t.device_id == device_id], mode)


def _server_events(incident: Incident, dst: str, mode: Mode) -> ToolResult:
    events = [e for e in incident.events if e.dst == dst]
    if not events:
        return {"error": "No traffic to that server in this incident."}, []
    return _records("events", events, mode)


def _inventory(incident: Incident, _: str, mode: Mode) -> ToolResult:
    return _records("approved_services", incident.inventory, mode)


_HANDLERS: dict[str, Callable[[Incident, str, Mode], ToolResult]] = {
    "group_links": _group_links,
    "device_events": _device_events,
    "device_texts": _device_texts,
    "server_events": _server_events,
    "inventory": _inventory,
}


def _is_device(incident: Incident, device_id: str) -> bool:
    return device_id in incident.group.device_ids or any(
        node.id == device_id and node.role == "device" for node in incident.nodes
    )


def _records[T: Model](key: str, records: list[T], mode: Mode) -> ToolResult:
    rows = [record.model_dump(exclude=HIDDEN[mode]) for record in records]
    return {key: rows}, [row["id"] for row in rows]
