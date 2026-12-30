"""Per-device baseline: Isolation Forest given the same rows and alert budget as ARGUS."""

import numpy as np
import polars as pl
from sklearn.ensemble import IsolationForest

from argus.schemas import BaselineResult

SEEDS = range(10)
TREES = 100
# TCP reset without an established connection, for example S_RA.
REFUSED = r"^[^_]*S[^_]*_RA?$"
COUNT_FEATURES = [
    "flows",
    "destinations",
    "ports",
    "packets",
    "bytes_out",
    "bytes_in",
    "median_size",
    "median_duration",
]
FRACTION_FEATURES = ["failed_fraction", "icmp_fraction"]


def device_features(window: pl.DataFrame) -> pl.DataFrame:
    """One row per source device. Counts are log-scaled, fractions are left as they are."""
    failed = (pl.col("bytes_in") == 0) | pl.col("state").fill_null("").str.contains(REFUSED)
    return (
        window.group_by("src")
        .agg(
            pl.len().alias("flows"),
            pl.col("dst").n_unique().alias("destinations"),
            pl.col("service").n_unique().alias("ports"),
            pl.col("packets").sum(),
            pl.col("bytes_out").sum(),
            pl.col("bytes_in").sum(),
            pl.col("bytes_out").median().alias("median_size"),
            pl.col("duration_s").median().alias("median_duration"),
            failed.mean().alias("failed_fraction"),
            (pl.col("service") == "icmp").mean().alias("icmp_fraction"),
        )
        .with_columns(pl.col(COUNT_FEATURES).cast(pl.Float64).log1p())
        .sort("src")
    )


def rank_devices(window: pl.DataFrame, budget: int) -> dict[str, BaselineResult]:
    """Rank every device in the window and flag the `budget` most unusual ones."""
    if budget < 0:
        raise ValueError("budget must not be negative")
    if window.is_empty():
        return {}
    features = device_features(window)
    matrix = features.select(COUNT_FEATURES + FRACTION_FEATURES).to_numpy()
    forests = [IsolationForest(n_estimators=TREES, random_state=seed).fit(matrix) for seed in SEEDS]
    scores = -np.mean([forest.score_samples(matrix) for forest in forests], axis=0)
    devices = features["src"].to_list()
    order = sorted(range(len(devices)), key=lambda i: (-scores[i], devices[i]))
    return {
        devices[i]: BaselineResult(
            score=round(float(scores[i]), 6),
            rank=rank,
            of=len(devices),
            flagged=rank <= budget,
        )
        for rank, i in enumerate(order, start=1)
    }
