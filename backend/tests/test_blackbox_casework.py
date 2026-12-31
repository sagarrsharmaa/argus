"""From the incident to the recovery: who may start, approve and stop what, and what goes wrong."""

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import replace

import pytest
from blackbox_stubs import USELESS, Stub, make_case
from fastapi.testclient import TestClient

from blackbox import api, catalog
from blackbox.case import Case
from blackbox.casework import (
    BROKEN_AGAIN,
    FIX_CHANGED,
    MAX_RENEWALS,
    NO_TEST_NEEDED,
    Casework,
    Detective,
    NoIncident,
    ProposalError,
)
from blackbox.live import LiveShop, storm_faults
from blackbox.runtime import Runtime
from blackbox.schemas import FaultRequest, State
from blackbox.settings import Settings


async def until(shop: Runtime, true: Callable[[State], bool]) -> State:
    """Waits for the background, while the simulated clock stands still."""
    async with asyncio.timeout(20):
        while not true(shop.state):
            await asyncio.sleep(0.005)
    return shop.state


def status(name: str) -> Callable[[State], bool]:
    return lambda state: state.case is not None and state.case.status == name


def down(stub: Stub, seconds: float = 80) -> Runtime:
    shop = Runtime(boot="test", detective=stub.detective)
    shop.advance(5)
    shop.break_shop()
    shop.advance(seconds)
    return shop


async def offered(stub: Stub, seconds: float = 80) -> Runtime:
    shop = down(stub, seconds)
    await until(shop, status("awaiting_approval"))
    return shop


def ids(shop: Runtime) -> tuple[str, str, int]:
    proposal = shop.state.case.proposal
    return proposal.id, proposal.run_id, proposal.revision


def queue_at(shop: Runtime, name: str) -> int:
    return {s.name: s.queue for s in shop._shop.config.services}[name]


def refused(call: Callable, *args: object) -> str:
    with pytest.raises(ProposalError) as error:
        call(*args)
    assert "Nothing was changed" in str(error.value)
    return error.value.code


# ---------- Starting ----------


def test_it_starts_by_itself_once_when_the_inputs_are_normal_again() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = down(stub, 20)
        assert shop.state.case is None  # the faults still go on
        shop.advance(50)
        case = shop.state.case
        assert case.status == "investigating" and case.steps == []
        await until(shop, status("awaiting_approval"))
        shop.advance(30)
        await asyncio.sleep(0.02)
        assert len(stub.telemetry) == 1 and stub.retests == 0
        assert shop.state.case.proposal.status == "pending"

    asyncio.run(scenario())


def test_asking_works_early_and_repeating_it_has_no_effect() -> None:
    async def scenario() -> None:
        stub = Stub()
        stub.gate = asyncio.Event()
        shop = Runtime(detective=stub.detective)
        shop.advance(5)
        with pytest.raises(NoIncident):
            shop.investigate()
        shop.break_shop()
        with pytest.raises(NoIncident):
            shop.investigate()  # nobody suffers yet
        shop.advance(20)
        first = shop.investigate().case
        assert first.status == "investigating"
        assert shop.investigate().case is first
        await until(shop, lambda state: len(state.case.steps) == 1)
        stub.gate.set()
        await until(shop, status("awaiting_approval"))
        assert shop.investigate().case is shop.state.case
        assert len(stub.telemetry) == 1

    asyncio.run(scenario())


LOOK = "If the shop is still in trouble then, I look for the cause."


def waits(shop: Runtime) -> list[str]:
    return [event.text for event in shop.state.events if event.kind == "wait"]


@pytest.mark.parametrize(
    ("speed", "duration_s", "expected"),
    [
        (4, 60, "The problems end in about 10 seconds. " + LOOK),
        (4, 101, None),  # 81 seconds in the shop are more than 20 real ones
        (2, 60, "The problems end in about 20 seconds. " + LOOK),
        (1, 60, None),
        (4, 24, "The problems end in a moment. " + LOOK),
    ],
)
def test_problems_that_end_soon_are_waited_for(speed, duration_s, expected) -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = Runtime(speed, detective=stub.detective)
        shop.advance(5)
        short, *others = storm_faults()
        shop.break_shop([f.model_copy(update={"duration_s": duration_s}) for f in (short, *others)])
        shop.advance(20)
        state = shop.investigate(may_wait=True)
        if expected is None:
            assert state.case.status == "investigating" and waits(shop) == []
            return
        assert state.case is None and shop.investigate(may_wait=True).case is None
        assert waits(shop) == [expected]  # once
        shop.advance(80)
        await until(shop, status("awaiting_approval"))
        shop.advance(20)
        assert len(stub.telemetry) == 1 and stub.retests == 0  # begun once, and never again

    asyncio.run(scenario())


