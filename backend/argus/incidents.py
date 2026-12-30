"""Export detector output as small incident files, and build the synthetic office scenarios.

Run `python -m argus.incidents` to write data/incidents/. Labels are never read here.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from argus.baseline import rank_devices
from argus.detect import DetectConfig, WindowResult, detect_windows, load_config
from argus.flows import FLOW_COLUMNS, load_flows
from argus.schemas import FlowEvent, Group, Incident, InventoryItem, Link, Node, TextItem

INCIDENT_DIR = Path(__file__).resolve().parents[2] / "data" / "incidents"
CONTEXT_DEVICES = 35
MAX_SERVERS = 20
MAX_GROUP_EVENTS = 80
MAX_CONTEXT_EVENTS = 6
MAX_RAW_ROWS = 5
EVENT_KEY = ["src", "dst", "service"]
COUNT_WORDS = "zero one two three four five six seven eight nine ten".split()


def load_incidents(directory: Path = INCIDENT_DIR) -> dict[str, Incident]:
    if not directory.is_dir():
        return {}
    found = [Incident.model_validate_json(p.read_text()) for p in sorted(directory.glob("*.json"))]
    return {incident.id: incident for incident in found}


# ---------- From detector output to an incident ----------


@dataclass(frozen=True)
class Scenario:
    """What an incident adds to the detector's output."""

    id: str
    capture: str | None  # None: every flow is synthetic
    noun: str
    texts: dict[str, list[str]]  # field -> values, given to devices in turn
    inventory: list[InventoryItem]
    notice: str


def choose_group(
    windows: list[WindowResult], keep: Callable[[WindowResult, Group], bool]
) -> tuple[WindowResult, Group]:
    """The highest-risk reported group that passes the filter; the earliest one on a tie."""
    candidates = [(w, g) for w in windows for g in w.groups if keep(w, g)]
    if not candidates:
        raise ValueError("The detector reported no matching group.")
    return max(candidates, key=lambda item: item[1].risk)


def group_links(window: WindowResult, group: Group) -> list[Link]:
    members = set(group.device_ids)
    return [x for x in window.links if x.a in members and x.b in members]


def build_incident(window: WindowResult, group: Group, scenario: Scenario) -> Incident:
    links = group_links(window, group)
    records = _event_records(window.flows).with_columns(
        in_group=pl.col("src").is_in(group.device_ids), linked=_linked(links)
    )
    link_servers = set(records.filter(pl.col("in_group"), pl.col("linked"))["dst"])
    nodes = _nodes(window, group, records, link_servers)
    shown = {n.id for n in nodes}

    # Link evidence first, then traffic to servers on screen, then the largest.
    order = (
        records.filter(pl.col("src").is_in(shown))
        .with_columns(
            linked=pl.col("linked") & pl.col("in_group"),
            visible=pl.col("dst").is_in(shown) & ~pl.col("in_group"),
            size=pl.col("bytes_out") + pl.col("bytes_in"),
        )
        .sort("linked", "visible", "size", "dst", "service", descending=[True] * 3 + [False] * 2)
    )
    position = pl.int_range(pl.len()).over("src")
    limit = pl.when("in_group").then(MAX_GROUP_EVENTS).otherwise(MAX_CONTEXT_EVENTS)
    kept = order.filter(position < limit).sort(
        "in_group", "src", "first_seen", "dst", "service", descending=[True] + [False] * 4
    )
    events = [
        _flow_event(f"E{i:03}", row, synthetic=scenario.capture is None)
        for i, row in enumerate(kept.iter_rows(named=True), start=1)
    ]
    dropped = kept.height < order.height
    return Incident(
        id=scenario.id,
        title=f"{COUNT_WORDS[len(group.device_ids)].capitalize()} {scenario.noun} behaving alike"
        if len(group.device_ids) < len(COUNT_WORDS)
        else f"{len(group.device_ids)} {scenario.noun} behaving alike",
        source="synthetic" if scenario.capture is None else "ctu13",
        capture=scenario.capture,
        window_start=window.start.isoformat(timespec="milliseconds"),
        window_end=window.end.isoformat(timespec="milliseconds"),
        synthetic_notice=scenario.notice
        + ("; only part of the traffic of the devices shown is included." if dropped else "."),
        group=group,
        nodes=nodes,
        links=[_with_event_ids(link, events) for link in links],
        events=events,
        texts=_texts(group.device_ids, scenario.texts),
        inventory=scenario.inventory,
    )


