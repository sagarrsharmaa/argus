"""The search for a hidden weakness: what it calls small, what it accepts, and how it ends."""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future
from itertools import combinations
from multiprocessing import active_children

import pytest

from blackbox import catalog, discover
from blackbox.casework import Detective
from blackbox.config import CircuitBreaker
from blackbox.discover import Part, Parts, Search, Workers, check, covered, small_strength
from blackbox.live import shop_config
from blackbox.runtime import Runtime
from blackbox.schemas import FaultRequest
from blackbox.score import Score

RUSH = Part("traffic", "users", 1.3)
SLOW_ORDERS = Part("latency", "orders", 50)
SLOW_CACHE = Part("latency", "redis", 100)
LOST_PAYMENTS = Part("packet_loss", "payments", 0.05)
LOST_DATABASE = Part("packet_loss", "postgres", 0.05)
FEWER_WORKERS = Part("capacity", "orders", 0.3)
BREAKER = CircuitBreaker().model_dump()


def result(failed: float = 0.0, down: bool = False) -> Score:
    final, recovery_s = (100.0, None) if down else (0.0, 0.0)
    return Score(failed, final, (), 0.0, (), 0, 1.0, recovery_s, "harmless")


class Rules:
    """Workers that answer at once by a rule, or later if `held`."""

    size = 2

    def __init__(self, judge: Callable[[Parts], Score], held: bool = False) -> None:
        self.judge = judge
        self.held = held
        self.waiting: list[tuple[Future, Callable, tuple]] = []
        self.seen: list[Parts] = []
        self.finished = 0
        self.closed = False

    def submit(self, work: Callable, *args: object) -> Future:
        future: Future = Future()
        future.set_running_or_notify_cancel()  # like a test that has begun: it cannot be taken back
        self.waiting.append((future, work, args))
        if not self.held:
            self.release()
        return future

    def release(self) -> None:
        for future, work, args in self.waiting:
            try:
                future.set_result(self.answer(work.__name__, *args))
            except Exception as error:
                future.set_exception(error)
        self.waiting.clear()

    def answer(self, work: str, config: object, *args: object) -> object:
        if work == "small_strength":
            self.finished += 1
            kind, target = args
            return Part(kind, target, discover.LADDER[kind][0])
        if work == "quick_runs":
            self.finished += len(args[0])
            self.seen += args[0]
            return [self.judge(parts) for parts in args[0]]
        score = self.judge(args[0])
        if work == "reference_run":
            return discover.harmless(score), discover.stays_down(score)
        assert work == "long_run"
        return score

    async def close(self) -> None:
        self.closed = True


def names(parts: Parts) -> set[str]:
    return {f"{part.kind} {part.target}" for part in parts}


@pytest.fixture
def few(monkeypatch) -> None:
    """Six problems instead of 31."""
    monkeypatch.setattr(
        discover,
        "LADDER",
        {kind: discover.LADDER[kind] for kind in ("traffic", "latency", "capacity")},
    )
    targets = {
        "traffic": ["users"],
        "latency": ["orders", "redis", "auth"],
        "capacity": ["orders", "auth"],
    }
    monkeypatch.setattr(discover.catalog, "targets", lambda kind, config: targets[kind])


async def finish(search: Search) -> None:
    async with asyncio.timeout(60):
        while search.running:
            await asyncio.sleep(0.005)


def play(workers: Rules) -> tuple[Search, list, list[str]]:
    """A whole search: the search, every published discovery and the events."""
    published: list = []
    events: list[str] = []

    async def scenario() -> Search:
        search = Search(
            lambda kind, text: events.append(text),
            lambda: published.append(search.discovery),
            lambda: workers,
        )
        search.start(shop_config())
        await finish(search)
        await asyncio.sleep(0)
        return search

    return asyncio.run(scenario()), published, events


# ---------- What is small, and what is accepted ----------


def test_only_problems_with_a_margin_are_small() -> None:
    config = shop_config()
    assert small_strength(config, "latency", "redis") == SLOW_CACHE
    assert small_strength(config, "latency", "postgres") == Part("latency", "postgres", 10)
    crowded = config.model_copy(update={"rps": 3000})
    assert small_strength(crowded, "traffic", "users") is None
    assert "crash" not in discover.LADDER


def test_a_stronger_problem_stays_possible() -> None:
    config = shop_config()
    for kind, ladder in discover.LADDER.items():
        for target in catalog.targets(kind, config):
            [part] = discover.scaled((Part(kind, target, ladder[0]),), discover.MARGIN)
            catalog.check_fault(FaultRequest(**part._asdict(), duration_s=60), config)
    [rush] = discover.scaled((RUSH,), 1.5)
    assert rush.magnitude == pytest.approx(1.45)