def test_one_long_problem_is_enough_not_to_wait() -> None:
    async def scenario() -> None:
        shop = Runtime(detective=Stub().detective)
        shop.advance(5)
        long, *others = storm_faults()
        shop.break_shop([long.model_copy(update={"duration_s": 300}), *others])
        shop.advance(20)
        assert shop.investigate(may_wait=True).case.status == "investigating"

    asyncio.run(scenario())


def test_what_was_promised_begins_also_if_the_incident_would_not_start_it() -> None:
    async def scenario() -> None:
        stub = Stub(change=USELESS)
        shop = await offered(stub)
        shop.approve(*ids(shop))
        shop.advance(5)
        shop.break_shop()  # during the check, in the same incident
        shop.advance(10)
        assert shop.investigate(may_wait=True).case.status == "not_recovered"
        assert len(waits(shop)) == 1
        shop.advance(45)
        assert len(stub.telemetry) == 1
        shop.advance(20)
        assert shop.state.case.status == "investigating"
        await until(shop, status("awaiting_approval"))
        assert len(stub.telemetry) == 2

    asyncio.run(scenario())


def no_test_needed(shop: Runtime) -> int:
    return [event.text for event in shop.state.events].count(NO_TEST_NEEDED)


def test_a_shop_that_recovers_when_the_problems_end_needs_no_test_and_that_is_told_once() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = Runtime(detective=stub.detective)
        shop.advance(5)
        shop.break_shop([FaultRequest(kind="crash", target="gateway", magnitude=1, duration_s=40)])
        shop.advance(10)
        assert shop.investigate(may_wait=True).case is None
        shop.advance(30)
        assert no_test_needed(shop) == 0
        shop.advance(100)
        assert no_test_needed(shop) == 1 and len(waits(shop)) == 1
        assert shop.state.case is None and stub.telemetry == []

    asyncio.run(scenario())


def crash(duration_s: float) -> list[FaultRequest]:
    """The shop recovers when it ends."""
    return [FaultRequest(kind="crash", target="gateway", magnitude=1, duration_s=duration_s)]


@pytest.mark.parametrize(
    ("decision", "told"),
    [
        ("decline", "Customers are served again without a change. The case is closed."),
        ("approve", "It recovered late, "),
    ],
)
def test_a_recovery_that_the_case_reports_is_not_told_twice(decision, told) -> None:
    async def scenario() -> None:
        shop = Runtime(detective=Stub(change=USELESS).detective)
        shop.advance(5)
        shop.break_shop(crash(160))
        shop.advance(20)
        shop.investigate()
        await until(shop, status("awaiting_approval"))
        getattr(shop, decision)(*ids(shop))
        shop.advance(70)
        assert shop.state.case.status == {"decline": "awaiting_approval"}.get(
            decision, "not_recovered"
        )
        shop.investigate(may_wait=True)
        assert len(waits(shop)) == 1
        shop.advance(100)
        assert shop.state.served_normally and no_test_needed(shop) == 0
        assert sum(event.text.startswith(told) for event in shop.state.events) == 1

        # The case has nothing to say about a later incident, so the promise needs its answer.
        shop.break_shop(crash(40))
        shop.advance(10)
        shop.investigate(may_wait=True)
        shop.advance(80)
        assert no_test_needed(shop) == 1 and len(waits(shop)) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("gap_s", [0, 1, 3, 5, 6, 7])
def test_a_second_break_during_the_wait_moves_it_to_the_new_end(gap_s) -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = Runtime(detective=stub.detective)
        shop.advance(5)
        shop.break_shop()
        shop.advance(10)
        shop.investigate(may_wait=True)
        shop.advance(50)
        while shop.state.active_faults:
            shop.advance(0.5)
        shop.advance(gap_s)
        shop.break_shop()
        shop.advance(60)
        assert stub.telemetry == [] and shop.state.case is None
        shop.advance(10)
        await until(shop, status("awaiting_approval"))
        for _ in range(20):
            shop.advance(1)
            await asyncio.sleep(0)
        assert not shop.state.active_faults
        assert len(stub.telemetry) == 1 and stub.retests == 0 and no_test_needed(shop) == 0

    asyncio.run(scenario())


