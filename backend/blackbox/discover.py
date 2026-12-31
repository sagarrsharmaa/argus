"""Finds small problems that are harmless alone and keep the shop down together.

It takes a fixed list of problems, leaves out those that are not harmless enough alone, and tests
the others in twos and threes on copies of the shop, in a few processes of its own. A three around
a harmful pair is skipped. What keeps the shop down is tested again for longer, with changed
settings and in the second simulation. It gets settings only and never touches the live shop.
"""

import asyncio
import logging
import os
import signal
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from contextlib import suppress
from itertools import batched, combinations
from multiprocessing import get_context
from multiprocessing.connection import Connection
from random import Random
from threading import Thread
from typing import Any, NamedTuple

from blackbox import catalog
from blackbox.config import Fault, Scenario, SystemConfig
from blackbox.engine import simulate
from blackbox.flagship import DURATION_S, FAULT_END_S, FAULT_START_S
from blackbox.live import shop_config, storm_faults
from blackbox.metrics import CRITICAL_FAILURES, UNHEALTHY_FAILURES, UNHEALTHY_SLOWDOWN
from blackbox.reference import follow_requests
from blackbox.schemas import BreakKind, Discovery, DiscoveryStatus, FaultRequest, Weakness
from blackbox.score import STABLE_S, Score, score

# Strongest first. A crash is not small, so it is not here.
LADDER: dict[BreakKind, tuple[float, ...]] = {
    "traffic": (1.3, 1.2, 1.1),
    "latency": (100, 50, 25, 10),
    "packet_loss": (0.05, 0.025, 0.01),
    "capacity": (0.3, 0.2, 0.1),
    "error_rate": (0.05, 0.025, 0.01),
    "pool": (0.3, 0.2, 0.1),
    "cache_failure": (0.5, 0.25, 0.1),
}
MARGIN = 1.5  # less than all of a combination must be harmless at this many times the strength
WEAKER = (0.9, 0.8)
FAULT_S = FAULT_END_S - FAULT_START_S

SEARCH_S = 60.0  # real time for the search
CHECK_S = 20.0  # real time after it in which another hit may still be checked
CHUNK = 8  # combinations a worker tests at a time, so that progress and stopping stay prompt
MIN_VARIATIONS_DOWN = 6
MAX_WORKERS = 3
TELL_S = 0.3  # real time between two states with progress

CHANGED_SETTINGS = [
    (place, setting, factor)
    for place, setting in (
        ("shop", "rps"),
        ("orders", "workers"),
        ("orders", "latency_ms"),
        ("payments", "latency_ms"),
    )
    for factor in (0.9, 1.1)
]
# What reference.py really follows. It ignores some other faults without an error.
REFERENCE_FAULTS = {
    ("traffic", "users"),
    *(("latency", name) for name in ("orders", "payments", "notifications", "redis", "postgres")),
    *(("packet_loss", name) for name in ("payments", "redis", "postgres")),
}

SEARCHING = "Testing each problem alone."
CHECKING = "Checking the worst ones again."
FOUND = "Each of these is harmless alone. Together they take the shop down, and it stays down."
STOPPED = "Stopped. The shop was not touched."
SHOP_CHANGED = "The search stopped because the shop changed."
FAILED = "The search stopped with an error. The shop was not touched."

log = logging.getLogger(__name__)


class ShopBusy(Exception):
    """The shop is broken or being broken. First things first."""


class Part(NamedTuple):
    kind: BreakKind
    target: str
    magnitude: float


Parts = tuple[Part, ...]


# ---------- One test. All of this runs in the worker processes ----------


def scaled(parts: Parts, factor: float) -> Parts:
    """The same problems, weaker or stronger. For traffic, that is the size of the rise."""
    return tuple(
        part._replace(
            magnitude=1 + (part.magnitude - 1) * factor
            if part.kind == "traffic"
            else part.magnitude * factor
        )
        for part in parts
    )


def harmless(result: Score) -> bool:
    return (
        result.failed_pct < 100 * UNHEALTHY_FAILURES
        and result.latency_increase < UNHEALTHY_SLOWDOWN
        and result.recovery_s is not None
    )