def test_the_checks_accept_only_what_both_simulations_agree_on(monkeypatch) -> None:
    async def scenario() -> None:
        workers = Workers()
        config = shop_config()
        try:
            good = await check(workers, config, (SLOW_CACHE, LOST_DATABASE))
            assert good is not None and good.checked == "confirmed"
            assert good.failed_pct > 50 and good.still_down_at < 1
            assert good.variations_down >= 6 and good.variations == 8
            assert [fault.duration_s for fault in good.faults] == [60, 60]
            assert good.parts[1] == "Database loses calls: 5% never get an answer."
            assert "2.5 minutes after the problems had ended" in good.text
            # Harmless together.
            assert await check(workers, config, (RUSH, SLOW_CACHE)) is None
            # A pair in it does harm at 1.5 times its strength, but not at 1.3 times.
            three = (RUSH, SLOW_ORDERS, SLOW_CACHE)
            assert await check(workers, config, three) is None
            monkeypatch.setattr(discover, "MARGIN", 1.0)
            assert await check(workers, config, three) is not None
            # Now only the second simulation speaks: two of these are enough for it.
            assert await check(workers, config, (RUSH, LOST_PAYMENTS, LOST_DATABASE)) is None
            monkeypatch.setattr(discover, "covered", lambda *_: False)
            unsure = await check(workers, config, (RUSH, LOST_PAYMENTS, LOST_DATABASE))
            assert unsure is not None and unsure.checked == "not_covered"
        finally:
            await workers.close()

    asyncio.run(scenario())


def test_only_what_the_second_simulation_follows_counts_as_covered() -> None:
    config = shop_config()
    known = (RUSH, SLOW_ORDERS, SLOW_CACHE, LOST_PAYMENTS, LOST_DATABASE)
    assert covered(config, known)
    for unknown in (
        FEWER_WORKERS,
        Part("error_rate", "orders", 0.05),
        Part("pool", "orders->postgres", 0.3),
        Part("cache_failure", "redis", 0.5),
        Part("packet_loss", "gateway", 0.01),
        Part("packet_loss", "orders", 0.05),
        Part("packet_loss", "notifications", 0.05),
        Part("latency", "gateway", 10),
        Part("latency", "auth", 10),
    ):
        assert not covered(config, (RUSH, unknown)), unknown


def test_changed_settings_that_the_second_simulation_ignores_are_not_covered() -> None:
    config = shop_config()
    for target, changes in (
        ("orders", {"queue": 100, "replicas": 6}),
        ("gateway->orders", {"attempts": 2, "retry_budget": 0.1}),
        ("gateway", {"rate_limit_rps": 1500}),
    ):
        assert covered(config.changed(target, changes), (RUSH,)), target
    for target, changes in (
        ("gateway->orders", {"breaker": BREAKER}),
        ("orders->payments", {"breaker": BREAKER}),
        ("orders->postgres", {"pool": 40}),
        ("payments", {"rate_limit_rps": 1500}),
        ("postgres", {"workers": 16}),
    ):
        assert not covered(config.changed(target, changes), (RUSH,)), target


# ---------- The search with rules instead of a simulator ----------


def test_it_tests_everything_once_and_never_builds_on_a_harmful_pair(few, monkeypatch) -> None:
    monkeypatch.setattr(discover, "TELL_S", 0)
    harmful, deadly = {"latency redis", "latency auth"}, {"capacity auth", "latency auth"}
    trio = {"traffic users", "capacity orders", "capacity auth"}

    def judge(parts: Parts) -> Score:
        for bad, down in ((harmful, False), (deadly, True), (trio, True)):
            if names(parts) == bad:
                return result(30, down)
        return result()

    workers = Rules(judge)
    search, published, _ = play(workers)
    pairs = [parts for parts in workers.seen if len(parts) == 2]
    triples = [parts for parts in workers.seen if len(parts) == 3]
    assert len({frozenset(names(parts)) for parts in pairs}) == 15
    for parts in triples:
        assert not harmful <= names(parts) and not deadly <= names(parts)
    # Each of the two pairs is in four of the 20 triples, and one triple holds both.
    assert len({frozenset(names(parts)) for parts in triples}) == 20 - 4 - 4 + 1
    end = search.discovery
    assert end.tested == end.total == 6 + 15 + 13
    # Every published number is a number of finished tests.
    tested = [one.tested for one in published]
    assert tested == sorted(tested) and workers.closed
    # The total is told once it is certain, and then it stays.
    assert {one.total for one in published if one.tested <= 6 + 15} <= {None, 34}
    assert {one.total for one in published if one.tested > 6 + 15} == {34}