def test_while_a_test_is_promised_no_other_starts_by_itself() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = Runtime(detective=stub.detective)
        shop.advance(5)
        # Longer than the time after which an incident starts a test by itself.
        shop.break_shop(
            [FaultRequest(kind="traffic", target="users", magnitude=2.5, duration_s=78)]
        )
        shop.advance(8)
        shop.investigate(may_wait=True)
        shop.advance(68)
        assert shop.state.active_faults and shop.state.case is None and stub.telemetry == []
        for _ in range(40):
            shop.advance(1)
            await asyncio.sleep(0)
        assert len(stub.telemetry) == 1 and stub.retests == no_test_needed(shop) == 0

    asyncio.run(scenario())


def test_the_api_waits_with_a_normal_state_and_an_event() -> None:
    shop = Runtime(detective=Stub().detective)
    settings = Settings(blackbox_provider="offline")
    app = api.create_app(settings, shop)
    client = TestClient(
        app, base_url="http://127.0.0.1:8000", headers={"Origin": "http://127.0.0.1:8000"}
    )
    shop.advance(5)
    shop.break_shop()
    shop.advance(20)
    reply = client.post("/api/investigate", json={})
    assert reply.status_code == 200 and reply.json()["case"] is None
    assert reply.json()["events"][-1]["kind"] == "wait"


def test_a_reset_stops_the_work_and_drops_a_late_result() -> None:
    async def scenario() -> None:
        stub = Stub()
        stub.gate = asyncio.Event()
        shop = down(stub)
        await until(shop, lambda state: len(state.case.steps) == 1)
        old = shop._casework
        shop.control("reset")
        stub.gate.set()
        await asyncio.sleep(0.05)
        shop.advance(10)
        assert shop.state.case is None and old._task is None
        assert "case" not in {event.kind for event in shop.state.events}

    asyncio.run(scenario())


def test_a_reset_drops_a_retest_that_is_still_in_its_thread() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        shop.break_shop([FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)])
        shop.advance(5)
        assert shop.state.case.proposal.status == "stale"
        shop.control("reset")
        await asyncio.sleep(0.1)
        assert shop.state.case is None

    asyncio.run(scenario())


def test_an_error_ends_the_case_and_not_the_shop() -> None:
    async def scenario() -> None:
        stub = Stub()
        stub.error = True
        shop = down(stub)
        await until(shop, status("failed"))
        assert "secret" not in shop.state.model_dump_json()
        before = shop.state.t_s
        assert shop.advance(20).t_s == before + 20 and shop.state.running
        await asyncio.sleep(0.02)
        assert len(stub.telemetry) == 1  # it does not try again and again by itself
        stub.error = False
        shop.investigate()
        await until(shop, status("awaiting_approval"))
        assert shop.state.case.id == "I-2"

    asyncio.run(scenario())


def test_an_error_while_reviewing_does_not_stop_the_shop(monkeypatch) -> None:
    async def scenario() -> None:
        shop = await offered(Stub())

        def boom(*_: object) -> bool:
            raise RuntimeError("boom")

        monkeypatch.setattr("blackbox.casework.is_stale", boom)
        assert shop.advance(1).case.status == "failed"
        assert shop.state.case.proposal.status == "stale"
        assert shop.advance(5).running

    asyncio.run(scenario())


def test_a_shop_that_gets_well_by_itself_closes_the_case() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = Runtime(detective=stub.detective)
        shop.advance(5)
        shop.break_shop([FaultRequest(kind="crash", target="auth", magnitude=1, duration_s=12)])
        shop.advance(10)
        shop.investigate()
        await until(shop, status("awaiting_approval"))
        offer = ids(shop)
        for _ in range(60):
            shop.advance(1)
            await asyncio.sleep(0.005)
        assert shop.state.case.status == "closed"
        assert shop.state.case.proposal.status == "stale"
        assert refused(shop.approve, *offer) == "stale_proposal"
        with pytest.raises(NoIncident):
            shop.investigate()

    asyncio.run(scenario())


# ---------- Deciding ----------


def test_approving_twice_applies_once_and_recovery_is_measured() -> None:
    async def scenario() -> None:
        shop = await offered(Stub())
        offer = ids(shop)
        assert queue_at(shop, "orders") == 1000
        state = shop.approve(*offer)
        assert state.case.status == "watching" and state.case.proposal.status == "applied"
        assert queue_at(shop, "orders") == 100
        assert shop.approve(*offer).case is state.case
        shop.advance(10)
        assert shop.state.case.recovery.status == "watching"
        assert 0 < shop.state.case.recovery.healthy_for_s < 20
        shop.approve(*offer)
        state = shop.advance(20)
        assert len(shop.telemetry().changes) == 1
        recovery = state.case.recovery
        assert state.case.status == recovery.status == "recovered"
        assert recovery.predicted_s == 1.1 and 0 <= recovery.actual_s < 10
        assert state.users.failed_rps == 0
        assert [e.kind for e in state.events].count("fix") == 1
        assert refused(shop.decline, *offer) == "stale_proposal"

    asyncio.run(scenario())