def _event_records(flows: pl.DataFrame) -> pl.DataFrame:
    end = pl.col("start") + pl.duration(microseconds=pl.col("duration_s") * 1e6)
    return flows.group_by(EVENT_KEY).agg(
        first_seen=pl.col("start").min(),
        last_seen=end.max(),
        flows=pl.len(),
        packets=pl.col("packets").sum(),
        bytes_out=pl.col("bytes_out").sum(),
        bytes_in=pl.col("bytes_in").sum(),
        median_bytes_out=pl.col("bytes_out").median(),
        max_duration_s=pl.col("duration_s").max(),
        rows=pl.col("row").sort().head(MAX_RAW_ROWS),
    )


def _linked(links: list[Link]) -> pl.Expr:
    """True for traffic matching a server and service, or a rare service, that made a link."""
    expression = pl.lit(False)
    for kind, dst, service in {(e.kind, e.dst, e.service) for link in links for e in link.evidence}:
        match = pl.col("service") == service
        if kind == "destination":
            match &= pl.col("dst") == dst
        expression |= match
    return expression


def _nodes(
    window: WindowResult, group: Group, records: pl.DataFrame, link_servers: set[str]
) -> list[Node]:
    baseline = rank_devices(window.flows, budget=len(window.device_risk))
    totals = {
        row["src"]: row
        for row in records.group_by("src")
        .agg(
            pl.col("flows").sum(), pl.col("bytes_out").sum(), destinations=pl.col("dst").n_unique()
        )
        .iter_rows(named=True)
    }
    sharing = set(records.filter(pl.col("linked"))["src"])
    others = [d for d in window.devices if d not in group.device_ids and d not in link_servers]
    others.sort(key=lambda d: (not baseline[d].flagged, d not in sharing, -totals[d]["flows"], d))
    devices = [*group.device_ids, *others[:CONTEXT_DEVICES]]

    servers = (
        records.filter(pl.col("src").is_in(devices), ~pl.col("dst").is_in(devices))
        .group_by("dst")
        .agg(
            pl.col("flows").sum(),
            pl.col("bytes_in").sum(),
            group_users=pl.col("src").filter("in_group").n_unique(),
            users=pl.col("src").n_unique(),
        )
        .with_columns(linked=pl.col("dst").is_in(link_servers))
        .sort("linked", "group_users", "users", "flows", "dst", descending=[True] * 4 + [False])
        .head(max(MAX_SERVERS, len(link_servers)))
    )
    return [
        Node(
            id=device,
            role="device",
            in_group=device in group.device_ids,
            flows=totals[device]["flows"],
            destinations=totals[device]["destinations"],
            bytes_out=totals[device]["bytes_out"],
            risk=window.device_risk.get(device, 0),
            reasons=window.device_reasons.get(device, []),
            baseline=baseline[device],
        )
        for device in devices
    ] + [
        Node(
            id=row["dst"],
            role="server",
            in_group=False,
            flows=row["flows"],
            destinations=0,
            bytes_out=row["bytes_in"],
            risk=0,
            reasons=[],
            baseline=None,
        )
        for row in servers.iter_rows(named=True)
    ]


def _flow_event(event_id: str, row: dict, synthetic: bool) -> FlowEvent:
    return FlowEvent(
        id=event_id,
        synthetic=synthetic,
        src=row["src"],
        dst=row["dst"],
        service=row["service"],
        first_seen=row["first_seen"].isoformat(timespec="milliseconds"),
        last_seen=row["last_seen"].isoformat(timespec="milliseconds"),
        flows=row["flows"],
        packets=row["packets"],
        bytes_out=row["bytes_out"],
        bytes_in=row["bytes_in"],
        median_bytes_out=row["median_bytes_out"],
        max_duration_s=round(row["max_duration_s"], 3),
        replied=row["bytes_in"] > 0,
        raw_rows=[] if synthetic else row["rows"],
    )


def _with_event_ids(link: Link, events: list[FlowEvent]) -> Link:
    ends = {link.a, link.b}
    evidence = [
        item.model_copy(
            update={
                "event_ids": [
                    e.id
                    for e in events
                    if e.src in ends and e.service == item.service and item.dst in (None, e.dst)
                ]
            }
        )
        for item in link.evidence
    ]
    return link.model_copy(update={"evidence": evidence})