def test_a_smaller_group_comes_before_a_worse_one(few) -> None:
    pair, trio = {"capacity auth", "latency auth"}, {"traffic users", "latency orders"}

    def judge(parts: Parts) -> Score:
        if names(parts) == pair:
            return result(60, down=True)
        return result(99, down=True) if len(parts) == 3 and trio <= names(parts) else result()

    search, *_ = play(Rules(judge))
    found = search.discovery.result
    assert {f"{fault.kind} {fault.target}" for fault in found.faults} == pair
    assert found.others == 4


@pytest.mark.parametrize("good", range(10))
def test_whichever_of_many_hits_passes_is_found(few, good) -> None:
    """All ten triples with the rush of customers are hits, and only one of them passes."""

    class OnePasses(Rules):
        def answer(self, work: str, *args: object) -> object:
            if work == "long_run" and len(args[1]) == 3:
                return result(90, down=names(args[1]) == passes)
            return super().answer(work, *args)

    def judge(parts: Parts) -> Score:
        rush = len(parts) == 3 and "traffic users" in names(parts)
        return result(90, down=True) if rush else result()

    others = ("latency orders", "latency redis", "latency auth", "capacity orders", "capacity auth")
    passes = {"traffic users", *list(combinations(others, 2))[good]}
    search, *_ = play(OnePasses(judge))
    end = search.discovery
    assert end.status == "found" and end.result.others == 9
    assert {f"{fault.kind} {fault.target}" for fault in end.result.faults} == passes


def test_a_pair_that_is_nearly_enough_rules_a_triple_out(few) -> None:
    trio, close = {"traffic users", "capacity orders", "capacity auth"}, {"capacity auth"}

    def judge(parts: Parts) -> Score:
        if names(parts) == trio:
            return result(90, down=True)
        stronger = parts[0].magnitude > discover.LADDER[parts[0].kind][0]
        return result(5 if stronger and close < names(parts) else 0)

    search, *_ = play(Rules(judge))
    end = search.discovery
    assert end.status == "none" and "1 new one kept the shop down, but none passed" in end.text


def test_it_says_when_not_every_hit_could_be_checked(few, monkeypatch) -> None:
    monkeypatch.setattr(discover, "CHECK_S", -1)

    class NonePasses(Rules):
        def answer(self, work: str, *args: object) -> object:
            return result() if work == "long_run" else super().answer(work, *args)

    search, *_ = play(NonePasses(lambda p: result(90, True) if len(p) == 3 else result()))
    end = search.discovery
    assert (end.status, end.result) == ("none", None)
    assert end.text == (
        "Tested 41 combinations. 20 new ones kept the shop down, but there was only time to check "
        "1 of them, and none passed."
    )


def test_it_says_how_many_problems_were_left_out(few) -> None:
    class Strict(Rules):
        def answer(self, work: str, *args: object) -> object:
            answer = super().answer(work, *args)
            return None if work == "small_strength" and answer.target == "auth" else answer

    workers = Strict(lambda parts: result())
    search, *_ = play(workers)
    end = search.discovery
    assert (end.problems, end.left_out, end.total) == (6, 2, 6 + 6 + 4)
    assert not any(part.target == "auth" for parts in workers.seen for part in parts)
    assert end.status == "none" and end.text.endswith("None of them kept the shop down.")


def test_the_storm_is_noted_and_never_the_result(monkeypatch) -> None:
    storm = {(fault.kind, fault.target) for fault in discover.storm_faults()}
    kinds = ("traffic", "latency", "packet_loss")
    monkeypatch.setattr(discover, "LADDER", {kind: discover.LADDER[kind] for kind in kinds})
    targets = {"traffic": ["users"], "latency": ["redis"], "packet_loss": ["payments"]}
    monkeypatch.setattr(discover.catalog, "targets", lambda kind, config: targets[kind])
    search, *_ = play(Rules(lambda parts: result(90, True) if len(parts) == 3 else result()))
    end = search.discovery
    assert len(storm) == 3 and end.status == "none" and end.also_known and end.result is None
    assert "Only the known retry storm kept the shop down." in end.text