def test_a_fix_that_does_not_help_is_called_that() -> None:
    async def scenario() -> None:
        shop = await offered(Stub(change=USELESS))
        first = ids(shop)
        shop.approve(*first)
        assert shop.advance(50).case.status == "watching"
        state = shop.advance(35)
        assert state.case.status == state.case.recovery.status == "not_recovered"
        assert state.case.recovery.actual_s is None
        assert state.case.recovery.text.startswith("It did not recover.")
        shop.investigate()  # and now it may be looked at again
        await until(shop, status("awaiting_approval"))
        assert ids(shop) != first
        shop.approve(*first)  # a late repeat of the first yes has no effect on the second offer
        assert shop.state.case.proposal.status == "pending"

    asyncio.run(scenario())


def test_only_the_exact_proposal_can_be_decided() -> None:
    async def scenario() -> None:
        shop = await offered(Stub())
        proposal_id, run_id, revision = ids(shop)
        for wrong in (
            ("P-99", run_id, revision),
            (proposal_id, "other-run", revision),
            (proposal_id, run_id, revision + 1),
        ):
            assert refused(shop.approve, *wrong) == "stale_proposal"
            assert refused(shop.decline, *wrong) == "stale_proposal"
        assert shop.state.case.proposal.status == "pending"
        assert queue_at(shop, "orders") == 1000

    asyncio.run(scenario())


def test_no_two_proposals_ever_have_the_same_id_and_revision() -> None:
    async def scenario() -> None:
        shop = await offered(Stub())
        seen = {ids(shop)}
        for _ in range(3):
            shop.decline(*ids(shop))
            shop.investigate()
            await until(shop, status("awaiting_approval"))
            seen.add(ids(shop))
        assert len(seen) == 4 and len({proposal_id for proposal_id, _, _ in seen}) == 4

    asyncio.run(scenario())


def test_a_declined_fix_stays_declined_until_somebody_asks_again() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        offer = ids(shop)
        shop.decline(*offer)
        assert shop.decline(*offer).case.proposal.status == "declined"
        assert refused(shop.approve, *offer) == "stale_proposal"
        shop.advance(400)
        await asyncio.sleep(0.02)
        assert shop.state.case.proposal.status == "declined" and stub.retests == 0
        assert shop.investigate().case.status == "investigating"
        await until(shop, status("awaiting_approval"))
        assert stub.retests == 1 and shop.state.case.proposal.status == "pending"

    asyncio.run(scenario())


def test_an_offer_runs_out_in_shop_time() -> None:
    async def scenario() -> None:
        shop = await offered(Stub())
        offer = ids(shop)
        shop.advance(301)
        assert shop.state.case.proposal.status == "expired"
        assert refused(shop.approve, *offer) == "proposal_expired"
        assert refused(shop.decline, *offer) == "proposal_expired"
        assert queue_at(shop, "orders") == 1000

    asyncio.run(scenario())


def test_an_offer_that_ran_out_is_tested_again_while_somebody_watches() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        shop.viewers = 1
        events = [event.text for event in shop.state.events]
        seen = {ids(shop)}
        for round_ in range(1, MAX_RENEWALS + 1):
            old = ids(shop)
            case = shop.advance(301).case
            assert (case.status, case.proposal.status) == ("awaiting_approval", "stale")
            assert refused(shop.approve, *old) == "stale_proposal"  # while it is being tested
            await until(shop, lambda state: state.case.proposal.status == "pending")
            assert refused(shop.approve, *old) == "stale_proposal"  # and after it
            assert refused(shop.approve, ids(shop)[0], *old[1:]) == "stale_proposal"
            assert stub.retests == round_ and len(stub.telemetry) == 1  # no new investigation
            seen.add(ids(shop))
        assert len(seen) == MAX_RENEWALS + 1
        assert [event.text for event in shop.state.events] == events  # quietly
        assert queue_at(shop, "orders") == 1000

        shop.advance(301)  # enough: from now on somebody has to ask
        assert shop.state.case.proposal.status == "expired" and stub.retests == MAX_RENEWALS
        assert refused(shop.approve, *ids(shop)) == "proposal_expired"
        assert shop.investigate().case.status == "investigating"
        await until(shop, status("awaiting_approval"))
        shop.advance(301)
        await until(shop, lambda state: state.case.proposal.status == "pending")
        shop.approve(*ids(shop))
        assert queue_at(shop, "orders") == 100

    asyncio.run(scenario())