def stays_down(result: Score) -> bool:
    return result.recovery_s is None and result.final_failed_pct >= 100 * CRITICAL_FAILURES


def _scenario(
    config: SystemConfig, parts: Parts, start_s: float, end_s: float, tick_ms: float
) -> Scenario:
    return Scenario(
        config=config,
        faults=tuple(
            Fault(**part._asdict(), start_s=start_s, end_s=start_s + FAULT_S) for part in parts
        ),
        duration_s=end_s,
        tick_ms=tick_ms,
    )


def quick_run(config: SystemConfig, parts: Parts) -> Score:
    return score(simulate(_scenario(config, parts, 5, 90, 200)))


def quick_runs(config: SystemConfig, chunk: Sequence[Parts]) -> list[Score]:
    return [quick_run(config, parts) for parts in chunk]


def long_run(config: SystemConfig, parts: Parts) -> Score:
    return score(simulate(_scenario(config, parts, FAULT_START_S, DURATION_S, 100)))


def small_strength(config: SystemConfig, kind: BreakKind, target: str) -> Part | None:
    """The strongest step that is harmless with the margin, or None."""
    for magnitude in LADDER[kind]:
        part = Part(kind, target, magnitude)
        if harmless(quick_run(config, scaled((part,), MARGIN))):
            return part
    return None


def reference_run(config: SystemConfig, parts: Parts) -> tuple[bool, bool]:
    """Harmless, and stays down, as the second simulation sees it."""
    outcome = follow_requests(_scenario(config, parts, FAULT_START_S, DURATION_S, 100))
    recovers = outcome.recovery_s(FAULT_END_S) is not None
    return (
        recovers and outcome.failed_pct(FAULT_START_S) < 100 * UNHEALTHY_FAILURES,
        not recovers and outcome.failed_pct(DURATION_S - STABLE_S) >= 100 * CRITICAL_FAILURES,
    )


def covered(config: SystemConfig, parts: Parts) -> bool:
    """Whether the second simulation knows all of these problems and all changed settings."""
    if any((part.kind, part.target) not in REFERENCE_FAULTS for part in parts):
        return False
    known = shop_config()
    entry = "gateway->orders"
    pools = {edge.key: edge.pool for edge in known.edges}
    call = next(edge for edge in config.edges if edge.key == entry)
    if call.breaker is not None or call.pool != pools[entry]:
        return False
    limit = next(s.rate_limit_rps for s in config.services if s.name == "gateway")
    known = known.restored("orders", config).restored(entry, config)
    known = known.changed("gateway", {"rate_limit_rps": limit})
    return known.model_copy(update={"rps": config.rps}) == config


def _with_changed_setting(
    config: SystemConfig, place: str, setting: str, factor: float
) -> SystemConfig:
    if place == "shop":
        return config.model_copy(update={"rps": config.rps * factor})
    old = getattr(next(s for s in config.services if s.name == place), setting)
    new = max(1, round(old * factor)) if isinstance(old, int) else old * factor
    return config.changed(place, {setting: new})


# ---------- The worker processes ----------


def _prepare(parent: Connection) -> None:
    os.nice(5)  # the live shop and the screen come first
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the server, which ends us
    Thread(target=_leave_with, args=(parent,), daemon=True).start()


def _leave_with(parent: Connection) -> None:
    """Nothing is ever sent. The line breaks when the search ends or the server is gone."""
    with suppress(EOFError, OSError):
        parent.recv()
    os._exit(0)


class Workers:
    """Processes, not threads: the simulator would hold up the event loop."""

    def __init__(self) -> None:
        context = get_context("spawn")
        theirs, self._line = context.Pipe(duplex=False)
        self.size = max(1, min(MAX_WORKERS, (os.cpu_count() or 1) - 2))
        self._pool = ProcessPoolExecutor(
            self.size, mp_context=context, initializer=_prepare, initargs=(theirs,)
        )

    def submit(self, work: Callable[..., Any], *args: Any) -> Future:
        return self._pool.submit(work, *args)

    async def close(self) -> None:
        """Ends them at once, also in the middle of a test, and returns when they are gone."""
        self._line.close()
        await asyncio.to_thread(self._pool.shutdown, cancel_futures=True)


