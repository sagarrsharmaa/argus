"""Find devices that behave alike: windows, similarity links, communities and risk.

The formulas are described in docs/ARCHITECTURE.md, section 4. Nothing here reads labels.
"""

import math
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import networkx as nx
import numpy as np
import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from argus.schemas import Group, Link, LinkEvidence

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "detection.json"
TIMING_CHUNK = 50_000
MIN_REASON_SCORE = 0.3


class DetectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window_s: int = Field(default=900, gt=0)
    step_s: int = Field(default=450, gt=0)
    bins: int = Field(default=30, gt=1)
    max_lag_bins: int = Field(default=8, ge=0)
    max_service_port: int = Field(default=32768, gt=0)
    max_key_share: float = Field(default=0.1, gt=0, le=1)
    min_key_cap: int = Field(default=3, ge=2)
    service_weight: float = Field(default=0.7, gt=0, le=1)
    evidence_weight: float = Field(default=0.8, gt=0, lt=1)
    max_evidence: int = Field(default=8, gt=0)
    edge_threshold: float = Field(default=0.7, gt=0, lt=1)
    dense_component: float = Field(default=0.5, gt=0, le=1)
    resolution: float = Field(default=2.0, gt=0)
    seed: int = 7
    min_group_risk: int = Field(default=30, ge=0, le=100)


@dataclass(frozen=True)
class WindowResult:
    start: datetime
    end: datetime
    devices: list[str]  # every active device, sorted
    links: list[Link]  # event_ids stay empty until an incident is exported
    groups: list[Group]  # highest risk first
    device_risk: dict[str, int]  # grouped devices only
    device_reasons: dict[str, list[str]]  # grouped devices only
    flows: pl.DataFrame  # the rows this window was computed from


@dataclass(frozen=True)
class _KeyUse:
    """Devices sharing one key, and what each did with it."""

    kind: str
    dst: str | None
    service: str
    devices: np.ndarray  # indexes into the window's device list
    activity: np.ndarray  # devices x bins
    median_out: np.ndarray
    flows: np.ndarray


def load_config(path: Path = CONFIG_PATH) -> DetectConfig:
    return DetectConfig.model_validate_json(path.read_text())


def window_flows(flows: pl.DataFrame, start: datetime, end: datetime) -> pl.DataFrame:
    """Rows overlapping [start, end)."""
    flow_end = pl.col("start") + pl.duration(microseconds=pl.col("duration_s") * 1e6)
    return flows.filter(pl.col("start") < end, (flow_end > start) | (pl.col("start") >= start))


def detect_windows(flows: pl.DataFrame, config: DetectConfig) -> Iterator[WindowResult]:
    if flows.is_empty():
        return
    start, last = flows["start"].min(), flows["start"].max()
    while start <= last:
        end = start + timedelta(seconds=config.window_s)
        yield detect_window(window_flows(flows, start, end), start, end, config)
        start += timedelta(seconds=config.step_s)


def detect_window(
    window: pl.DataFrame, start: datetime, end: datetime, config: DetectConfig
) -> WindowResult:
    devices = window["src"].unique().sort().to_list()
    links = _links(_shared_keys(window, start, devices, config), devices, config)
    communities = _communities(links, config)
    ranked = sorted(
        ((_group_risk(members, links), members) for members in communities),
        key=lambda item: (-item[0], item[1]),
    )
    groups, risks, reasons = [], {}, {}
    for risk, members in ranked:
        if risk < config.min_group_risk:
            continue
        inside = _links_inside(links, members)
        groups.append(
            Group(
                id=f"G{len(groups) + 1}",
                device_ids=members,
                risk=round(risk),
                reasons=_group_reasons(members, inside, window),
            )
        )
        means = {d: sum(x.score for x in inside if d in (x.a, x.b)) for d in members}
        strongest = max(means.values())
        for device in members:
            risks[device] = round(risk * means[device] / strongest)
            reasons[device] = _device_reasons(device, inside)
    return WindowResult(start, end, devices, links, groups, risks, reasons, window)


# ---------- Shared behaviour ----------