def test_an_offer_that_ran_out_unseen_is_tested_again_when_somebody_comes() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        shop.advance(301)
        assert shop.state.case.proposal.status == "expired" and stub.retests == 0
        stream = api.sse(shop)
        await anext(stream)
        assert shop.viewers == 1
        shop.advance(1)
        await until(shop, lambda state: state.case.proposal.status == "pending")
        assert stub.retests == 1
        await stream.aclose()
        assert shop.viewers == 0
        shop.advance(301)
        assert shop.state.case.proposal.status == "expired" and stub.retests == 1

    asyncio.run(scenario())


def test_a_declined_fix_is_not_tested_again_because_somebody_watches() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        shop.viewers = 1
        shop.decline(*ids(shop))
        shop.advance(700)
        assert shop.state.case.proposal.status == "declined" and stub.retests == 0

    asyncio.run(scenario())


def test_a_quiet_test_that_finds_another_fix_or_fails_says_so() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        shop.viewers = 1
        first = shop.state.case.proposal
        stub.update = {"proposal": first.model_copy(update={"text": "Another fix"})}
        shop.advance(301)
        await until(shop, lambda state: state.case.proposal.text == "Another fix")
        assert shop.state.events[-1].text == FIX_CHANGED

        stub.retest_error = True
        shop._casework._mark("expired")
        shop.advance(1)
        await until(shop, status("failed"))
        shop.advance(301)
        assert shop.state.case.status == "failed" and stub.retests == 2

    asyncio.run(scenario())


def test_the_fix_gets_the_credit_only_if_the_recovery_was_measured_after_it() -> None:
    async def scenario() -> None:
        shop = await offered(Stub())
        shop.approve(*ids(shop))
        credit = "The fix worked. The shop is selling again."
        assert shop.state.headline != credit
        state = shop.advance(35)
        assert state.case.recovery.actual_s is not None
        assert (state.headline, state.served_normally) == (credit, True)
        shop.break_shop()
        assert shop.advance(5).headline.startswith("Something broke")
        state = shop.advance(90)  # the fix may have helped, but nobody has measured that
        assert state.served_normally and state.headline == "The shop is healthy again."

    asyncio.run(scenario())


@pytest.mark.parametrize(("ends_in_s", "credited"), [(0.5, False), (1.5, False), (30, True)])
def test_a_problem_that_ends_before_the_recovery_takes_the_credit(ends_in_s, credited) -> None:
    async def scenario() -> None:
        # A small problem goes on beside the storm until some time after the fix.
        shop = Runtime(boot="test", detective=Stub().detective)
        shop.advance(5)
        small = FaultRequest(kind="latency", target="auth", magnitude=1, duration_s=80 + ends_in_s)
        shop.break_shop([*storm_faults(), small])
        shop.advance(80)
        await until(shop, status("awaiting_approval"))
        assert len(shop.state.active_faults) == 1
        shop.approve(*ids(shop))
        state = shop.advance(40)
        assert state.case.status == "recovered" and state.active_faults == []
        assert state.case.recovery.actual_s < 2
        worked = "The fix worked. The shop is selling again."
        assert state.headline == (worked if credited else "The shop is healthy again.")

    asyncio.run(scenario())


class SecondOpinion:
    """The AI's part, held back until `gate` is set. `change` alters the case that it got."""

    def __init__(self, change: Callable[[Case], Case] = lambda case: case) -> None:
        self.change = change
        self.gate = asyncio.Event()
        self.calls = 0

    async def __call__(self, case, telemetry, get_lab, provider) -> Case:
        self.calls += 1
        await self.gate.wait()
        get_lab()
        new = self.change(case)
        return new.model_copy(update={"id": "I-9", "revision": 77, "strategy": "from the AI"})


def other_fix(case: Case) -> Case:
    new = {"id": "P-9", "revision": 77, "text": "Another fix", "changes": [USELESS]}
    return case.model_copy(update={"proposal": case.proposal.model_copy(update=new)})


async def with_second(second: SecondOpinion, stub: Stub | None = None) -> Runtime:
    shop = Runtime(
        boot="test", detective=replace((stub or Stub()).detective, second_opinion=second)
    )
    shop.advance(5)
    shop.break_shop()
    shop.advance(80)
    await until(shop, lambda state: second.calls == 1)
    return shop


