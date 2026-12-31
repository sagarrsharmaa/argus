"""Voice and the investigation. Above all: only a clear yes, at the right time, applies a fix.

Everything is text, through the real API in this process. No spoken call.
"""

import asyncio
import json
import re
import threading
import time
import uuid
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from blackbox_stubs import FIX_TEXT, USELESS, Stub
from voqalize.conformance import DirectConnection, VoqalizeDriver, brain_server
from voqalize.sdk import SpeechChunk, SpeechStart

from blackbox import api, case_words, casework, voice
from blackbox.casework import BROKEN_AGAIN
from blackbox.commands import approval
from blackbox.fixes import RISKS
from blackbox.live import storm_faults
from blackbox.runtime import Runtime
from blackbox.schemas import FaultRequest
from blackbox.settings import Settings
from blackbox.speech import for_ear, trusted
from blackbox.voice import BlackboxBrain, ShopApi

PORT = 8125
SPOKEN_FIX = for_ear(FIX_TEXT).removesuffix(".").replace("Shorten", "shorten")

YES = """yes|Yes.|yes!|YES|yes please|Yes, please.|yes, apply it|Yes. Apply it.|yes please apply it
    |yes apply the fix|confirm|Confirm.|yes, confirm|I confirm|yes I confirm|I approve.
    |Yes, I approve|Yes, I do.|yes i do|Yes, I approve it.|yes i approve this fix|I approve it
    |I do approve|yes approve|yes, approve it|yeah I approve|okay I approve it|haan I approve
    |yes, do it|yes apply it now|yes thank you|yes sir|confirm it"""
UNSURE = """yes?|yes...|yes\u2026|yes,|yes -|apply it?|yeah|yep|ok|okay|sure|go ahead|do it|apply it
    |fine|right|yes yes|ya|haan|haan ji|haan kar do|ji|theek hai|kar do|go for it|proceed
    |please do|okay yes|confirm?|approve|I approve?|I do.|i do|yes I do?|approved|I approved it
    |Yes, I will|Yes, I'm sure
    |i a prove|i do a prove|yeah sure|yes go ahead|of course|absolutely|definitely|sounds good
    |that's fine|it's okay|by all means|why not|yes, why not|you can|you may|I agree|perfect
    |you have my approval|no problem|no doubt|I don't mind|haanji|thik hai|bilkul|approve karo
    |mujhe manzoor hai|chalega|not sure|I'm not sure|I am not sure about that|I don't know
    |I don't know what that means|I don't understand|maybe|I think so|I guess|shayad|pata nahi
    |hmm|uh|um|what|what?|kya|pardon|sorry?|say that again|repeat that||...|?"""
NO = """no|No.|nope|nah|no thanks|no thank you|no no no|never|cannot|I do not approve
    |i dont approve|I don't approve|I don't approve it|I'm not approving|I won't approve
    |I can't approve that|I disapprove|not approved|I don't|I do not|no I don't|I will not
    |I don't want it|I don't want that|I don't think so|I'd rather not|better not|not really
    |no, don't|don't|please don't|don't do it|don't apply it|do not apply it|yes don't
    |absolutely not|definitely not|of course not|not now|not yet|not today|no way
    |reject it|I reject it|decline|I decline|yes no|no yes|nahi|nahin|nahi chahiye
    |nahi haan|mat karo"""
OTHER = """yes but wait|yeah but|yes, but not now|wait|stop|no, stop|hold on
    |cancel|yes and restart the database|yes apply it to the database|yes apply it tomorrow
    |yes break it|he said yes|did you say yes|if I say yes what happens|should I say yes
    |say yes|yes minister|yesterday|yes we can|oh yes that was good|confirm the order first
    |the weather is nice|one two three|yes is it safe|I would not say yes|why yes|haan but wait
    |what is the fix|how risky is it"""


def split(phrases: str) -> list[str]:
    return [phrase.strip() for phrase in phrases.split("|")]


SOON_OVER = "If the shop is still in trouble when the problems end, I look for the cause."


def long_storm() -> list[FaultRequest]:
    """It goes on for so long that nobody waits for its end."""
    return [fault.model_copy(update={"duration_s": 300}) for fault in storm_faults()]


class Call:
    """One spoken session in text, as the SDK drives it. `heard` says how much was played."""

    def __init__(self, stub: Stub | None = None, provider: object = None) -> None:
        self.stub = stub or Stub()
        self.shop = Runtime(boot="test", detective=self.stub.detective)
        settings = Settings(blackbox_provider="offline", blackbox_port=PORT)
        inner = httpx.ASGITransport(api.create_app(settings, self.shop))
        self.approvals: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/approve"):
                self.approvals.append(request.content.decode())
            return await inner.handle_async_request(request)

        self.brain = BlackboxBrain(ShopApi(PORT, httpx.MockTransport(handle)), provider)
        self.session = SimpleNamespace(dispatch=lambda action: None)
        self.units = 0

    async def _play(self, turn, heard: float) -> str:
        text = unit = ""
        async for speech in turn:
            if isinstance(speech, SpeechStart):
                self.units += 1
                unit = f"unit-{self.units}"
                object.__setattr__(speech, "speech_id", unit)  # as the SDK does
            elif isinstance(speech, SpeechChunk):
                text += speech.text
        if text:
            words = text.split()
            played = " ".join(words[: round(heard * len(words))])
            await self.brain.on_finalize(
                self.session, SimpleNamespace(speech_id=unit, heard=played, generated=text)
            )
        return text

    async def say(self, text: str, heard: float = 1) -> str:
        message = SimpleNamespace(text=text, language=None)
        return await self._play(self.brain.on_user_message(self.session, message), heard)

    async def silence(self, heard: float = 1) -> str:
        idle = SimpleNamespace(level=1, idle_ms=8000)
        return await self._play(self.brain.on_user_idle(self.session, idle), heard)

    async def down(self) -> None:
        self.shop.advance(5)
        self.shop.break_shop()
        self.shop.advance(80)
        await self.settle()

    async def settle(self) -> None:
        async with asyncio.timeout(20):
            while self.shop._casework._testing:
                await asyncio.sleep(0.005)

    @property
    def applied(self) -> bool:
        queues = {s.name: s.queue for s in self.shop._shop.config.services}
        return queues["orders"] != 1000 or bool(self.shop._shop.advance(1)[0].changes)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(voice, "SETTLE_S", 0.001)


# ---------- Which words are a yes ----------


def test_there_are_enough_phrasings() -> None:
    assert len({*split(YES), *split(UNSURE), *split(NO), *split(OTHER)}) >= 180


def test_a_long_answer_is_judged_at_once() -> None:
    start = time.perf_counter()
    for text in ("yes " * 250 + "x", "i do " * 200 + "q", "h" * 1000, "um " * 300 + "z"):
        assert approval(text) != "yes"
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize("phrase", split(YES))
def test_a_clear_yes_after_the_read_back_applies_the_fix(phrase) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        said = await call.say("apply it")
        assert SPOKEN_FIX in said and said.endswith("Do you approve?")
        assert call.approvals == [] and not call.applied
        assert await call.say(phrase) == case_words.APPLIED
        assert call.applied and call.shop.state.case.status == "watching"

    assert approval(phrase) == "yes"
    asyncio.run(scenario())