def _shared_keys(
    window: pl.DataFrame, start: datetime, devices: list[str], config: DetectConfig
) -> list[_KeyUse]:
    cap = max(config.min_key_cap, config.max_key_share * len(devices))
    bin_s = config.window_s / config.bins
    offset = (pl.col("start") - start).dt.total_microseconds() / 1e6
    rows = window.select(
        "src",
        "dst",
        "service",
        "bytes_out",
        first_bin=(offset / bin_s).floor().clip(0, config.bins - 1).cast(pl.Int64),
        last_bin=((offset + pl.col("duration_s")) / bin_s)
        .floor()
        .clip(0, config.bins - 1)
        .cast(pl.Int64),
    )
    port = pl.col("service").str.extract(r"/(\d+)$").cast(pl.Int32, strict=False).fill_null(0)
    index = {device: i for i, device in enumerate(devices)}
    uses: list[_KeyUse] = []
    for kind, key, subset in (
        ("destination", ["dst", "service"], rows),
        ("service", ["service"], rows.filter(port < config.max_service_port)),
    ):
        users = subset.group_by(key).agg(k=pl.col("src").n_unique())
        kept = users.filter(pl.col("k") >= 2, pl.col("k") <= cap)
        shared = subset.join(kept, on=key, how="semi")
        spans = shared.group_by([*key, "src"]).agg(
            "first_bin", "last_bin", median=pl.col("bytes_out").median(), n=pl.len()
        )
        for part in spans.sort([*key, "src"]).partition_by(key, maintain_order=True):
            uses.append(
                _KeyUse(
                    kind=kind,
                    dst=part["dst"][0] if kind == "destination" else None,
                    service=part["service"][0],
                    devices=np.array([index[d] for d in part["src"]]),
                    activity=np.array(
                        [
                            _activity(a.to_numpy(), b.to_numpy(), config.bins)
                            for a, b in zip(part["first_bin"], part["last_bin"], strict=True)
                        ]
                    ),
                    median_out=part["median"].to_numpy(),
                    flows=part["n"].to_numpy(),
                )
            )
    return uses


def _activity(first_bin: np.ndarray, last_bin: np.ndarray, bins: int) -> np.ndarray:
    """Mark bins each flow covers, then smooth so near misses still count."""
    edges = np.zeros(bins + 1)
    np.add.at(edges, first_bin, 1)
    np.add.at(edges, last_bin + 1, -1)
    active = (np.cumsum(edges)[:bins] > 0).astype(float)
    return np.minimum(np.convolve(active, [0.5, 1, 0.5], mode="same"), 1)


def rarity(users: int, devices: int) -> float:
    """1 when only two devices share a key, falling to 0 when everyone does."""
    return math.log(devices / users) / math.log(devices / 2) if devices > 2 else 0.0


def timing_similarity(a: np.ndarray, b: np.ndarray, max_lag: int) -> np.ndarray:
    """Best overlap of each row of a with the same row of b, allowing a small delay."""
    bins = a.shape[1]
    total = a.sum(axis=1) + b.sum(axis=1)
    best = np.zeros(len(a))
    for lag in range(-min(max_lag, bins - 1), min(max_lag, bins - 1) + 1):
        left = a[:, max(0, -lag) : bins - max(0, lag)]
        right = b[:, max(0, lag) : bins - max(0, -lag)]
        overlap = 2 * np.minimum(left, right).sum(axis=1) / total
        best = np.maximum(best, (1 - abs(lag) / bins) * overlap)
    return best


def _links(uses: list[_KeyUse], devices: list[str], config: DetectConfig) -> list[Link]:
    if not uses:
        return []
    a_parts, b_parts, key_ids = [], [], []
    base = 0
    for i, use in enumerate(uses):
        a, b = np.triu_indices(len(use.devices), k=1)
        a_parts.append(a + base)
        b_parts.append(b + base)
        key_ids.append(np.full(len(a), i))
        base += len(use.devices)
    a, b, key = np.concatenate(a_parts), np.concatenate(b_parts), np.concatenate(key_ids)
    device = np.concatenate([u.devices for u in uses])
    activity = np.concatenate([u.activity for u in uses])
    log_size = np.log2(np.concatenate([u.median_out for u in uses]) + 1)
    log_flows = np.log2(np.concatenate([u.flows for u in uses]))
    key_rarity = np.array(
        [
            rarity(len(u.devices), len(devices))
            * (config.service_weight if u.kind == "service" else 1)
            for u in uses
        ]
    )

    timing = np.concatenate(
        [
            timing_similarity(activity[a[i:j]], activity[b[i:j]], config.max_lag_bins)
            for i, j in ((i, min(i + TIMING_CHUNK, len(a))) for i in range(0, len(a), TIMING_CHUNK))
        ]
    )
    size = np.exp(-np.abs(log_size[a] - log_size[b]))
    volume = np.exp(-np.abs(log_flows[a] - log_flows[b]) / 3)
    score = key_rarity[key] * np.cbrt(timing * size * volume)

    # Strongest evidence first within each pair. Later positions break ties the same way each run.
    order = np.lexsort((key, -score, device[b], device[a]))
    by_pair: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i in order:
        by_pair[(int(device[a[i]]), int(device[b[i]]))].append(int(i))

    links = []
    for (left, right), items in by_pair.items():
        chosen, servers, services = [], set(), set()
        for i in items:
            use = uses[key[i]]
            if use.service in services or (use.dst is not None and use.dst in servers):
                continue
            services.add(use.service)
            servers.add(use.dst)
            chosen.append(i)
            if len(chosen) == config.max_evidence:
                break
        total = 1 - math.prod(1 - config.evidence_weight * float(score[i]) for i in chosen)
        if total < config.edge_threshold:
            continue
        links.append(
            Link(
                a=devices[left],
                b=devices[right],
                score=round(total, 4),
                evidence=[
                    LinkEvidence(
                        kind=uses[key[i]].kind,
                        dst=uses[key[i]].dst,
                        service=uses[key[i]].service,
                        rarity=round(float(key_rarity[key[i]]), 4),
                        timing=round(float(timing[i]), 4),
                        size=round(float(size[i]), 4),
                        volume=round(float(volume[i]), 4),
                        score=round(float(score[i]), 4),
                        event_ids=[],
                    )
                    for i in chosen
                ],
            )
        )
    return links


