"""Reproduces every table in docs/BLACKBOX_SIMULATOR.md.

    uv run python -m blackbox.experiments            # all tables, a few minutes
    uv run python -m blackbox.experiments fixes      # one table

"Check" columns come from the independent simulation in reference.py.
"""

import asyncio
import random
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
from typing import Any

from blackbox.config import CircuitBreaker, Fault, Mitigation, Scenario, SystemConfig
from blackbox.discover import Search
from blackbox.engine import Simulation, simulate
from blackbox.flagship import (
    DURATION_S,
    FAULT_END_S,
    FAULT_START_S,
    PAYMENT_LOSS,
    REDIS_LATENCY,
    TRAFFIC,
    retry_storm,
    shop,
)
from blackbox.reference import follow_requests
from blackbox.schemas import Discovery
from blackbox.score import compare, score

FIX_S = 120.0
FIX_END_S = 300.0
ENTRY_CALL, DATABASE_CALL, PAYMENT_CALL = "gateway->orders", "orders->postgres", "orders->payments"
FAULTS = {"traffic": TRAFFIC, "Redis": REDIS_LATENCY, "payments": PAYMENT_LOSS}


def change(kind: str, target: str, at_s: float = FIX_S, **changes: Any) -> Mitigation:
    return Mitigation(kind=kind, target=target, at_s=at_s, changes=changes)


BUDGET = change("retry_policy", ENTRY_CALL, retry_budget=0.1)
SHORT_LINE = change("load_shedding", "orders", queue=100)
SIX_REPLICAS = change("scale_out", "orders", replicas=6)
BREAKER = CircuitBreaker().model_dump()

FIXES: dict[str, tuple[Mitigation, ...]] = {
    "Do nothing": (),
    "Attempts 3 to 2": (change("retry_policy", ENTRY_CALL, attempts=2),),
    "Attempts 3 to 1": (change("retry_policy", ENTRY_CALL, attempts=1),),
    "Backoff 100 ms to 1 s": (change("retry_policy", ENTRY_CALL, backoff_ms=1000),),
    "Backoff 100 ms to 5 s": (change("retry_policy", ENTRY_CALL, backoff_ms=5000),),
    "Retry budget 10%": (BUDGET,),
    "Breaker on gateway to orders": (change("circuit_breaker", ENTRY_CALL, breaker=BREAKER),),
    "Breaker on orders to payments": (change("circuit_breaker", PAYMENT_CALL, breaker=BREAKER),),
    "Database pool 20 to 40": (change("pool_size", DATABASE_CALL, pool=40),),
    "Database pool 20 to 4": (change("pool_size", DATABASE_CALL, pool=4),),
    "Orders replicas 4 to 5": (change("scale_out", "orders", replicas=5),),
    "Orders replicas 4 to 6": (SIX_REPLICAS,),
    "Orders replicas 4 to 8": (change("scale_out", "orders", replicas=8),),
    "Gateway admits 600/s": (change("load_shedding", "gateway", rate_limit_rps=600),),
    "Gateway admits 400/s": (change("load_shedding", "gateway", rate_limit_rps=400),),
    "Gateway admits 400/s for 15 s": (
        change("load_shedding", "gateway", rate_limit_rps=400),
        change("rollback", "gateway", at_s=FIX_S + 15),
    ),
    "Orders admits 1,500/s": (change("load_shedding", "orders", rate_limit_rps=1500),),
    "Orders line 1,000 to 100": (SHORT_LINE,),
    "Budget and 6 replicas": (BUDGET, SIX_REPLICAS),
    "Budget and line 100": (BUDGET, SHORT_LINE),
}


def storm_with(target: str, **changes: Any) -> Scenario:
    return on(shop().changed(target, changes))


def on(config: SystemConfig, faults: tuple[Fault, ...] | None = None) -> Scenario:
    faults = retry_storm().faults if faults is None else faults
    return Scenario(config=config, faults=faults, duration_s=DURATION_S)