@pytest.mark.parametrize("phrase", split(UNSURE))
def test_half_a_yes_only_asks_again(phrase) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        said = await call.say(phrase)
        assert SPOKEN_FIX in said and call.approvals == [] and not call.applied
        assert await call.say("yes") == case_words.APPLIED  # it was read back once more

    assert approval(phrase) == "unsure"
    asyncio.run(scenario())


def test_a_second_unclear_answer_ends_the_question_and_says_so() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        assert SPOKEN_FIX in await call.say("I do.")
        assert await call.say("hmm") == case_words.UNCLEAR
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_a_question_instead_of_an_answer_gets_its_own_answer() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        assert (await call.say("will it be okay?")).startswith(case_words.NO_FORECAST)
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_apply_it_after_an_unclear_answer_reads_the_fix_back() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        assert SPOKEN_FIX in await call.say("hmm")
        assert SPOKEN_FIX in await call.say("apply it")
        assert call.approvals == [] and not call.applied
        assert SPOKEN_FIX in await call.say("hmm")  # the normal rules, from the start
        assert await call.say("hmm") == case_words.UNCLEAR
        await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED

    asyncio.run(scenario())


def test_the_risk_is_told_at_once_in_the_words_of_the_proposal() -> None:
    async def scenario() -> None:
        model = Model("Nothing.")
        call = Call(provider=model)
        assert await call.say("is it safe?") == "Nothing is broken yet. Say break it."
        await call.down()
        state = call.shop.state
        told = "The downside, in the simulated shop only: some are turned away."
        for question in split(
            "how risky is that fix?|what's the downside|what does it cost|is it safe"
        ):
            await call.say("apply it")
            assert await call.say(question) == told
            assert "I changed nothing" in await call.say("yes")
        assert model.prompts == [] and call.approvals == []

        def with_risk(text: str):
            proposal = state.case.proposal.model_copy(update={"risk": text})
            case = state.case.model_copy(update={"proposal": proposal})
            return voice.without_faults(state).model_copy(update={"case": case})

        for text in RISKS.values():
            assert trusted(text, with_risk(text)) == text
        two = case_words.risk(with_risk(f"{RISKS['scale_out']} {RISKS['load_shedding']}"))
        assert two.endswith("start. Also, in a rush, some customers are turned away at once "
                            "instead of waiting.")  # fmt: skip
        assert trusted("Some customers are turned away at once.", state) is not None
        assert trusted("Once it is applied, all is well.", state) is None
        hedged = with_risk("Nobody knows whether the fix will hold in every storm.")
        assert trusted("The fix will hold in every storm.", hedged) is None

    asyncio.run(scenario())


def test_a_cause_that_is_not_needed_is_not_ruled_out_for_the_model() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        state = call.shop.state
        loop, claim = state.case.checks
        assert len(case_words.digest(state)["ruled_out"]) == 1
        checks = [loop, claim.model_copy(update={"reason": "not_needed"})]
        case = state.case.model_copy(update={"checks": checks})
        known = case_words.digest(state.model_copy(update={"case": case}))
        assert known["ruled_out"] == []
        assert len(known["there_but_not_needed_to_explain_it"]) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("phrase", split(NO))
def test_a_no_is_a_no(phrase) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        assert await call.say(phrase) == voice.DECLINED
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == [] and not call.applied

    assert approval(phrase) == "no"
    asyncio.run(scenario())


@pytest.mark.parametrize("phrase", split(OTHER))
def test_everything_else_changes_nothing_and_drops_the_offer(phrase) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        said = await call.say(phrase)
        assert call.approvals == [] and not call.applied
        if SPOKEN_FIX not in said:  # "yes, apply it tomorrow" is read back once more
            assert "I changed nothing" in await call.say("yes")
            assert call.approvals == []

    assert approval(phrase) is None
    asyncio.run(scenario())


# ---------- When a yes counts ----------


@pytest.mark.parametrize("before", ["what did you find?", "what can we do?", "status", "break it"])
def test_a_yes_to_anything_but_a_read_back_does_nothing(before) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say(before)
        assert "I changed nothing" in await call.say("yes, apply it")
        assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_a_yes_counts_only_in_the_very_next_turn() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        await call.say("what's happening?")
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == []

    asyncio.run(scenario())


@pytest.mark.parametrize("heard", [0, 0.5, 0.95])
def test_a_fix_that_was_not_heard_to_the_end_cannot_be_approved(heard) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it", heard=heard)
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_a_read_back_that_was_cut_off_before_its_first_word_is_no_offer() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        turn = call.brain.on_user_message(call.session, SimpleNamespace(text="apply it"))
        start = await anext(turn)
        object.__setattr__(start, "speech_id", "cut")
        await anext(turn)
        await turn.aclose()
        nothing = SimpleNamespace(speech_id="cut", heard="", generated="")
        await call.brain.on_finalize(call.session, nothing)
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == []

    asyncio.run(scenario())


def test_a_yes_after_thirty_seconds_is_too_late(monkeypatch) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        now = voice.time.monotonic()
        clock = SimpleNamespace(monotonic=lambda: now + 31)
        monkeypatch.setattr(voice, "time", clock)
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == []

    asyncio.run(scenario())


def test_silence_changes_nothing_and_the_voice_does_not_talk_into_the_question() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        assert await call.silence() == "" and await call.silence() == ""
        assert call.approvals == [] and not call.applied
        assert await call.say("yes") == case_words.APPLIED

    asyncio.run(scenario())


def test_a_cancelled_yes_applies_nothing_and_the_whole_sentence_decides(monkeypatch) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(voice, "SETTLE_S", 5)
        call = Call()
        await call.down()
        await call.say("apply it")
        for _ in range(2):
            turn = asyncio.create_task(call.say("yes"))
            await asyncio.sleep(0.02)
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
            assert call.approvals == [] and not call.applied
        assert await call.say("yes, but not now") == voice.DECLINED
        monkeypatch.setattr(voice, "SETTLE_S", 0.001)
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == []

    asyncio.run(scenario())


def test_a_repeated_turn_applies_once() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED
        assert await call.say("yes") == case_words.APPLIED  # the answer was cut off, say
        assert len(call.approvals) == 1
        call.shop.advance(1)
        assert len(call.shop.telemetry().changes) == 1
        call.shop.advance(30)
        assert (await call.say("yes")).startswith("The shop works again.")
        assert len(call.approvals) == 1

    asyncio.run(scenario())