# ---------- Groups, risk and reasons ----------


def _communities(links: list[Link], config: DetectConfig) -> list[list[str]]:
    """Keep connected devices together if they are already tight, else split them with Louvain.

    Louvain judges a cluster against the rest of the graph, so in a quiet network it breaks up
    a perfect cluster that is the only one. The density rule does not depend on other devices.
    """
    if not links:
        return []
    names = sorted({d for link in links for d in (link.a, link.b)})
    # Integer nodes keep the result independent of Python's per-process string hashing.
    index = {name: i for i, name in enumerate(names)}
    graph = nx.Graph()
    graph.add_nodes_from(range(len(names)))
    graph.add_weighted_edges_from((index[x.a], index[x.b], x.score) for x in links)
    found, loose = [], []
    for component in nx.connected_components(graph):
        n = len(component)
        mean_score = graph.subgraph(component).size(weight="weight") / (n * (n - 1) / 2)
        (found if mean_score >= config.dense_component else loose).append(component)
    if loose:
        # The whole graph is passed, so that tight clusters still count towards its total weight.
        split = nx.community.louvain_communities(
            graph, resolution=config.resolution, seed=config.seed
        )
        loose_nodes = set().union(*loose)
        found += [members for members in split if members <= loose_nodes]
    return [sorted(names[i] for i in members) for members in found if len(members) >= 2]


def _links_inside(links: list[Link], members: list[str]) -> list[Link]:
    inside = set(members)
    return [x for x in links if x.a in inside and x.b in inside]


def _group_risk(members: list[str], links: list[Link]) -> float:
    n = len(members)
    total = sum(x.score for x in _links_inside(links, members))
    return 100 * total / (n * (n - 1) / 2) * (1 - 1 / n)


def _describe(kind: str, dst: str | None, service: str) -> str:
    return f"{dst} on {service}" if kind == "destination" else f"the uncommon service {service}"


def _strongest(links: list[Link]) -> list[tuple[tuple[str, str | None, str], list, set[str]]]:
    """Evidence items merged over links, those explaining most first."""
    items: dict[tuple[str, str | None, str], list[LinkEvidence]] = defaultdict(list)
    users: dict[tuple[str, str | None, str], set[str]] = defaultdict(set)
    for link in links:
        for item in link.evidence:
            if item.score < MIN_REASON_SCORE:
                continue
            key = (item.kind, item.dst, item.service)
            items[key].append(item)
            users[key].update((link.a, link.b))
    order = sorted(items, key=lambda k: (-sum(x.score for x in items[k]), k[2], k[1] or ""))
    return [(key, items[key], users[key]) for key in order]


def _likeness(items: list[LinkEvidence]) -> str:
    timing, size = (float(np.mean([getattr(x, f) for x in items])) for f in ("timing", "size"))
    return f"timing similarity {timing:.2f} and size similarity {size:.2f} out of 1"


def _group_reasons(members: list[str], links: list[Link], window: pl.DataFrame) -> list[str]:
    active = window["src"].n_unique()
    reasons = []
    for (kind, dst, service), items, users in _strongest(links)[:3]:
        same_key = pl.col("service") == service
        if kind == "destination":
            same_key &= pl.col("dst") == dst
        total = window.filter(same_key)["src"].n_unique()
        reasons.append(
            f"{len(users)} of {len(members)} grouped devices used {_describe(kind, dst, service)}, "
            f"which only {total} of {active} active devices used; {_likeness(items)}."
        )
    return reasons


def _device_reasons(device: str, links: list[Link]) -> list[str]:
    own = [x for x in links if device in (x.a, x.b)]
    return [
        f"Used {_describe(*key)} like {len(users) - 1} other grouped "
        f"{'device' if len(users) == 2 else 'devices'}; {_likeness(items)}."
        for key, items, users in _strongest(own)[:3]
    ]