def test_the_same_offer_after_the_second_opinion_keeps_its_id() -> None:
    async def scenario() -> None:
        def same(case: Case) -> Case:  # the AI's side does not know our ids
            proposal = case.proposal.model_copy(update={"id": "P-9", "revision": 77})
            return case.model_copy(update={"proposal": proposal})

        second = SecondOpinion(same)
        shop = await with_second(second)
        assert shop.state.case.status == "awaiting_approval"  # before the AI has answered
        offer, revision = ids(shop), shop.state.case.revision
        events = shop.state.events
        second.gate.set()
        case = (await until(shop, lambda state: state.case.strategy == "from the AI")).case
        assert (case.id, case.revision) == ("I-1", revision)
        assert ids(shop) == offer and shop.state.events == events
        shop.approve(*offer)  # read back before, approved after
        assert queue_at(shop, "orders") == 100

    asyncio.run(scenario())


def test_another_offer_after_the_second_opinion_replaces_the_first() -> None:
    async def scenario() -> None:
        second = SecondOpinion(other_fix)
        shop = await with_second(second)
        old = ids(shop)
        second.gate.set()
        await until(shop, lambda state: state.case.proposal.text == "Another fix")
        assert ids(shop)[0] not in (old[0], "P-9") and ids(shop)[2] > old[2]
        assert shop.state.events[-1].text == FIX_CHANGED
        assert refused(shop.approve, *old) == "stale_proposal"
        assert queue_at(shop, "orders") == 1000

    asyncio.run(scenario())


@pytest.mark.parametrize("meanwhile", ["approve", "decline", "break", "reset", "error"])
def test_a_second_opinion_that_comes_too_late_changes_nothing(meanwhile) -> None:
    async def scenario() -> None:
        def answer(case: Case) -> Case:
            if meanwhile == "error":
                raise RuntimeError("secret inside")
            return other_fix(case)

        second = SecondOpinion(answer)
        shop = await with_second(second)
        if meanwhile in ("approve", "decline"):
            getattr(shop, meanwhile)(*ids(shop))
        elif meanwhile == "break":
            shop.break_shop()  # nothing is measured yet
        elif meanwhile == "reset":
            shop.control("reset")
        before = shop.state.case
        second.gate.set()
        await asyncio.sleep(0.05)
        assert shop.state.case == before and shop._casework.case == before
        assert "secret inside" not in shop.state.model_dump_json()

    asyncio.run(scenario())


def test_a_quiet_test_does_not_ask_the_ai() -> None:
    async def scenario() -> None:
        second = SecondOpinion()
        second.gate.set()
        shop = await with_second(second)
        await until(shop, lambda state: state.case.strategy == "from the AI")
        shop.viewers = 1
        shop.advance(301)
        await until(shop, lambda state: state.case.proposal.status == "pending")
        await asyncio.sleep(0.02)
        assert second.calls == 1

    asyncio.run(scenario())


def test_a_change_of_conditions_makes_an_offer_stale_and_tests_again() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        offer = ids(shop)
        shop.break_shop([FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)])
        shop.advance(5)
        assert shop.state.case.proposal.status == "stale"
        assert refused(shop.approve, *offer) == "stale_proposal"
        await until(shop, lambda state: state.case.proposal.status == "pending")
        assert ids(shop) != offer and stub.retests == 1
        assert refused(shop.approve, *offer) == "stale_proposal"
        assert queue_at(shop, "orders") == 1000

    asyncio.run(scenario())


def test_conditions_are_checked_again_at_the_very_moment_of_the_approval(monkeypatch) -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        offer = ids(shop)
        monkeypatch.setattr(Casework, "review", lambda self: None)
        shop.break_shop([FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)])
        shop.advance(5)
        assert shop.state.case.proposal.status == "pending"  # nobody noticed yet
        assert refused(shop.approve, *offer) == "stale_proposal"
        assert queue_at(shop, "orders") == 1000
        await until(shop, lambda state: state.case.proposal.status == "pending")
        assert stub.retests == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("seconds", [0, 0.5, 1, 2, 3])
def test_a_break_after_the_test_stops_an_approval_before_it_can_be_measured(seconds) -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        offer = ids(shop)
        shop.break_shop()
        shop.advance(seconds)
        assert refused(shop.approve, *offer) == "stale_proposal"
        assert queue_at(shop, "orders") == 1000 and stub.retests == 0
        shop.investigate()  # the new test is on its way anyway
        assert stub.retests == 0
        shop.advance(5)
        await until(shop, lambda state: state.case.proposal.status == "pending")
        assert stub.retests == 1 and ids(shop) != offer
        shop.approve(*ids(shop))
        assert queue_at(shop, "orders") == 100

    asyncio.run(scenario())


def test_the_investigator_is_not_told_that_somebody_broke_it_again() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        seen = []

        def retest(case, telemetry, lab):
            seen.append(case.model_dump_json() + repr(telemetry))
            return Stub.retest(stub, case, telemetry, lab)

        shop._casework._detective = replace(shop._detective, retest=retest)
        shop.break_shop()
        shop.advance(5)
        await until(shop, lambda state: state.case.proposal.status == "pending")
        assert len(seen) == 1
        for hidden in ("roken again", "rush", "inject", "storm"):
            assert hidden not in seen[0]

    asyncio.run(scenario())