def test_the_result_is_what_stays_down_with_weaker_problems_too(few) -> None:
    strong = {"capacity auth", "capacity orders", "latency redis"}
    weak = {"capacity auth", "capacity orders", "traffic users"}

    def judge(parts: Parts) -> Score:
        weaker = parts[0].magnitude not in discover.LADDER[parts[0].kind]
        if names(parts) == strong:
            return result(90, down=True)
        return result(95, down=True) if names(parts) == weak and not weaker else result()

    search, _, events = play(Rules(judge))
    end = search.discovery
    assert end.status == "found" and end.text == discover.FOUND
    assert {f"{fault.kind} {fault.target}" for fault in end.result.faults} == strong
    assert end.result.still_down_at == 0.8 and end.result.others == 1
    assert end.result.checked == "not_covered" and not end.result.ran
    assert events == ["Looking for a hidden weakness on copies of the shop.", discover.FOUND]


def test_nothing_found_says_what_still_hurt(few) -> None:
    slow = {"latency orders", "latency redis"}
    search, *_ = play(Rules(lambda parts: result(42 if names(parts) == slow else 0)))
    assert search.discovery.status == "none"
    assert search.discovery.text == (
        "Tested 37 combinations. None of them kept the shop down. 1 still hurt customers for a "
        "while. In the worst one, 42% of orders failed."
    )


def test_a_hit_that_fails_a_check_is_not_shown_as_a_result(few) -> None:
    trio = {"traffic users", "capacity orders", "capacity auth"}

    class Doubtful(Rules):
        def answer(self, work: str, *args: object) -> object:
            return result() if work == "long_run" else super().answer(work, *args)

    search, *_ = play(Doubtful(lambda p: result(90, True) if names(p) == trio else result()))
    end = search.discovery
    assert (end.status, end.result) == ("none", None)
    assert end.text.endswith("1 new one kept the shop down, but none passed every check.")


def test_when_time_runs_out_it_says_how_far_it_got(few, monkeypatch) -> None:
    monkeypatch.setattr(discover, "SEARCH_S", -1)
    workers = Rules(lambda parts: result())
    search, *_ = play(workers)
    assert search.discovery.tested == workers.finished == 6
    assert search.discovery.text == (
        "Time ran out after 6 of 41 combinations. None of them kept the shop down so far."
    )


def test_an_error_ends_the_search_and_nothing_else(few, caplog) -> None:
    def broken(parts: Parts) -> Score:
        raise RuntimeError("boom")

    workers = Rules(broken)
    search, _, events = play(workers)
    assert search.discovery.status == "failed" and events[-1] == discover.FAILED
    assert "boom" in caplog.text and "boom" not in search.discovery.model_dump_json()
    assert workers.closed


def test_a_late_result_changes_nothing_after_a_stop_or_a_new_start(few) -> None:
    async def scenario() -> None:
        made: list[Rules] = []

        def make() -> Rules:
            made.append(Rules(lambda parts: result(), held=True))
            return made[-1]

        search = Search(lambda kind, text: None, lambda: None, make)
        search.start(shop_config())
        await asyncio.sleep(0.01)
        first = search.discovery
        search.start(shop_config())  # no second search
        await asyncio.sleep(0.01)
        assert search.discovery is first and len(made) == 1
        assert 0 < len(made[0].waiting) <= 2 * Rules.size

        search.stop()
        stopped = search.discovery
        assert (stopped.status, stopped.text) == ("stopped", discover.STOPPED)
        made[0].release()
        await asyncio.sleep(0.02)
        assert search.discovery is stopped and made[0].closed

        search.start(shop_config())
        assert search.discovery.id == 2 and search.discovery.status == "searching"
        await asyncio.sleep(0.01)
        search.clear()
        made[1].release()
        await asyncio.sleep(0.02)
        assert search.discovery is None and made[1].closed

    asyncio.run(scenario())


# ---------- The real processes ----------


async def gone(seconds: float) -> bool:
    end = time.monotonic() + seconds
    while active_children() and time.monotonic() < end:
        await asyncio.sleep(0.01)
    return not active_children()


def test_stopping_ends_the_workers_in_the_middle_of_a_test() -> None:
    async def scenario() -> None:
        search = Search(lambda kind, text: None, lambda: None)
        search.start(shop_config())
        async with asyncio.timeout(30):
            while search.discovery.tested < 3:
                await asyncio.sleep(0.01)
        assert 0 < len(active_children()) <= 3
        search.stop()
        assert await gone(2)

    asyncio.run(scenario())


