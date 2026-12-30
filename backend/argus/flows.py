"""Load CTU-13 NetFlow captures as campus-source flows, with no label column."""

from pathlib import Path
from typing import Literal

import polars as pl

RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"
TUNE = ("52", "53")
HELDOUT = ("50", "51")
EXPECTED_BYTES: dict[str, int] = {
    "50": 285_841_002,
    "51": 179_074_339,
    "52": 14_596_615,
    "53": 44_718_958,
}
CAMPUS_PREFIX = "147.32."  # the monitored network of the dataset, 147.32.0.0/16
FLOW_COLUMNS = (
    "row",
    "start",
    "duration_s",
    "src",
    "dst",
    "service",
    "state",
    "packets",
    "bytes_out",
    "bytes_in",
)
UDP_LIKE = ("udp", "rtp", "rtcp", "udt")


class CaptureNotReady(Exception):
    """The capture file is missing or not completely downloaded."""


def _capture_path(capture: str) -> Path:
    if capture not in EXPECTED_BYTES:
        raise ValueError(f"Unknown capture {capture!r}.")
    path = RAW_DIR / f"{capture}.binetflow"
    size = path.stat().st_size if path.exists() else 0
    if size != EXPECTED_BYTES[capture]:
        raise CaptureNotReady(f"{path} has {size} bytes, expected {EXPECTED_BYTES[capture]}.")
    return path


def _port(name: str) -> pl.Expr:
    return pl.col(name).str.strip_chars().cast(pl.Int32, strict=False)


def read_flows(path: Path) -> pl.DataFrame:
    """Read one file. The label column is never selected, so it cannot reach detection."""
    first_octet = pl.col("DstAddr").str.extract(r"^(\d+)\.").cast(pl.Int32, strict=False)
    protocol = pl.col("Proto").str.strip_chars().str.to_lowercase()
    source_is_server = (_port("Sport") < 1024) & (_port("Dport") >= 1024)
    return (
        pl.scan_csv(path, infer_schema=False, row_index_name="line", row_index_offset=2)
        .filter(
            pl.col("SrcAddr").str.starts_with(CAMPUS_PREFIX),
            protocol.is_in(["tcp", "icmp", *UDP_LIKE]),
            first_octet < 224,
            ~pl.col("DstAddr").str.ends_with(".255"),
            (protocol == "icmp") | ~source_is_server.fill_null(False),
        )
        .select(
            row=pl.col("line").cast(pl.Int64),
            start=pl.col("StartTime").str.to_datetime("%Y/%m/%d %H:%M:%S%.f", time_unit="us"),
            duration_s=pl.col("Dur").cast(pl.Float64),
            src=pl.col("SrcAddr"),
            dst=pl.col("DstAddr"),
            service=pl.when(protocol == "icmp")
            .then(pl.lit("icmp"))
            .otherwise(
                pl.when(protocol == "tcp").then(pl.lit("tcp/")).otherwise(pl.lit("udp/"))
                + _port("Dport").cast(pl.String)
            ),
            state=pl.col("State").fill_null(""),
            packets=pl.col("TotPkts").cast(pl.Int64),
            bytes_out=pl.col("SrcBytes").cast(pl.Int64),
            bytes_in=pl.col("TotBytes").cast(pl.Int64) - pl.col("SrcBytes").cast(pl.Int64),
        )
        .filter(pl.col("service").is_not_null())
        .sort("start", "row")
        .collect(engine="streaming")
    )


def load_flows(capture: str) -> pl.DataFrame:
    return read_flows(_capture_path(capture))


def read_ground_truth(path: Path) -> dict[str, Literal["bot", "normal"]]:
    rows = (
        pl.scan_csv(path, infer_schema=False)
        .filter(pl.col("SrcAddr").str.starts_with(CAMPUS_PREFIX))
        .group_by("SrcAddr")
        .agg(
            bot=pl.col("Label").str.contains("From-Botnet", literal=True).any(),
            normal=pl.col("Label").str.contains("From-Normal", literal=True).any(),
        )
        .sort("SrcAddr")
        .collect(engine="streaming")
    )
    truth: dict[str, Literal["bot", "normal"]] = {}
    for address, bot, normal in rows.iter_rows():
        if bot:
            truth[address] = "bot"
        elif normal:
            truth[address] = "normal"
    return truth


def load_ground_truth(capture: str) -> dict[str, Literal["bot", "normal"]]:
    """Dataset labels. For eval_detection.py only; a test enforces this."""
    return read_ground_truth(_capture_path(capture))