def single(kind: str, target: str, magnitude: float, end_s: float = FAULT_END_S) -> Scenario:
    fault = Fault(kind=kind, target=target, magnitude=magnitude, start_s=FAULT_START_S, end_s=end_s)
    return on(shop(), (fault,))


def percent(value: float) -> str:
    return f"{value:.1f}%"


def seconds(value: float | None) -> str:
    return "never" if value is None else f"{value:.0f} s"


def table(title: str, head: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> None:
    print(f"\n### {title}\n")
    print("|" + "|".join(f" {cell} " for cell in head) + "|")
    print("|" + "---|" * len(head))
    for row in rows:
        print("|" + "|".join(f" {cell} " for cell in row) + "|", flush=True)


def check(scenario: Scenario, since_s: float, order: str = "fifo") -> tuple[str, str]:
    """Failed share and recovery in the reference, or dashes if it does not cover the case."""
    try:
        outcome = follow_requests(scenario, scale=1.0, order=order)
    except ValueError:
        return "not covered", "not covered"
    start_s = min(since_s, FAULT_START_S) if since_s < FIX_S else since_s
    return percent(outcome.failed_pct(start_s)), seconds(outcome.recovery_s(since_s))


def judge_run(case: tuple[str, Scenario]) -> tuple[str, ...]:
    name, scenario = case
    found = score(simulate(scenario))
    ends_s = max(fault.end_s for fault in scenario.faults)
    return (
        name,
        percent(found.failed_pct),
        f"x{found.latency_increase:.1f}",
        seconds(found.recovery_s),
        found.severity,
        *check(scenario, ends_s),
    )


RUN_HEAD = ("Failed", "Slowest wait", "Recovers after", "Class", "Check: failed", "Check: recovers")


def faults(pool: ProcessPoolExecutor) -> None:
    cases = [
        (" + ".join(names), retry_storm(tuple(FAULTS[name] for name in names)))
        for size in (1, 2, 3)
        for names in combinations(FAULTS, size)
    ]
    table("Faults alone and together", ("Faults", *RUN_HEAD), pool.map(judge_run, cases))


def settings(pool: ProcessPoolExecutor) -> None:
    cases = [(f"Gateway attempts: {n}", storm_with(ENTRY_CALL, attempts=n)) for n in (1, 2, 3, 4)]
    no_retries = shop()
    for edge in no_retries.edges:
        no_retries = no_retries.changed(edge.key, {"attempts": 1})
    cases.insert(0, ("No retries anywhere", on(no_retries)))
    cases += [
        (f"Line of {n} per orders replica", storm_with("orders", queue=n))
        for n in (100, 250, 500, 750, 1000, 2000)
    ]
    table("The same faults, other settings", ("Setting", *RUN_HEAD), pool.map(judge_run, cases))


def triggers(pool: ProcessPoolExecutor) -> None:
    cases = [
        ("Payments loses 10%", single("packet_loss", "payments", 0.10)),
        ("Payments loses 15%", single("packet_loss", "payments", 0.15)),
        ("Traffic x2.0", single("traffic", "users", 2.0)),
        ("Traffic x2.3", single("traffic", "users", 2.3)),
        ("Payments down for 20 s", single("crash", "payments", 1, FAULT_START_S + 20)),
    ]
    table("One strong fault is enough", ("Fault", *RUN_HEAD), pool.map(judge_run, cases))


def fixed(fixes: tuple[Mitigation, ...]) -> Scenario:
    storm = retry_storm()
    return Scenario(
        config=storm.config, faults=storm.faults, mitigations=fixes, duration_s=FIX_END_S
    )


def check_fix(fixes: tuple[Mitigation, ...]) -> tuple[str, str]:
    return check(fixed(fixes), FIX_S)


def check_fix_random_order(fixes: tuple[Mitigation, ...]) -> tuple[str, str]:
    return check(fixed(fixes), FIX_S, "random")


def fixes(pool: ProcessPoolExecutor) -> None:
    now = Simulation(fixed(())).run(FIX_S).snapshot()
    runs = {name: Simulation.resume(now, fix).run().result() for name, fix in FIXES.items()}
    scores = compare(runs, since_s=FIX_S)
    nothing = scores["Do nothing"].failed_pct
    rows = [
        (
            name,
            percent(found.failed_pct),
            f"{found.failed_pct - nothing:+.1f}",
            percent(found.final_failed_pct),
            seconds(found.recovery_s),
            found.severity,
            *checked,
        )
        for (name, found), checked in zip(
            scores.items(), pool.map(check_fix, FIXES.values()), strict=True
        )
    ]
    head = (
        *("Change at second 120", "Failed after it", "Against doing nothing", "Failed at the end"),
        *("Recovers after", "Class", "Check: failed", "Check: recovers"),
    )
    table("Fixes, judged from second 120 to 300", head, rows)


def order(pool: ProcessPoolExecutor) -> None:
    cases = {
        "The storm": retry_storm(),
        "Line of 500 per orders replica": storm_with("orders", queue=500),
        "Gateway attempts: 2": storm_with(ENTRY_CALL, attempts=2),
    }
    runs = {
        (name, kind): pool.submit(check, scenario, FAULT_END_S, kind)
        for name, scenario in cases.items()
        for kind in ("fifo", "random")
    }
    rows = [(n, *runs[n, "fifo"].result(), *runs[n, "random"].result()) for n in cases]
    head = ("Check only", "In order: failed", "recovers", "Random order: failed", "recovers")
    table("If waiting requests were served in random order", head, rows)


def ticks(pool: ProcessPoolExecutor) -> None:
    sizes = (200.0, 100.0, 50.0, 25.0)
    runs = [retry_storm().model_copy(update={"tick_ms": size}) for size in sizes]
    rows = [
        (f"{size:.0f} ms", f"{found.failed_pct:.2f}%", seconds(found.recovery_s), found.severity)
        for size, found in zip(sizes, pool.map(score_of, runs), strict=True)
    ]
    table("Tick length", ("Tick", "Failed", "Recovers after", "Class"), rows)


def score_of(scenario: Scenario) -> Any:
    return score(simulate(scenario))


# Every number that shapes the storm: (service, call or fault, setting).
PARAMETERS = (
    ("system", "rps"),
    *(("orders", name) for name in ("workers", "queue", "latency_ms")),
    ("payments", "latency_ms"),
    *(("postgres", name) for name in ("workers", "latency_ms")),
    ("redis", "hit_ratio"),
    *((ENTRY_CALL, name) for name in ("timeout_ms", "backoff_ms")),
    (PAYMENT_CALL, "timeout_ms"),
    ("orders->redis", "timeout_ms"),
    *(("fault", kind) for kind in ("traffic", "latency", "packet_loss", "duration")),
)


def varied(scenario: Scenario, parameter: tuple[str, str], factor: float) -> Scenario:
    place, name = parameter
    config, faults = scenario.config, scenario.faults
    if place == "system":
        config = SystemConfig(rps=config.rps * factor, services=config.services, edges=config.edges)
    elif place != "fault":
        parts = {**{s.name: s for s in config.services}, **{e.key: e for e in config.edges}}
        old = getattr(parts[place], name)
        new = round(old * factor) if isinstance(old, int) else old * factor
        config = config.changed(place, {name: min(1.0, new) if name == "hit_ratio" else new})
    elif name == "duration":
        end_s = FAULT_START_S + (FAULT_END_S - FAULT_START_S) * factor
        faults = tuple(f.model_copy(update={"end_s": end_s}) for f in faults)
    else:  # for traffic, vary the size of the rise
        base = 1 if name == "traffic" else 0
        faults = tuple(
            f.model_copy(update={"magnitude": base + (f.magnitude - base) * factor})
            if f.kind == name
            else f
            for f in faults
        )
    return Scenario(config=config, faults=faults, duration_s=scenario.duration_s)


def verdict(scenario: Scenario) -> tuple[bool, bool]:
    """Does it stay down for good, and does it survive each fault alone?"""
    alone = [score_of(scenario.model_copy(update={"faults": (f,)})) for f in scenario.faults]
    survives = all(s.recovery_s is not None and s.failed_pct < 1 for s in alone)
    found = score_of(scenario)
    return found.recovery_s is None and found.final_failed_pct >= 50, survives


def robustness(pool: ProcessPoolExecutor) -> None:
    factors = (0.8, 0.9, 1.1, 1.2)
    cases = [varied(retry_storm(), p, factor) for p in PARAMETERS for factor in factors]
    verdicts = list(pool.map(verdict, cases, chunksize=4))
    words = {
        (True, True): "stays down",
        (True, False): "stays down, also after one fault",
        (False, True): "does not stay down",
        (False, False): "only after one fault",
    }
    rows = [
        (" ".join(p), *(words[v] for v in verdicts[4 * i : 4 * i + 4]))
        for i, p in enumerate(PARAMETERS)
    ]
    table("One setting changed at a time", ("Setting", "-20%", "-10%", "+10%", "+20%"), rows)
    print(f"\nStays down in {sum(v[0] for v in verdicts)} of {len(verdicts)} runs.")

    rows = []
    for spread in (0.1, 0.2):
        rng = random.Random(7)
        cases = []
        for _ in range(200):
            scenario = retry_storm()
            for parameter in PARAMETERS:
                scenario = varied(scenario, parameter, rng.uniform(1 - spread, 1 + spread))
            cases.append(scenario)
        found = list(pool.map(verdict, cases, chunksize=10))
        rows.append(
            (
                f"up to {spread:.0%}",
                f"{sum(down for down, _ in found)} of 200",
                f"{sum(down and survives for down, survives in found)} of 200",
            )
        )
    head = ("Change", "Stays down", "and survives each fault alone")
    table("All settings changed at once, at random", head, rows)


def discover(_: ProcessPoolExecutor) -> None:
    """It has its own processes, the same as in the product, and stops when its time is up."""

    async def search(config: SystemConfig) -> Discovery:
        search = Search(lambda kind, text: None, lambda: None)
        search.start(config)
        while search.running:
            await asyncio.sleep(0.1)
        return search.discovery

    rows = []
    shops = {"As it is": shop(), "Orders line 100": shop().changed("orders", {"queue": 100})}
    for name, config in shops.items():
        end = asyncio.run(search(config))
        found = end.result
        rows.append(
            (
                name,
                f"{end.tested:,} of {end.total:,}",
                f"{end.left_out} of {end.problems}",
                end.text,
                " ".join(found.parts) if found else "-",
                percent(found.failed_pct) if found else "-",
                f"{found.others:,}" if found else "-",
                found.checked if found else "-",
            )
        )
    head = ("Shop", "Tested", "Left out", "In words", "Result", "Failed", "Others", "Check")
    table("Small problems together", head, rows)


TABLES: dict[str, Callable[[ProcessPoolExecutor], None]] = {
    "faults": faults,
    "fixes": fixes,
    "settings": settings,
    "triggers": triggers,
    "order": order,
    "robustness": robustness,
    "ticks": ticks,
    "discover": discover,
}


def main(names: list[str]) -> None:
    unknown = set(names) - set(TABLES)
    if unknown:
        raise SystemExit(f"unknown table {', '.join(sorted(unknown))}; choose from {list(TABLES)}")
    with ProcessPoolExecutor() as pool:
        for name in names or TABLES:
            TABLES[name](pool)


if __name__ == "__main__":
    main(sys.argv[1:])