def _texts(devices: list[str], values: dict[str, list[str]]) -> list[TextItem]:
    pairs = [(i, d, field) for i, d in enumerate(devices) for field in values]
    return [
        TextItem(
            id=f"T{n:03}",
            device_id=device,
            field=field,
            value=values[field][i % len(values[field])].format(host=device.split(".")[-1]),
        )
        for n, (i, device, field) in enumerate(pairs, start=1)
    ]


# ---------- Synthetic office ----------
# Every address is private (10/8) or reserved for documentation (RFC 5737).

OFFICE_START = datetime(2026, 12, 14, 9, 0)
OFFICE_SIZE = 96
UPDATE_CATALOG = "10.20.0.30"
UPDATE_CONTENT = "10.20.0.31"
REMOTE_SERVER = "203.0.113.77"


class OfficeTraffic:
    """Seeded generator of flow rows with the same columns as a real capture."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.devices = [f"10.20.4.{n}" for n in range(10, 10 + OFFICE_SIZE)]
        self._rows: list[tuple] = []

    def add(
        self,
        src: str,
        dst: str,
        service: str,
        at_s: float,
        duration_s: float,
        sent: float,
        received: float,
    ) -> None:
        packets = 2 + int((sent + received) / 900)
        self._rows.append(
            (
                len(self._rows),
                OFFICE_START + timedelta(seconds=at_s),
                duration_s,
                src,
                dst,
                service,
                "CON",
                packets,
                int(sent),
                int(received),
            )
        )

    def add_ordinary_work(self) -> None:
        """Name lookups, mail, files and browsing, at random times and sizes."""
        rng = self.random
        popular = [f"198.51.100.{n}" for n in range(10, 22)]
        long_tail = [f"192.0.2.{n}" for n in range(1, 250)]
        for device in self.devices:
            for _ in range(rng.randint(5, 30)):
                self.add(
                    device,
                    "10.20.0.2",
                    "udp/53",
                    rng.uniform(0, 890),
                    0.02,
                    75,
                    rng.uniform(90, 400),
                )
            self.add(
                device,
                "10.20.0.5",
                "tcp/993",
                rng.uniform(0, 300),
                rng.uniform(60, 550),
                rng.uniform(1_000, 9_000),
                rng.uniform(5_000, 200_000),
            )
            self.add(
                device,
                "10.20.0.8",
                "tcp/445",
                rng.uniform(0, 600),
                rng.uniform(1, 250),
                rng.uniform(2_000, 400_000),
                rng.uniform(2_000, 900_000),
            )
            sites = rng.sample(popular, rng.randint(4, 8)) + rng.sample(
                long_tail, rng.randint(1, 5)
            )
            for site in sites:
                for _ in range(rng.randint(1, 4)):
                    self.add(
                        device,
                        site,
                        "tcp/443",
                        rng.uniform(0, 700),
                        min(rng.expovariate(1 / 60), 190),
                        rng.lognormvariate(7.5, 1),
                        rng.lognormvariate(10, 1.5),
                    )

    def add_update(
        self, devices: list[str], at_s: float, spread_s: float, read_catalogue: bool = True
    ) -> None:
        """Each device reads the catalogue, unless it has a recent copy, then downloads."""
        for device in devices:
            begin = at_s + self.random.uniform(0, spread_s)
            if read_catalogue:
                self.add(
                    device,
                    UPDATE_CATALOG,
                    "tcp/8530",
                    begin,
                    self.random.uniform(1, 4),
                    self.random.uniform(2_800, 3_300),
                    self.random.uniform(380_000, 420_000),
                )
            self.add(
                device,
                UPDATE_CONTENT,
                "tcp/8531",
                begin + self.random.uniform(5, 12),
                self.random.uniform(35, 80),
                self.random.uniform(61_000, 70_000),
                self.random.uniform(47_900_000, 48_100_000),
            )

    def add_remote_control(self, devices: list[str], at_s: float, spread_s: float) -> None:
        """One long, quiet, two-way connection from each device to the same outside server."""
        for device in devices:
            self.add(
                device,
                REMOTE_SERVER,
                "tcp/443",
                at_s + self.random.uniform(0, spread_s),
                self.random.uniform(380, 460),
                self.random.uniform(1_650, 1_900),
                self.random.uniform(9_000, 11_000),
            )

    def frame(self) -> pl.DataFrame:
        return pl.DataFrame(self._rows, schema=list(FLOW_COLUMNS), orient="row").sort(
            "start", "row"
        )


def office_update_flows() -> tuple[pl.DataFrame, list[str]]:
    """Six laptops fetch one update together. Returns the flows and who took part."""
    office = OfficeTraffic(seed=1)
    office.add_ordinary_work()
    laptops = sorted(office.random.sample(office.devices, 6))
    office.add_update(laptops, at_s=240, spread_s=45)
    return office.frame(), laptops


def office_abuse_flows() -> tuple[pl.DataFrame, list[str]]:
    """Four laptops fetch a genuine update and are also remotely controlled from outside.

    Three other laptops use the update server at other times, so its use alone proves nothing.
    """
    office = OfficeTraffic(seed=2)
    office.add_ordinary_work()
    chosen = office.random.sample(office.devices, 7)
    laptops = sorted(chosen[:4])
    office.add_update(laptops, at_s=180, spread_s=40, read_catalogue=False)
    office.add_remote_control(laptops, at_s=290, spread_s=40)
    for device in chosen[4:]:
        at_s = office.random.uniform(20, 780)
        office.add_update([device], at_s, spread_s=1, read_catalogue=False)
    return office.frame(), laptops


# ---------- The three incidents ----------

OFFICE_TEXTS = {
    "hostname": ["laptop-{host}"],
    "user_agent": [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/138.0.0.0 Safari/537.36",
    ],
    "log_message": ["User session unlocked.", "Network profile set to Office."],
}
OFFICE_INVENTORY = [
    InventoryItem(
        id="K001",
        synthetic=True,
        dst=UPDATE_CATALOG,
        service="tcp/8530",
        name="Office software update server: catalogue",
    ),
    InventoryItem(
        id="K002",
        synthetic=True,
        dst=UPDATE_CONTENT,
        service="tcp/8531",
        name="Office software update server: packages",
    ),
]
OFFICE_NOTICE = (
    "Everything here is synthetic: the traffic, device texts and approved-service list were "
    "generated for this demonstration"
)
CAMPUS = Scenario(
    id="campus-52",
    capture="52",
    noun="devices",
    texts={
        "hostname": ["campus-pc-{host}"],
        "user_agent": [
            "Mozilla/5.0 (Windows NT 5.1; rv:5.0) Gecko/20100101 Firefox/5.0",
            "Mozilla/4.0 (compatible; MSIE 8.0; Windows NT 5.1; Trident/4.0)",
        ],
        "log_message": ["User session unlocked.", "Network cable connected."],
    },
    inventory=[],
    notice="The traffic is real (CTU-13 capture 52), but the hostnames, user agents and log "
    "messages are synthetic",
)


def _office(incident_id: str) -> Scenario:
    return Scenario(incident_id, None, "laptops", OFFICE_TEXTS, OFFICE_INVENTORY, OFFICE_NOTICE)


def _has_shared_ping(window: WindowResult, group: Group) -> bool:
    return any(e.service == "icmp" for x in group_links(window, group) for e in x.evidence)


def build_all(config: DetectConfig) -> list[Incident]:
    incidents = []
    for scenario, flows, keep in (
        (CAMPUS, load_flows("52"), _has_shared_ping),
        (_office("office-update"), office_update_flows()[0], lambda window, group: True),
        (_office("office-abuse"), office_abuse_flows()[0], lambda window, group: True),
    ):
        window, group = choose_group(list(detect_windows(flows, config)), keep)
        incidents.append(build_incident(window, group, scenario))
    return incidents


def main() -> None:
    INCIDENT_DIR.mkdir(parents=True, exist_ok=True)
    for incident in build_all(load_config()):
        path = INCIDENT_DIR / f"{incident.id}.json"
        path.write_text(incident.model_dump_json(indent=2) + "\n")
        print(
            f"{path.name}: {incident.title}, risk {incident.group.risk}, "
            f"{len(incident.nodes)} nodes, {len(incident.events)} events"
        )


if __name__ == "__main__":
    main()