def test_starting_and_stopping_again_and_again_never_piles_up_workers() -> None:
    async def scenario() -> None:
        search = Search(lambda kind, text: None, lambda: None)
        most = 0
        for _ in range(15):
            search.start(shop_config())
            await asyncio.sleep(0.05)
            most = max(most, len(active_children()))
            search.stop()
        assert 0 < most <= discover.MAX_WORKERS
        search.start(shop_config())  # the last one still gets its turn
        async with asyncio.timeout(30):
            while search.discovery.tested == 0:
                await asyncio.sleep(0.01)
        search.stop()
        assert await gone(2)

    asyncio.run(scenario())


def test_a_worker_that_dies_ends_the_search_with_an_error() -> None:
    async def scenario() -> None:
        search = Search(lambda kind, text: None, lambda: None)
        search.start(shop_config())
        async with asyncio.timeout(30):
            while search.discovery.tested < 3:
                await asyncio.sleep(0.01)
        os.kill(active_children()[0].pid, signal.SIGKILL)
        await finish(search)
        assert search.discovery.status == "failed"
        assert await gone(2)

    asyncio.run(scenario())


ORPHANS = """
import time
from multiprocessing import active_children
from blackbox.discover import Workers
if __name__ == "__main__":
    workers = Workers()
    for _ in range(3):
        workers.submit(time.sleep, 60)
    workers.submit(int).cancel()
    time.sleep(1.5)
    print(*[child.pid for child in active_children()], flush=True)
    time.sleep(60)
"""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_killed_server_leaves_no_workers(tmp_path) -> None:
    script = tmp_path / "server.py"
    script.write_text(ORPHANS)
    with subprocess.Popen([sys.executable, script], stdout=subprocess.PIPE, text=True) as server:
        pids = [int(pid) for pid in server.stdout.readline().split()]
        assert pids and all(map(alive, pids))
        server.kill()
    end = time.monotonic() + 3
    while any(map(alive, pids)) and time.monotonic() < end:
        time.sleep(0.02)
    assert not any(map(alive, pids))


def test_from_the_search_to_the_cause_and_the_fix(monkeypatch) -> None:
    """Everything is real except the length of the list and the AI, which is off."""
    kinds = ("traffic", "latency", "packet_loss")
    monkeypatch.setattr(discover, "LADDER", {kind: discover.LADDER[kind] for kind in kinds})
    lossy = ["payments", "postgres"]
    targets = {"traffic": ["users"], "latency": ["orders", "redis"], "packet_loss": lossy}
    with monkeypatch.context() as patched:
        patched.setattr(discover.catalog, "targets", lambda kind, config: targets[kind])

        async def search(shop: Runtime) -> None:
            shop.discover("start")
            async with asyncio.timeout(60):
                while shop.state.discovery.status in ("searching", "checking"):
                    await asyncio.sleep(0.02)

        async def find() -> list[FaultRequest]:
            shop = Runtime()
            shop.advance(5)
            await search(shop)
            found = shop.state.discovery
            assert found.status == "found" and found.also_known
            assert found.result.checked == "confirmed"
            weak = [Part(f.kind, f.target, f.magnitude) for f in found.result.faults]
            assert weak == [SLOW_CACHE, LOST_DATABASE]
            shop.stop()
            return found.result.faults

        async def look_again(changes: list) -> str:
            shop = Runtime()
            shop._shop.apply(changes)
            shop.advance(5)
            await search(shop)
            shop.stop()
            return shop.state.discovery.text

        faults = asyncio.run(find())

        async def investigate() -> list:
            shop = Runtime(detective=Detective(None))
            patched.undo()  # the shop checks the targets itself
            shop.advance(5)
            shop.break_shop(faults)
            async with asyncio.timeout(60):
                while shop.state.case is None or shop.state.case.status == "investigating":
                    shop.advance(0.5)
                    await asyncio.sleep(0.01)
            case = shop.state.case
            named = {(h.kind, h.target) for h in case.hypotheses if h.id in case.triggers}
            # Only Orders calls the database, so calls lost there are measured on this way.
            assert named == {("slow_component", "redis"), ("lost_calls", "orders->postgres")}
            offer = case.proposal
            shop.approve(offer.id, offer.run_id, offer.revision)
            for _ in range(200):
                shop.advance(0.5)
                await asyncio.sleep(0)
            assert shop.state.case.status == "recovered"
            shop.stop()
            return offer.changes

        changes = asyncio.run(investigate())
        patched.setattr(discover, "LADDER", {kind: discover.LADDER[kind] for kind in kinds})
        patched.setattr(discover.catalog, "targets", lambda kind, config: targets[kind])
        assert "None of them kept the shop down." in asyncio.run(look_again(changes))