# ---------- After the change ----------


def test_a_break_during_the_check_ends_it_without_blaming_the_fix() -> None:
    async def scenario() -> None:
        shop = await offered(Stub())
        shop.approve(*ids(shop))
        shop.advance(5)
        case = shop.break_shop().case
        assert case.status == case.recovery.status == "not_recovered"
        assert case.recovery.text == BROKEN_AGAIN and case.recovery.actual_s is None
        assert shop.advance(80).users.failed_rps == 0
        case = shop.advance(20).case
        assert case.recovery.text == f"{BROKEN_AGAIN} Customers are served again by now."
        texts = [event.text for event in shop.state.events if event.kind == "case"]
        assert not any("did not recover" in text for text in texts)

        shop.break_shop()  # a later storm does not change the old verdict
        assert shop.advance(100).case.recovery == case.recovery

    asyncio.run(scenario())


@pytest.mark.parametrize("later", [0, 100])
def test_asking_why_again_works_whenever_customers_suffer_after_a_failed_check(later) -> None:
    async def scenario() -> None:
        shop = await offered(Stub(change=USELESS))
        shop.approve(*ids(shop))
        shop.advance(5)
        if later:
            shop.advance(80)
        else:
            shop.break_shop()
        shop.advance(10)
        state = shop.state
        assert state.case.status == "not_recovered" and state.users.failed_rate > 0.5
        assert shop.investigate().case.status == "investigating"

    asyncio.run(scenario())


def test_a_shop_that_recovers_after_the_deadline_is_called_late() -> None:
    async def scenario() -> None:
        shop = Runtime(detective=Stub(change=USELESS).detective)
        shop.advance(5)
        # It is down for longer than the check lasts, and well as soon as that ends.
        shop.break_shop([FaultRequest(kind="crash", target="auth", magnitude=1, duration_s=100)])
        shop.advance(10)
        shop.investigate()
        await until(shop, status("awaiting_approval"))
        shop.approve(*ids(shop))
        assert shop.advance(70).case.status == "not_recovered"
        recovery = shop.advance(60).case.recovery
        assert recovery.status == "not_recovered" and 60 < recovery.actual_s < 110
        assert recovery.text.startswith("It recovered late, ")
        assert "The limit was 60 seconds." in recovery.text

    asyncio.run(scenario())


def test_a_retest_that_fails_leaves_no_offer() -> None:
    async def scenario() -> None:
        stub = Stub()
        shop = await offered(stub)
        stub.retest_error = True
        shop.break_shop([FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)])
        shop.advance(5)
        await until(shop, status("failed"))
        assert shop.state.case.proposal.status == "stale"
        assert shop.advance(5).running

    asyncio.run(scenario())


def test_a_late_explanation_changes_only_the_words() -> None:
    async def scenario() -> None:
        stub, gate = Stub(), asyncio.Event()

        async def explain(case, provider):
            await gate.wait()
            words = {"explanation": "Better words.", "explanation_by": "ai"}
            return case.model_copy(update=words | {"status": "no_fix"})

        shop = Runtime(detective=Detective(None, stub.investigate, stub.retest, explain))
        shop.advance(5)
        shop.break_shop()
        shop.advance(80)
        await until(shop, status("awaiting_approval"))
        shop.approve(*ids(shop))
        gate.set()
        await until(shop, lambda state: state.case.explanation_by == "ai")
        assert shop.state.case.explanation == "Better words."
        assert shop.state.case.status == "watching" and shop.state.case.recovery is not None

    asyncio.run(scenario())


def test_the_stub_case_is_a_valid_case() -> None:
    shop = LiveShop()
    work = Casework(shop, "x", None, lambda *_: None, lambda: None)
    work.record(shop.advance(10))
    case = make_case(replace(work.recorder.telemetry(), onset_s=1.0))
    assert type(case).model_validate(case.model_dump()) == case


# ---------- With the real investigator, without AI ----------