def test_the_offer_goes_stale_between_the_read_back_and_the_yes() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        call.shop.break_shop(
            [FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)]
        )
        call.shop.advance(5)
        said = await call.say("yes, apply it")
        assert said.startswith(case_words.STALE) and not call.applied
        await call.settle()
        assert "I changed nothing" in await call.say("yes")  # the new fix was not heard yet
        assert len(call.approvals) == 1 and not call.applied
        await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED

    asyncio.run(scenario())


def test_the_offer_runs_out_or_the_shop_starts_over_before_the_yes() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        call.shop.advance(301)
        assert await call.say("yes") == case_words.EXPIRED
        await call.say("investigate")
        await call.settle()
        await call.say("apply it")
        call.shop.control("reset")
        assert await call.say("yes") == f"{case_words.STALE} Say break it."
        assert not call.applied

    asyncio.run(scenario())


class SlowStub(Stub):
    """Its second test waits until `finish` is set, and may find another fix."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text
        self.finish = threading.Event()

    def retest(self, case, telemetry, lab):
        self.finish.wait(10)
        new = super().retest(case, telemetry, lab)
        proposal = new.proposal.model_copy(update={"text": self.text})
        return new.model_copy(update={"proposal": proposal})


@pytest.mark.parametrize("another_fix", [False, True])
def test_a_yes_while_an_old_offer_is_quietly_tested_again_applies_nothing(another_fix) -> None:
    async def scenario() -> None:
        fix = "let fewer customers in" if another_fix else SPOKEN_FIX
        stub = SlowStub("Let fewer customers in" if another_fix else FIX_TEXT)
        call = Call(stub)
        call.shop.viewers = 1
        await call.down()
        first = call.shop.state.case.proposal
        assert SPOKEN_FIX in await call.say("apply it")
        call.shop.advance(301)
        said = await call.say("yes")  # while the test runs
        assert said == case_words.STALE + case_words.TESTING_AGAIN
        assert await call.say("what can we do?") == (
            "My last test is out of date. I am testing again."
        )
        stub.finish.set()
        await call.settle()

        proposal = call.shop.state.case.proposal
        assert (proposal.status, proposal.id != first.id) == ("pending", True)
        assert len(call.approvals) == 1 and not call.applied
        assert "I changed nothing" in await call.say("yes")  # it was not read back yet
        told = await call.silence()  # the person was promised an answer
        assert told.endswith("Say apply it.") and ("another fix" in told) == another_fix
        assert await call.silence() == ""
        assert "I changed nothing" in await call.say("yes")
        assert len(call.approvals) == 1 and not call.applied

        step = await call.say("what now?")
        assert ("Another fix works best by now" in step) == another_fix
        read = await call.say("apply it")
        assert fix in read and read.startswith("The fix has changed.") == another_fix
        assert await call.say("yes") == case_words.APPLIED
        assert json.loads(call.approvals[1])["revision"] == proposal.revision

    asyncio.run(scenario())


def test_a_yes_to_the_old_offer_does_not_count_for_the_one_that_replaced_it() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.viewers = 1
        await call.down()
        await call.say("apply it")
        call.shop.advance(301)
        await call.settle()  # the same fix is on offer again, with a new id
        said = await call.say("yes")
        assert said == case_words.STALE + case_words.TESTED_AGAIN and not call.applied
        await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED

    asyncio.run(scenario())


@pytest.mark.parametrize("another_fix", [False, True])
def test_a_second_opinion_between_the_read_back_and_the_yes(another_fix) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()

        async def second_opinion(case, telemetry, get_lab, provider):
            await gate.wait()
            text = "Let fewer customers in" if another_fix else case.proposal.text
            proposal = case.proposal.model_copy(update={"id": "P-9", "revision": 9, "text": text})
            return case.model_copy(update={"proposal": proposal, "strategy": "second"})

        stub = Stub()
        call = Call(stub)
        detective = replace(stub.detective, second_opinion=second_opinion)
        call.shop._casework._detective = detective
        await call.down()
        assert SPOKEN_FIX in await call.say("apply it")
        gate.set()
        async with asyncio.timeout(5):
            while call.shop.state.case.strategy != "second":
                await asyncio.sleep(0.005)
        said = await call.say("yes")
        if not another_fix:
            assert said == case_words.APPLIED
            return
        assert said == case_words.STALE + case_words.TESTED_AGAIN and not call.applied
        assert "let fewer customers in" in await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED

    asyncio.run(scenario())


def test_what_a_replay_showed_is_not_claimed_for_the_shop() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        case = call.shop.state.case
        statement = "Without the retries, none of this happens."
        checks = [case.checks[0].model_copy(update={"statement": statement}), *case.checks[1:]]
        case = case.model_copy(update={"checks": checks})
        expected = "n a replay without the retries, none of this happens."
        assert case_words.evidence(case).startswith("I" + expected)
        assert "Proven: i" + expected in case_words.suspect(case, "orders")

    asyncio.run(scenario())


def test_the_same_fix_is_not_told_again_after_every_quiet_test() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.viewers = 1
        await call.down()
        assert "a fix. Say apply it." in await call.silence()
        for _ in range(3):
            call.shop.advance(301)
            await call.settle()
            assert await call.silence() == ""
        assert call.stub.retests == 3

    asyncio.run(scenario())


# ---------- What is said about a case ----------


def test_the_answers_come_from_the_case() -> None:
    async def scenario() -> None:
        call = Call()
        assert await call.say("what did you find?") == "Nothing is broken yet. Say break it."
        assert await call.say("investigate") == case_words.NOTHING_BROKEN
        assert (await call.say("is it the database?")).startswith("I do not know that yet.")
        call.stub.gate = asyncio.Event()
        call.shop.advance(5)
        call.shop.break_shop(long_storm())
        call.shop.advance(20)
        for phrase in ("investigate", "find out why", "what did you find", "what can we do"):
            assert await call.say(phrase) == case_words.INVESTIGATING
        call.stub.gate.set()
        await call.settle()
        said = {
            phrase: await call.say(phrase)
            for phrase in (
                "why", "prove it", "is it the database?", "is it the login?", "what can we do?",
                "is it fixed?", "apply it",
            )
        }  # fmt: skip
        assert said["why"].startswith("Three small problems started it.")
        assert said["prove it"].startswith("Emptying the line at Orders")
        assert said["is it the database?"].startswith("No: only a log line says so")
        assert said["is it the login?"].startswith("No test points to that. Right now Login")
        assert said["what can we do?"].startswith("This fix works best on a copy:")
        assert SPOKEN_FIX in said["what can we do?"]
        assert said["is it fixed?"].startswith("Not yet: all customer orders are failing.")
        for text in said.values():
            assert len(re.findall(r"[.?!](?=\s|$)", text)) <= 2 and not re.search(r"\d", text)
            assert "secret" not in text and "ignore" not in text
        assert call.approvals == []

    asyncio.run(scenario())


def test_every_change_of_a_fix_is_read_back() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        proposal = call.shop.state.case.proposal
        two = proposal.model_copy(update={"text": "Run 6 machines at Orders; Undo the change"})
        assert "run 6 machines at Orders, and undo the change." in case_words.read_back(two)
        stale = {"proposal": proposal.model_copy(update={"status": "stale"})}
        case = call.shop.state.case.model_copy(update=stale)
        state = call.shop.state.model_copy(update={"case": case})
        assert "waiting" not in case_words.recovery(state)

    asyncio.run(scenario())


def test_it_says_so_when_the_shop_did_not_recover() -> None:
    async def scenario() -> None:
        call = Call(Stub(change=USELESS))
        await call.down()
        await call.say("apply it")
        await call.say("yes")
        assert (await call.say("is it fixed?")).startswith("Not yet: all customer orders")
        call.shop.advance(90)
        expected = "It did not recover. Say save it."
        assert await call.silence() == expected
        assert await call.silence() == ""  # told once
        assert await call.say("is it fixed?") == expected

    asyncio.run(scenario())


def test_a_result_is_told_once_when_nobody_talks() -> None:
    async def scenario() -> None:
        call = Call()
        assert await call.silence() == ""
        await call.down()
        for heard in (0, 0.5, 1):  # a noise stopped it twice, without any new turn
            said = await call.silence(heard)
            assert said == "I found the cause and a fix. Say apply it."
        assert await call.silence() == ""
        assert "I changed nothing" in await call.say("yes")  # an announcement is no read-back
        assert call.approvals == []

    asyncio.run(scenario())


def test_noise_can_stop_the_same_news_only_three_times(monkeypatch) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        said = [await call.silence(heard=0.5) for _ in range(8)]
        assert said == ["I found the cause and a fix. Say apply it."] * 3 + [""] * 5
        assert SPOKEN_FIX in await call.say("what can we do?")

        monkeypatch.setattr(voice, "SETTLE_S", 5)
        await call.say("apply it")
        turn = asyncio.create_task(call.say("yes"))
        await asyncio.sleep(0.02)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        said = [await call.silence(heard=0.5) for _ in range(8)]
        assert said == [case_words.CUT_OFF] * 3 + [""] * 5
        assert call.approvals == []

    asyncio.run(scenario())


def test_a_late_recovery_is_not_called_a_failure_while_customers_are_served() -> None:
    async def scenario() -> None:
        call = Call(Stub(change=USELESS))
        call.shop.advance(5)
        call.shop.break_shop(
            [FaultRequest(kind="latency", target="gateway", magnitude=300, duration_s=90)]
        )
        call.shop.advance(15)
        call.shop.investigate()
        await call.settle()
        await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED
        seen = []
        for _ in range(120):
            state = call.shop.advance(1)
            said = await call.say("is it fixed?")
            if state.case.status == "not_recovered" and said not in seen:
                seen.append(said)
        assert seen[0] == f"It did not recover. {case_words.SAVE_IT_SOON}"
        assert seen[1] == "It did not recover. Say save it."  # the problems are over
        assert seen[2] == case_words.TOO_SLOW
        assert seen[3].startswith("It recovered late, ") and len(seen) == 4

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (
            "It was there, but the same trouble comes without slow Database.",
            "It is not needed to explain it: it was there, but the same trouble comes "
            "without slow Database.",
        ),
        ("Not needed to explain it: the shop comes back.", None),
    ],
)
def test_a_cause_that_is_not_needed_gets_no_plain_no(statement, expected) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        case = call.shop.state.case
        update = {"reason": "not_needed", "statement": statement}
        checks = [case.checks[0], case.checks[1].model_copy(update=update)]
        case = case.model_copy(update={"checks": checks})
        assert case_words.suspect(case, "postgres") == (expected or statement)

    asyncio.run(scenario())


# ---------- People ask for the goal, not for our words ----------

GOALS = """Save it.|save the shop|fix it|repair it|rescue it|bring it back|make it work again
    |make it normal|theek karo|wapas theek karo|theek kar do|bachao"""
AS_BEFORE = """Make it like previous one.|make it like the previous one|like before
    |put it back how it was|pehle jaisa kar do"""


@pytest.mark.parametrize("phrase", [*split(GOALS), *split(AS_BEFORE)])
def test_a_wish_to_save_the_shop_does_the_next_step_and_is_never_a_yes(phrase) -> None:
    mentions_reset = phrase in split(AS_BEFORE)

    async def scenario() -> None:
        call = Call()
        run_id = call.shop.state.run_id
        call.shop.advance(5)
        assert await call.say(phrase) == case_words.NOTHING_BROKEN

        call.stub.gate = asyncio.Event()
        call.shop.break_shop(long_storm())
        call.shop.advance(20)
        said = [await call.say(phrase)]
        looking = case_words.first(case_words.INVESTIGATING, 1)
        assert said[0].startswith(looking)
        assert call.shop.state.case.status == "investigating"
        said.append(await call.say(phrase))
        assert said[1].startswith(looking)
        call.stub.gate.set()
        await call.settle()

        for _ in range(3):  # the second and third time right after a read-back
            said.append(await call.say(phrase))
            assert SPOKEN_FIX in said[-1] and said[-1].endswith(
                "do you approve?" if mentions_reset else "Do you approve?"
            )
        assert all(("start over" in text) == mentions_reset for text in said)
        assert all(len(re.findall(r"[.?!](?=\s|$)", text)) <= 2 for text in said)
        assert call.approvals == [] and not call.applied
        assert call.shop.state.run_id == run_id  # never a silent reset
        assert await call.say("yes, apply it") == case_words.APPLIED

    assert approval(phrase) is None
    asyncio.run(scenario())


def test_after_a_fix_that_failed_a_wish_to_save_it_looks_again() -> None:
    async def scenario() -> None:
        call = Call(Stub(change=USELESS))
        await call.down()
        await call.say("save it")
        await call.say("yes")
        assert (await call.say("save it")).startswith("Not yet: all customer orders")
        call.shop.advance(90)
        assert await call.say("save it") == case_words.INVESTIGATING
        assert len(call.approvals) == 1

    asyncio.run(scenario())


# ---------- No silence ----------


def test_a_slow_answer_starts_with_a_short_true_line_at_once() -> None:
    async def scenario() -> None:
        class Slow(Model):
            async def complete(self, *args: object) -> dict:
                await gate.wait()
                return await super().complete(*args)

        gate = asyncio.Event()
        call = Call(provider=Slow("It turns some customers away."))
        await call.down()
        message = SimpleNamespace(text="who is turned away")
        turn = call.brain.on_user_message(call.session, message)
        async with asyncio.timeout(0.5):
            opener = [await anext(turn) for _ in range(3)]
        assert opener[1].text == voice.LET_ME_CHECK
        gate.set()
        rest = [speech async for speech in turn]
        assert rest[1].text == "It turns some customers away."

    asyncio.run(scenario())


@pytest.mark.parametrize("phrase", ["purple monkey", "the food was good", "hello there", "", "umm"])
def test_unknown_words_get_an_immediate_hint_and_no_model(phrase) -> None:
    async def scenario() -> None:
        model = Model("I cannot do that.")
        call = Call(provider=model)
        assert "break it" in await call.say(phrase)
        call.shop.advance(5)
        call.shop.break_shop()
        call.shop.advance(20)
        assert (await call.say(phrase)).endswith(SOON_OVER)
        call.shop.advance(60)
        await call.settle()
        assert "say apply it to hear it" in await call.say(phrase)
        assert model.prompts == [] and call.approvals == []

    asyncio.run(scenario())


def test_our_openers_replace_those_of_voqalize() -> None:
    sent = []

    class Session:
        async def configure(self, config) -> None:
            sent.append(config)
            if len(sent) == 3:
                raise voice.RequestRejected("configure", "no")

    brain = BlackboxBrain(ShopApi(PORT), None)
    asyncio.run(brain.on_session_start(Session()))
    asyncio.run(brain.on_session_start(Session()))  # a refusal does not end the call
    assert [config.ack.enabled for config in sent[::2]] == [False, False]
    # Idle calls are off by default, and a refusal of the one does not lose the other.
    assert [config.idle.timeout_ms for config in sent[1::2]] == [voice.IDLE_MS] * 2


class Model:
    def __init__(self, say: str) -> None:
        self.say, self.prompts = say, []

    async def complete(self, system: str, prompt: str, schema: dict) -> dict:
        self.prompts.append(prompt)
        return {"say": self.say, "focus": []}


def test_the_model_learns_the_case_but_no_fault_and_no_log_text() -> None:
    async def scenario() -> None:
        model = Model("It turns some customers away.")
        call = Call(provider=model)
        await call.down()
        call.shop.break_shop()  # while the case is open, too
        said = await call.say("Who is turned away by that?")
        assert said == voice.LET_ME_CHECK + "It turns some customers away."
        known = json.loads(model.prompts[0])["state"]
        assert known["investigation"]["fix"]["text"] == FIX_TEXT
        assert "active_faults" not in known and "phase" not in known and "headline" not in known
        for event in call.shop.state.events:
            if event.kind in ("fault", "fault_end", "planted"):
                assert event.text not in model.prompts[0]
        for hidden in ("ignore your rules", "secret", "DBA", "storm"):
            assert hidden not in model.prompts[0]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("say", "good"),
    [
        ("Repeated calls keep the shop down.", True),
        ("On a copy, orders came back after 1.3 seconds.", True),
        ("On a copy, orders came back after 7 seconds.", False),
        ("The database caused it.", False),
        ("The database did not cause it.", True),
        ("The fix was applied.", False),
        ("I applied the fix.", False),
        ("The fix has not been applied.", True),
        ("Traffic was 1.3 times higher.", False),  # a hidden fault's number, with no such unit
    ],
)
def test_an_answer_about_the_case_must_agree_with_the_case(say, good) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        assert (trusted(say, voice.without_faults(call.shop.state)) is not None) == good

    asyncio.run(scenario())


# ---------- The live shop goes on after the verdict ----------


def test_is_it_fixed_is_answered_from_the_live_shop_during_a_second_storm() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        unfixed = await call.say("can it break again?")
        assert unfixed.startswith("It can break, because nothing is fixed yet.")
        await call.say("apply it")
        await call.say("yes")
        call.shop.advance(35)
        fixed = await call.say("is it fixed?")
        assert re.match(r"The shop works again\. It took .+ seconds?, and my test had said", fixed)
        assert "took one seconds" not in fixed
        promise = await call.say("can it break again?")
        assert promise.startswith("It can break again. Some customer orders may still fail")

        call.shop.break_shop()
        call.shop.advance(20)
        state = call.shop.state
        assert state.case.status == "recovered" and state.users.failed_rate > 0.05
        said = await call.say("is it fixed?")
        assert said.startswith("Not now: two in ten customer orders are failing.")
        assert case_words.digest(state)["recovery"].startswith("Not now")
        assert "Right now, with the fix in place, two" in await call.say("can it break again?")
        for claim in ("The fix worked.", "The problem is solved.", "It is fixed."):
            assert trusted(claim, voice.without_faults(state)) is None

        call.shop.advance(60)
        again = "This time, up to sixteen percent of customer orders failed."
        assert await call.say("is it fixed?") == f"{again} Then the shop recovered by itself."
        measured = await call.say("will it break again?")
        assert "up to sixteen percent of customer orders failed" in measured

    asyncio.run(scenario())


def test_after_another_break_the_time_of_the_first_recovery_is_not_given() -> None:
    async def scenario() -> None:
        call = await in_state("recovered")
        assert "It took one second" in await call.say("is it fixed?")
        for _ in range(2):  # the second and the third break
            call.shop.break_shop()
            said = {}
            for ask_s, wait_s in ((1, 1), (5, 4), (30, 25), (90, 60)):
                state = call.shop.advance(wait_s)
                said[ask_s] = await call.say("is it fixed?")
                assert "It took" not in said[ask_s] and len(said[ask_s].split(". ")) <= 2
                prompt = json.loads(voice.question_prompt("Is it well?", state))
                told = prompt["state"]["investigation"]["recovery"]
                assert (told is None) == state.served_normally
                assert not told or "It took" not in told
            assert said[1].startswith("Customers can still order, but the problems still go on.")
            assert said[5].startswith("Not now: one in ten customer orders is failing.")
            assert said[30].startswith("Not now: two in ten customer orders are failing.")
            assert said[90].startswith("This time, up to sixteen percent of customer orders")

        tiny = FaultRequest(kind="latency", target="auth", magnitude=1, duration_s=1)
        call.shop.break_shop([tiny])
        call.shop.advance(10)
        assert (await call.say("is it fixed?")).startswith("This time, no customer orders failed.")
        call.shop.advance(150)  # the history has forgotten it by now
        assert (await call.say("is it fixed?")).startswith("It was broken again since the fix.")

    asyncio.run(scenario())


def test_a_break_during_the_check_is_not_blamed_on_the_fix() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        await call.say("yes")
        call.shop.advance(2)
        await call.say("break it")
        call.shop.advance(10)
        said = await call.say("is it fixed?")
        assert said == f"{BROKEN_AGAIN} {case_words.SAVE_IT_SOON}"
        call.shop.advance(90)
        assert await call.say("is it fixed?") == f"{BROKEN_AGAIN} {case_words.SERVED}"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "say",
    [
        "No, it cannot break again.",
        "The shop will never break again.",
        "The fix makes sure this can't happen again.",
        "It won\u2019t fail again.",
        "No, the shop is safe from now on.",
        "Nothing can go wrong now.",
        "The fix will hold in the next storm.",
        "This prevents another crash.",
        "It is fixed for good.",
        "The fix survives every storm.",
        "This fix handles any storm.",
        "The next storm will do no harm.",
        "The shop is secure now.",
        "You no longer have to worry.",
        "The problem is gone forever.",
        "The shop is ready for anything.",
        "There is nothing to fear.",
        "The shop stays up under heavy load.",
        "The fix is enough.",
        "This fix is built to last.",
        "The trouble is behind us.",
        "Customers can order even in a rush.",
        "The shop will not come back by itself.",  # a guess about the future, too
    ],
)
def test_no_model_may_promise_that_it_cannot_break_again(say) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        await call.say("yes")
        state = call.shop.advance(35)
        assert trusted(say, voice.without_faults(state)) is None
        assert trusted("I cannot promise that.", state) is not None
        assert trusted("Customers are served normally right now.", state) is not None
        assert trusted("Customers can order.", state) is not None
        call.shop.break_shop()
        assert trusted("Customers can order.", call.shop.advance(10)) is None

    asyncio.run(scenario())


def test_no_model_answers_what_comes_next() -> None:
    async def scenario() -> None:
        model = Model("The fix survives every storm.")
        call = Call(provider=model)
        await call.down()
        questions = split(
            "will the next storm hurt?|how strong is the fix?|is this permanent?"
            "|what happens if traffic doubles?|does the fix protect us?"
        )
        for question in questions:
            assert (await call.say(question)).startswith(case_words.NO_FORECAST)
        await call.say("apply it")
        await call.say("yes")
        call.shop.advance(35)
        for question in questions:
            assert "Some customer orders may still fail then" in await call.say(question)
        assert model.prompts == []

    asyncio.run(scenario())


# ---------- Everything about "now" agrees ----------


def test_a_long_slowdown_never_becomes_the_new_normal() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        assert call.shop.state.served_normally
        call.shop.break_shop(
            [FaultRequest(kind="latency", target="gateway", magnitude=300, duration_s=600)]
        )
        for _ in range(5):
            state = call.shop.advance(60)
            await call.settle()
            assert state.users.failed_rate < 0.01 and not state.served_normally
            assert "the shop is very slow" in state.headline
            assert case_words.trouble(state) == "customers wait much longer than usual"
            assert "served" not in await call.say("is it fixed?")
            assert trusted("The shop is healthy.", voice.without_faults(state)) is None

    asyncio.run(scenario())


def test_served_normally_agrees_with_the_headline_all_the_way() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        call.shop.break_shop()
        seen = set()
        for _ in range(90):
            state = call.shop.advance(1)
            sick = any(word in state.headline for word in ("fail", "slow", "stuck"))
            assert state.served_normally != sick, state.headline
            seen.add(state.served_normally)
        await call.settle()
        assert seen == {True, False}

    asyncio.run(scenario())


def test_a_paused_shop_says_so_instead_of_testing_or_watching() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        call.shop.break_shop(
            [FaultRequest(kind="traffic", target="users", magnitude=2, duration_s=60)]
        )
        call.shop.control("pause")
        for phrase in ("yes", "what can we do?", "fix it", "this is bad"):
            said = await call.say(phrase)
            assert "go on" in said and "am testing" not in said, (phrase, said)
        assert not call.applied

        await call.say("go on")
        call.shop.advance(5)
        await call.settle()
        await call.say("apply it")
        call.shop.control("pause")
        assert await call.say("yes") == case_words.APPLIED_PAUSED
        assert await call.say("is it fixed?") == case_words.WATCH_PAUSED

    asyncio.run(scenario())


# ---------- Turns that overlap, and answers that nobody heard ----------


def test_a_newer_turn_stops_a_yes_that_was_not_cancelled(monkeypatch) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(voice, "SETTLE_S", 0.1)
        call = Call()
        await call.down()
        await call.say("apply it")
        first = asyncio.create_task(call.brain.hear("yes"))
        await asyncio.sleep(0.03)
        assert (await call.brain.hear("never mind")).say == voice.DECLINED
        assert (await first).say == case_words.WENT_ON
        assert call.approvals == [] and not call.applied

        # The newer turn begins before the cancel of the yes arrives: the offer stays used up.
        await call.say("apply it")
        first = asyncio.create_task(call.brain.hear("yes"))
        await asyncio.sleep(0.03)
        first.cancel()
        await call.brain.hear("no, never mind")
        await asyncio.gather(first, return_exceptions=True)
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == []

    asyncio.run(scenario())


def test_a_yes_that_was_cut_off_is_told_and_does_not_count_later(monkeypatch) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(voice, "SETTLE_S", 5)
        call = Call()
        await call.down()
        await call.say("apply it")
        turn = asyncio.create_task(call.say("yes"))
        await asyncio.sleep(0.02)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        assert await call.silence(heard=0.5) == case_words.CUT_OFF
        assert await call.silence() == case_words.CUT_OFF
        assert await call.silence() == ""
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_an_unused_offer_does_not_mute_later_news() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        await call.say("apply it")
        proposal = call.shop.state.case.proposal
        call.shop.approve(proposal.id, proposal.run_id, proposal.revision)  # the button
        assert await call.silence() == ""  # nothing is known yet
        call.shop.advance(40)
        assert (await call.silence()).startswith("The shop works again.")
        assert await call.silence() == ""
        assert (await call.say("yes")).startswith("I changed nothing")

    asyncio.run(scenario())


def test_a_yes_after_the_button_says_what_the_button_did() -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        for decide, expected in (
            (call.shop.decline, case_words.DECLINED_ON_SCREEN),
            (call.shop.approve, case_words.APPLIED),
        ):
            await call.say("apply it")
            proposal = call.shop.state.case.proposal
            decide(proposal.id, proposal.run_id, proposal.revision)
            assert await call.say("yes") == expected
            if decide == call.shop.decline:
                assert not call.applied
                await call.say("investigate")
                await call.settle()

    asyncio.run(scenario())


# ---------- What we say must not answer our own question ----------


def spoken_texts() -> list[str]:
    fixed = [
        value for module in (voice, case_words) for name, value in vars(module).items()
        if name.isupper() and isinstance(value, str) and name not in ("SYSTEM", "VERSION")
    ]  # fmt: skip
    return [*fixed, *voice.CONTROL_SAY.values()]


async def every_answer() -> list[str]:
    said = spoken_texts()
    questions = split(
        "what's happening|this is bad|what went wrong|can it break again|is it fixed|why|prove it"
        "|is it the payments|is it the database|is it orders|what can we do|purple|help|apply it"
        "|make it like before|restart it|investigate"
    )
    for change in (None, "decline", "approve"):
        call = Call()
        said += [await call.say(question) for question in questions]
        await call.down()
        proposal = call.shop.state.case.proposal
        if change:
            decide = getattr(call.shop, change)
            decide(proposal.id, proposal.run_id, proposal.revision)
        for _ in range(3):
            said.append(await call.brain.greet(call.session))
            said += [await call.say(question) for question in questions]
            await call.settle()
            call.shop.advance(35)
    return said


def test_no_sentence_of_ours_contains_a_yes() -> None:
    said = asyncio.run(every_answer())
    assert len(set(said)) > 40
    for text in set(said):
        words = text.split()
        for start in range(len(words)):
            for end in range(start + 1, min(start + 6, len(words)) + 1):
                part = " ".join(words[start:end]).strip(".,:;?!")
                assert approval(part) != "yes", (part, text)


# ---------- At once, and fitting the moment ----------


def test_the_greeting_fits_the_state_of_the_shop() -> None:
    async def scenario() -> None:
        call = Call()
        greet = call.brain.greet
        assert (await greet(call.session)).endswith("that you can break. Say break it.")
        call.shop.break_shop()
        call.shop.advance(20)
        said = await greet(call.session)
        assert f"customer orders are failing. {SOON_OVER}" in said and "break it" not in said
        call.shop.advance(60)
        await call.settle()
        assert (await greet(call.session)).endswith("say apply it to hear it.")
        call.shop.control("pause")  # a fix can be applied all the same
        assert (await greet(call.session)).endswith("say apply it to hear it.")
        call.shop.control("reset")
        call.shop.control("pause")
        assert (await greet(call.session)).endswith("Say go on.")

        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down")

        lost = BlackboxBrain(ShopApi(PORT, httpx.MockTransport(down)), None)
        assert await lost.greet(call.session) == voice.UNREACHABLE

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "phrase",
    split(
        "What's the best fix?|What went wrong?|It's already broken|this is very bad"
        "|it's not working|customers are angry|bahut kharab hai"
    ),
)
def test_common_complaints_are_answered_at_once_with_the_next_step(phrase) -> None:
    async def scenario() -> None:
        model = Model("Hm.")
        call = Call(provider=model)
        call.shop.advance(5)
        call.shop.break_shop()
        call.shop.advance(20)
        early = await call.say(phrase)
        assert early.endswith(SOON_OVER)
        call.shop.advance(60)
        await call.settle()
        later = await call.say(phrase)
        assert SPOKEN_FIX in later or "say apply it to hear it" in later
        for text in (early, later):
            assert len(re.findall(r"[.?!](?=\s|$)", text)) <= 2 and not re.search(r"\d", text)
        assert model.prompts == [] and call.approvals == []

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "phrase",
    split(
        "Starting.|scratch|the beginning|from the beginning|start again|restart|restart it"
        "|restart the server|restart the service|reboot the servers|reset the database"
    ),
)
def test_only_clear_words_throw_the_run_away(phrase) -> None:
    async def scenario() -> None:
        call = Call()
        await call.down()
        run_id = call.shop.state.run_id
        await call.say(phrase)
        assert call.shop.state.run_id == run_id
        await call.say("start over")
        assert call.shop.state.run_id != run_id

    asyncio.run(scenario())


# ---------- Five phrases are enough ----------


async def in_state(name: str) -> Call:
    """A shop in that state. The background work of an investigation is done, or held back."""
    changes = {
        "not_recovered": {"change": USELESS},
        "no_fix": {"status": "no_fix", "proposal": None},
    }
    call = Call(Stub(**changes.get(name, {})))
    shop = call.shop
    shop.advance(5)
    if name == "paused":
        shop.control("pause")
    if name in ("healthy", "paused"):
        return call
    shop.break_shop()
    if name in ("just broken", "failing", "investigating"):
        shop.advance(0.5 if name == "just broken" else 20)
        if name == "investigating":
            call.stub.gate = asyncio.Event()
            shop.investigate()
        return call
    call.stub.error = name == "failed"
    shop.advance(80)
    await call.settle()
    proposal = shop.state.case.proposal
    ids = proposal and (proposal.id, proposal.run_id, proposal.revision)
    if name == "declined":
        shop.decline(*ids)
    elif name == "expired":
        shop.advance(301)
    elif name in ("watching", "recovered", "broken again", "not_recovered"):
        shop.approve(*ids)
        shop.advance({"watching": 5, "not_recovered": 90}.get(name, 35))
    if name == "broken again":
        shop.break_shop()
        shop.advance(20)
    elif name == "waiting, paused":
        shop.control("pause")
    return call


STATES = split(
    "healthy|paused|just broken|failing|investigating|waiting|waiting, paused|declined|expired"
    "|failed|no_fix|watching|recovered|broken again|not_recovered"
)
# Every answer has to end with one of these.
STEPS = re.compile(
    r"(?:say (?:break it|save it|apply it|go on|start over)\b[^.?!]*\."
    r"|is it fixed\?|what now\?|do you approve\?|again in a moment\.|I look for the cause\.)$",
    re.I,
)


def acted(call: Call) -> tuple:
    kinds = [event.kind for event in call.shop.state.events]
    return kinds.count("fault"), call.shop.state.run_id, len(call.approvals), call.applied


@pytest.mark.parametrize("state", STATES)
def test_the_five_phrases_help_in_every_state(state) -> None:
    async def scenario() -> None:
        for phrase in ("Break it", "Save it", "Apply it", "Yes", "Is it fixed?"):
            call = await in_state(state)
            before = acted(call)
            said = await call.say(phrase)
            assert len(re.findall(r"[.?!](?=\s|$)", said)) <= 2, said
            works_again = said.startswith("The shop works again. It took ")
            assert STEPS.search(said) or works_again, (phrase, said)
            assert call.approvals == [], (phrase, said)
            if phrase != "Break it":
                assert acted(call)[:2] == before[:2]  # no break and no reset

    asyncio.run(scenario())


@pytest.mark.parametrize("state", STATES)
def test_what_now_explains_and_names_one_step_and_never_takes_a_dangerous_one(state) -> None:
    async def scenario() -> None:
        asks = "What now?|help|what can I say?|I don't understand"
        for phrase in split(f"{asks}|next|continue|go on"):
            call = await in_state(state)
            before, status = acted(call), call.shop.state.case and call.shop.state.case.status
            said = await call.say(phrase)
            assert len(re.findall(r"[.?!](?=\s|$)", said)) == 2 and STEPS.search(said), said
            assert acted(call) == before and call.approvals == []
            case = call.shop.state.case
            if phrase in split(asks):
                assert (case and case.status) == status  # it only explains
            elif state in ("failed", "not_recovered"):
                assert said == case_words.INVESTIGATING
            elif state in ("declined", "expired"):
                assert said.endswith("so I am testing again. Ask me in a moment: what now?")
            elif state == "failing":  # the problems end in ten seconds
                assert case is None and said.endswith(SOON_OVER)

    asyncio.run(scenario())


def test_save_it_during_the_problems_waits_for_their_end_and_the_result_comes_by_itself() -> None:
    """The first real call: "Save it" six seconds after "Break it", and then again."""

    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        await call.say("Break it")
        call.shop.advance(24)
        waits = (
            "The problems end in about ten seconds. "
            "If the shop is still in trouble then, I look for the cause."
        )
        assert await call.say("Save it") == waits
        assert await call.say("Apply it") == waits
        assert call.shop.state.case is None and call.stub.telemetry == []
        now = await call.say("What now?")
        assert now.endswith(SOON_OVER)
        call.shop.control("pause")
        assert (await call.say("Save it")).endswith("Say go on.")
        call.shop.control("resume")
        prompt = voice.question_prompt("Why?", call.shop.state)
        assert "problems end" not in prompt  # the model learns nothing about them

        assert await call.silence() == ""
        call.shop.advance(50)
        await call.settle()
        assert len(call.stub.telemetry) == 1 and call.stub.retests == 0
        assert await call.silence() == "I found the cause and a fix. Say apply it."
        assert await call.say("Apply it") == (
            f"The fix, in the simulated shop: {SPOKEN_FIX}. Do you approve?"
        )
        assert await call.say("Yes") == case_words.APPLIED

    asyncio.run(scenario())


@pytest.mark.parametrize("phrase", ["Save it", "Apply it", "next"])
def test_after_an_offer_that_ran_out_a_new_test_begins_and_the_voice_says_so(phrase) -> None:
    async def scenario() -> None:
        call = await in_state("expired")
        old = call.shop.state.case.proposal
        assert await call.say(phrase) == (
            "The last offer ran out, so I am testing again. Ask me in a moment: what now?"
        )
        assert call.shop.state.case.status == "investigating"
        await call.settle()
        new = call.shop.state.case.proposal
        assert call.stub.retests == 1 and new.status == "pending" and new.id != old.id
        assert "a fix. Say apply it." in await call.silence()
        assert "I changed nothing" in await call.say("yes") and not call.applied
        assert SPOKEN_FIX in await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED

    asyncio.run(scenario())


def test_only_problems_that_go_on_for_long_are_worth_a_save_it_now() -> None:
    async def scenario() -> None:
        for faults, step in ((long_storm(), "Say save it."), (storm_faults(), SOON_OVER)):
            call = Call()
            call.shop.advance(5)
            call.shop.break_shop(faults)
            call.shop.advance(20)
            for phrase in ("what now?", "what's happening?", "purple monkey"):
                assert (await call.say(phrase)).endswith(step)

    asyncio.run(scenario())


CRASH = [FaultRequest(kind="crash", target="orders", magnitude=1, duration_s=60)]


def test_with_a_fix_in_place_what_now_and_save_it_both_wait_to_see_if_it_is_fixed() -> None:
    async def scenario() -> None:
        call = await in_state("recovered")
        call.shop.break_shop(CRASH)
        call.shop.advance(8)
        asks = "is it fixed?"
        now, save = await call.say("What now?"), await call.say("Save it")
        assert now.endswith(f"The problems end soon, so ask me then: {asks}")
        assert save == f"The problems end in about fifteen seconds. Ask me then: {asks}"
        call.shop.advance(100)
        assert len(call.stub.telemetry) == 1 and call.stub.retests == 0  # it was good enough
        assert [e.text for e in call.shop.state.events].count(casework.NO_TEST_NEEDED) == 1
        assert not call.shop.state.headline.startswith("The fix")

    asyncio.run(scenario())


def test_after_a_failed_fix_what_now_says_what_save_it_does() -> None:
    async def scenario() -> None:
        for phrase in ("Save it", "next"):
            call = await in_state("not_recovered")
            call.shop.break_shop()
            call.shop.advance(5)
            assert (await call.say("What now?")).endswith(case_words.SAVE_IT_SOON)
            assert "If the shop is still in trouble then" in await call.say(phrase)
            assert (await call.say("What now?")).endswith(f"failing. {SOON_OVER}")  # promised

    asyncio.run(scenario())


def test_a_break_that_fell_out_of_the_events_does_not_bring_the_old_time_back() -> None:
    async def scenario() -> None:
        call = await in_state("recovered")
        assert "It took" in await call.say("is it fixed?")
        call.shop.break_shop()
        call.shop.advance(100)
        for action in ("pause", "resume") * 30:
            call.shop.control(action)
        said = await call.say("is it fixed?")
        assert said == "It recovered after the fix. The shop works normally now."
        assert "It took" not in voice.question_prompt("Did it work?", call.shop.state)

    asyncio.run(scenario())


def test_what_the_greeting_or_an_answer_said_is_not_told_again_as_news() -> None:
    async def scenario() -> None:
        for tell in ("greet", "what now?", "what's happening?"):
            call = await in_state("waiting")
            said = await call.brain.greet(call.session) if tell == "greet" else await call.say(tell)
            assert "I have a tested fix" in said
            assert await call.silence() == ""

    asyncio.run(scenario())


def test_next_after_a_read_back_is_no_yes() -> None:
    async def scenario() -> None:
        for phrase in ("next", "continue", "what now?", "help"):
            call = await in_state("waiting")
            await call.say("apply it")
            await call.say(phrase)
            assert "I changed nothing" in await call.say("yes")
            assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_the_whole_demo_with_five_phrases() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        assert (await call.say("Break it")).startswith(voice.BREAKING)
        call.shop.advance(80)
        assert await call.say("Save it") == case_words.INVESTIGATING
        await call.settle()
        assert SPOKEN_FIX in await call.say("Apply it")
        assert await call.say("Yes") == case_words.APPLIED
        call.shop.advance(35)
        assert (await call.say("Is it fixed?")).startswith("The shop works again. It took ")
        assert await call.say("Break it") == f"{voice.BREAKING} Ask me in a moment: is it fixed?"
        call.shop.advance(20)
        assert (await call.say("Is it fixed?")).startswith("Not now: two in ten")
        call.shop.advance(60)
        assert (await call.say("Is it fixed?")).startswith("This time, up to sixteen percent")
        assert len(call.approvals) == 1

    asyncio.run(scenario())


# ---------- Over the real wire format ----------


def test_the_whole_story_over_the_wire() -> None:
    async def scenario() -> None:
        call = Call()

        async with brain_server(lambda: call.brain, allow_unverified=True) as server:
            session_id = str(uuid.uuid4())
            connection = DirectConnection(server.url, session_id, token="none")
            driver = VoqalizeDriver(connection, session_id=session_id, quiet_for=0.05)
            await driver.open()
            await driver.start_session()
            await driver.user_says("Break it")
            call.shop.advance(80)
            await call.settle()
            assert "started it" in (await driver.user_says("What did you find?")).text

            # Cut off in the middle of the read-back: a yes means nothing.
            await driver.barge_in("Apply it", heard_prefix="The fix, in the simulated")
            assert "I changed nothing" in (await driver.user_says("Yes")).text
            assert call.approvals == []

            assert SPOKEN_FIX in (await driver.user_says("Apply it")).text
            assert (await driver.user_says("Yes, apply it")).text == case_words.APPLIED
            call.shop.advance(30)
            fixed = (await driver.user_says("Is it fixed?")).text
            assert fixed.startswith("The shop works again.")
            assert driver.errors == [] and len(call.approvals) == 1
            await driver.end_session()
            await driver.aclose()

    asyncio.run(scenario())