async def ask(
    workers: Workers,
    work: Callable[..., Any],
    jobs: Iterable[tuple],
    done: Callable[[int, Any], None] = lambda i, result: None,
    until: float | None = None,
) -> list[Any]:
    """The results in the order of the jobs. After `until`, no more are begun: None for these.

    Only a few are handed out at a time, because what a worker has cannot be taken back.
    """
    clock = asyncio.get_running_loop().time
    todo = list(jobs)
    results: list[Any] = [None] * len(todo)
    waiting: dict[asyncio.Future, int] = {}
    begun = 0
    try:
        while True:
            while begun < len(todo) and len(waiting) < 2 * workers.size:
                if until is not None and clock() >= until:
                    break
                job = asyncio.wrap_future(workers.submit(work, *todo[begun]))
                waiting[job] = begun
                begun += 1
            if not waiting:
                return results
            ready, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for job in ready:
                i = waiting.pop(job)
                results[i] = job.result()
                done(i, results[i])
    finally:
        for job in waiting:
            job.cancel()


async def check(workers: Workers, config: SystemConfig, parts: Parts) -> Weakness | None:
    """Everything again in the longest test, and what the search did not look at. None if any of
    it speaks against this combination."""
    alone = [(part,) for part in parts]
    pairs = list(combinations(parts, 2)) if len(parts) > 2 else []
    small = [*alone, *pairs, *(scaled(each, MARGIN) for each in (*alone, *pairs))]
    weaker = [scaled(parts, factor) for factor in WEAKER]
    varied = [_with_changed_setting(config, *change) for change in CHANGED_SETTINGS]
    results: list[Score] = await ask(
        workers,
        long_run,
        [(config, each) for each in (parts, *small, *weaker)] + [(each, parts) for each in varied],
    )
    whole, rest = results[0], results[1:]
    after_small = rest[len(small) :]
    variations_down = sum(map(stays_down, after_small[len(weaker) :]))
    if not (
        stays_down(whole)
        and all(map(harmless, rest[: len(small)]))
        and variations_down >= MIN_VARIATIONS_DOWN
    ):
        return None
    still_down_at = 1.0
    for factor, result in zip(WEAKER, after_small, strict=False):
        if not stays_down(result):
            break
        still_down_at = factor

    second_opinion = covered(config, parts)
    if second_opinion:
        views = await ask(
            workers, reference_run, [(config, each) for each in (parts, *alone, *pairs)]
        )
        if not (views[0][1] and all(is_harmless for is_harmless, _ in views[1:])):
            return None
    faults = [FaultRequest(**part._asdict(), duration_s=FAULT_S) for part in parts]
    after_min = (DURATION_S - FAULT_END_S) / 60
    return Weakness(
        faults=faults,
        parts=[catalog.fault_started(fault) for fault in faults],
        text=f"In the longest test, {whole.failed_pct:.0f}% of orders failed. The shop was still "
        f"down {after_min:g} minutes after the problems had ended.",
        failed_pct=round(whole.failed_pct, 1),
        still_down_at=still_down_at,
        variations_down=variations_down,
        variations=len(varied),
        checked="confirmed" if second_opinion else "not_covered",
        others=0,
        ran=False,
    )


# ---------- The search ----------