def test_the_whole_loop_with_the_real_investigator() -> None:
    async def scenario() -> None:
        shop = Runtime(boot="test", detective=Detective(None))
        shop.advance(5)
        shop.break_shop()
        shop.advance(70)
        case = (await until(shop, status("awaiting_approval"))).case
        assert case.ai.ai is False and case.sustaining and case.steps
        texts = case.model_dump_json().lower()
        for hidden in ("storm", "inject", "planted", "scenario", "phase"):
            assert hidden not in texts, hidden
        for event in shop.state.events:
            if event.kind in ("fault", "fault_end", "planted"):
                assert event.text.lower() not in texts
        claims = [e for e in case.evidence if catalog.PLANTED_LOG in e.text]
        assert claims and not any(e.trusted for e in claims)
        proven = {*case.triggers, *case.sustaining}
        assert not any(h.target == "postgres" for h in case.hypotheses if h.id in proven)

        shop.approve(*ids(shop))
        case = shop.advance(40).case
        assert case.status == "recovered"
        assert case.recovery.actual_s == pytest.approx(case.recovery.predicted_s, abs=3)

        shop.break_shop()
        failed = []
        for _ in range(100):
            failed.append(shop.advance(1).users.failed_rate)
            await asyncio.sleep(0)
        assert sum(failed) / len(failed) < 0.15 and failed[-1] == 0
        # Customers were served again when it was time to look, so the proof stays on the screen.
        assert (shop.state.case.id, shop.state.case.status) == ("I-1", "recovered")
        shop.stop()

    asyncio.run(scenario())


def test_the_same_symptoms_give_the_same_case_whatever_is_still_hidden() -> None:
    """Two shops that measured the same, but whose faults end at different times."""

    async def play(longer_s: float) -> dict:
        shop = Runtime(boot="same", detective=Detective(None))
        shop.advance(5)
        shop.break_shop(
            [f.model_copy(update={"duration_s": f.duration_s + longer_s}) for f in storm_faults()]
        )
        shop.advance(30)
        shop.investigate()
        case = (await until(shop, lambda state: state.case.status != "investigating")).case
        found = case.model_dump()
        for step in found["steps"]:  # how long this computer took is no finding
            step["text"] = re.sub(r"(Found by tests in) [\d.]+ seconds", r"\1", step["text"])
        return found

    assert asyncio.run(play(0)) == asyncio.run(play(90))


# ---------- Over HTTP ----------


def test_the_api_for_investigating_and_deciding(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(api, "DIST_DIR", tmp_path / "dist")
    monkeypatch.setattr("blackbox.runtime.STEP_S", 0.01)
    settings = Settings(blackbox_provider="offline", blackbox_port=8123)
    stub = Stub()
    shop = Runtime(speed=40, detective=stub.detective)
    app = api.create_app(settings, shop)
    headers = {"Origin": "http://127.0.0.1:8123"}

    def error(reply) -> tuple[int, str]:
        assert set(reply.json()) == {"error"}
        return reply.status_code, reply.json()["error"]["code"]

    with TestClient(app, base_url="http://127.0.0.1:8123", headers=headers) as client:

        def wait(name: str) -> dict:
            end, case = time.monotonic() + 30, None
            while time.monotonic() < end:
                case = client.get("/api/state").json()["case"]
                if case and case["status"] == name:
                    return case
                time.sleep(0.02)
            raise AssertionError(f"never {name}: {case and case['status']}")

        assert client.get("/api/state").json()["case"] is None
        assert error(client.post("/api/investigate", json={})) == (409, "no_incident")
        assert error(client.post("/api/investigate", json={"x": 1})) == (422, "invalid_request")
        client.post("/api/break", json={"scenario": "retry_storm"})
        proposal = wait("awaiting_approval")["proposal"]
        same = client.post("/api/investigate", json={})
        assert same.json()["case"]["proposal"]["id"] == proposal["id"]

        url = f"/api/proposals/{proposal['id']}/approve"
        body = {"run_id": proposal["run_id"], "revision": proposal["revision"]}
        foreign = client.post(url, json=body, headers={"Origin": "http://evil.test"})
        assert error(foreign) == (403, "forbidden_origin")
        assert error(client.post(url, json={})) == (422, "invalid_request")
        wrong = client.post(url, json=body | {"revision": 999})
        assert error(wrong) == (409, "stale_proposal")
        other = client.post("/api/proposals/P-77/decline", json=body)
        assert error(other) == (409, "stale_proposal")
        assert client.post(url, json=body).json()["case"]["status"] == "watching"
        assert client.post(url, json=body).status_code == 200
        assert wait("recovered")["recovery"]["status"] == "recovered"


def test_open_streams_end_when_the_server_stops() -> None:
    async def scenario() -> None:
        shop = Runtime()
        messages = api.sse(shop)
        await anext(messages)
        waiting = asyncio.create_task(anext(messages))
        await asyncio.sleep(0.01)
        shop.stop()
        async with asyncio.timeout(1):
            with pytest.raises(StopAsyncIteration):
                await waiting

    asyncio.run(scenario())