class Search:
    """One search at a time, in the background. `discovery` is what people may know about it."""

    def __init__(
        self,
        tell: Callable[[str, str], None],
        changed: Callable[[], object],
        make_workers: Callable[[], Workers] = Workers,
    ) -> None:
        """`tell` adds an event. `changed` is called when `discovery` changed by itself."""
        self.discovery: Discovery | None = None
        self._tell = tell
        self._changed = changed
        self._make_workers = make_workers
        self._task: asyncio.Task[None] | None = None
        self._one_at_a_time = asyncio.Lock()  # until the processes are gone, not only the search
        self._searches = 0
        self._told_at = 0.0

    @property
    def running(self) -> bool:
        return self._task is not None

    def start(self, config: SystemConfig) -> None:
        """Changes nothing while a search runs."""
        if self.running:
            return
        self._searches += 1
        self.discovery = Discovery(
            id=self._searches,
            status="searching",
            tested=0,
            total=None,
            text=SEARCHING,
            also_known=False,
            result=None,
        )
        self._tell("discover", "Looking for a hidden weakness on copies of the shop.")
        self._task = asyncio.create_task(self._run(config))

    def stop(self, why: str = STOPPED) -> None:
        """No effect if nothing runs. The workers go as soon as the event loop gets to it."""
        if self._task is None:
            return
        self._task.cancel()
        self._task = None
        self._set(status="stopped", text=why)
        self._tell("discover", why)

    def clear(self) -> None:
        self.stop()
        self.discovery = None

    def shop_broken(self, faults: Sequence[FaultRequest]) -> None:
        self.stop(SHOP_CHANGED)
        result = self.discovery.result if self.discovery else None
        if result is not None and result.faults == list(faults):
            self._set(result=result.model_copy(update={"ran": True}))

    def _set(self, **changes: object) -> None:
        """A copy, because a published state must not change."""
        self.discovery = self.discovery.model_copy(update=changes)

    async def _run(self, config: SystemConfig) -> None:
        async with self._one_at_a_time:
            workers = None
            try:
                workers = self._make_workers()
                await self._search(workers, config)
            except Exception:
                log.exception("the search failed")
                self._end("failed", FAILED)
            finally:
                if workers is not None:
                    await workers.close()

    def _mine(self) -> bool:
        """Whether this is still the running search. After a stop or a reset, nothing counts."""
        return asyncio.current_task() is self._task

    def _end(self, status: DiscoveryStatus, text: str, **more: object) -> None:
        if not self._mine():
            return
        self._task = None
        self._set(status=status, text=text, **more)
        self._tell("discover", text)
        self._changed()

    def _progress(self, now: bool = False, **changes: object) -> None:
        if not self._mine():
            return
        self._set(**changes)
        time_s = asyncio.get_running_loop().time()
        if now or time_s - self._told_at >= TELL_S:
            self._told_at = time_s
            self._changed()

    async def _search(self, workers: Workers, config: SystemConfig) -> None:
        until = asyncio.get_running_loop().time() + SEARCH_S
        singles = [
            (config, kind, target)
            for kind in LADDER
            for target in catalog.targets(kind, config)
            if kind == "pool" or "->" not in target
        ]
        tested = 0

        def tested_alone(i: int, part: Part | None) -> None:
            nonlocal tested
            tested += 1
            self._progress(tested=tested)

        found = await ask(workers, small_strength, singles, tested_alone)
        small = [part for part in found if part is not None]
        self._progress(problems=len(singles), left_out=len(singles) - len(small))
        order = {part: i for i, part in enumerate(small)}
        hits: dict[Parts, Score] = {}
        hurt: dict[Parts, Score] = {}

        async def test(combos: list[Parts], total: int | None) -> None:
            chunks = list(batched(combos, CHUNK, strict=False))

            def judge(i: int, results: list[Score]) -> None:
                nonlocal tested
                tested += len(results)
                for parts, result in zip(chunks[i], results, strict=True):
                    if stays_down(result):
                        hits[parts] = result
                    elif not harmless(result):
                        hurt[parts] = result
                of_all = "" if total is None else f" of {total:,}"
                text = f"Tested {tested:,}{of_all} combinations."
                if hits:
                    text += f" {len(hits):,} kept the shop down so far."
                self._progress(tested=tested, text=text)

            self._progress(total=total)
            await ask(workers, quick_runs, [(config, chunk) for chunk in chunks], judge, until)

        # The pairs decide how many triples there are, so there is no total before.
        pairs = list(combinations(small, 2))
        await test(pairs, None)
        # A triple around a harmful pair would show nothing new.
        harmful = {*hits, *hurt}
        triples = [
            parts for parts in combinations(small, 3) if harmful.isdisjoint(combinations(parts, 2))
        ]
        Random(1).shuffle(triples)  # so that a search cut short is not one-sided
        total = len(singles) + len(pairs) + len(triples)
        await test(triples, total)

        known = {(fault.kind, fault.target) for fault in storm_faults()}
        new = [parts for parts in hits if {(p.kind, p.target) for p in parts} != known]
        also_known = len(new) < len(hits)
        if new:
            self._progress(now=True, status="checking", text=CHECKING, also_known=also_known)
        until = asyncio.get_running_loop().time() + CHECK_S
        fit = await self._with_harmless_pairs(workers, config, new, until)
        checked = len(new) - len(fit)
        weakest = await self._weakest(workers, config, fit, until)
        fit.sort(
            key=lambda parts: (
                len(parts),
                not covered(config, parts),
                weakest[parts],
                -round(hits[parts].failed_pct, 1),
                [order[part] for part in parts],
            )
        )
        cut = f"Time ran out after {tested:,} of {total:,} combinations." if tested < total else ""
        for i, parts in enumerate(fit):
            if i > 0 and asyncio.get_running_loop().time() >= until:
                break
            checked += 1
            result = await check(workers, config, parts)
            if result is not None:
                result.others = len(hits) - 1
                text = f"{FOUND} {cut}".strip()
                self._end("found", text, result=result, also_known=also_known)
                return
        text = _nothing_found(len(new), checked, also_known, list(hurt.values()), bool(cut))
        opening = cut or f"Tested {tested:,} combinations."
        self._end("none", f"{opening} {text}", also_known=also_known)

    async def _with_harmless_pairs(
        self, workers: Workers, config: SystemConfig, hits: list[Parts], until: float
    ) -> list[Parts]:
        """Without the triples in which two are nearly enough. A quick test, as there are many."""
        pairs = list({pair for parts in hits if len(parts) > 2 for pair in combinations(parts, 2)})
        chunks = list(batched(pairs, CHUNK, strict=False))
        jobs = [(config, [scaled(pair, MARGIN) for pair in chunk]) for chunk in chunks]
        results = await ask(workers, quick_runs, jobs, until=until)
        harmful = {
            pair
            for chunk, scores in zip(chunks, results, strict=True)
            for pair, result in zip(chunk, scores or (), strict=False)
            if not harmless(result)
        }
        return [parts for parts in hits if harmful.isdisjoint(combinations(parts, 2))]

    async def _weakest(
        self, workers: Workers, config: SystemConfig, hits: list[Parts], until: float
    ) -> dict[Parts, float]:
        """The weakest common strength at which each of them still keeps the shop down."""
        weakest = dict.fromkeys(hits, 1.0)
        chunks = list(batched(hits, CHUNK, strict=False))
        for factor in WEAKER:
            jobs = [(config, [scaled(parts, factor) for parts in chunk]) for chunk in chunks]
            results = await ask(workers, quick_runs, jobs, until=until)
            for chunk, scores in zip(chunks, results, strict=True):
                for parts, result in zip(chunk, scores or (), strict=False):
                    if stays_down(result):
                        weakest[parts] = factor
        return weakest


def _nothing_found(new: int, checked: int, also_known: bool, hurt: list[Score], cut: bool) -> str:
    if new:
        text = f"{new:,} new one{'' if new == 1 else 's'} kept the shop down, but "
        if checked < new:
            return f"{text}there was only time to check {checked:,} of them, and none passed."
        return f"{text}none passed every check."
    if also_known:
        text = "Only the known retry storm kept the shop down."
    else:
        text = f"None of them kept the shop down{' so far' if cut else ''}."
    if hurt:
        text += f" {len(hurt):,} still hurt customers"
        if all(result.recovery_s is not None for result in hurt):
            text += " for a while"
        worst = max(result.failed_pct for result in hurt)
        if worst >= 100 * UNHEALTHY_FAILURES:
            text += f". In the worst one, {worst:.0f}% of orders failed"
        else:
            text += ", because the shop got slow"
        text += "."
    return text
