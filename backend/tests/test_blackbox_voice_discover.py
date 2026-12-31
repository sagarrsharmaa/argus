"""The search for a hidden weakness, by voice. In text, through the real API in this process."""

import asyncio
import re

import pytest
from test_blackbox_approval import SPOKEN_FIX, STEPS, Call, in_state
from test_blackbox_discover import Rules, result

from blackbox import case_words, catalog, discover, voice
from blackbox.commands import approval
from blackbox.live import storm_faults
from blackbox.schemas import Discovery, FaultRequest, Weakness

FAULTS = [
    FaultRequest(kind="traffic", target="users", magnitude=1.3, duration_s=60),
    FaultRequest(kind="latency", target="redis", magnitude=100, duration_s=60),
    FaultRequest(kind="packet_loss", target="payments", magnitude=0.05, duration_s=60),
]
WEAKNESS = Weakness(
    faults=FAULTS,
    parts=[catalog.fault_started(fault) for fault in FAULTS],
    text="In the longest test, 99% of orders failed. The shop was still down 2 minutes after the "
    "problems had ended.",
    failed_pct=99,
    still_down_at=0.8,
    variations_down=8,
    variations=8,
    checked="confirmed",
    others=90,
    ran=False,
)
FOUND = (
    "More customers, slower answers at Cache and lost messages at Payments are harmless alone, "
    "but together they keep the shop down. Say run it on the shop."
)


def show(call: Call, status: str, text: str = "", tested: int = 3974, **more) -> None:
    """Puts a search in this state, as the engine would leave it."""
    search = call.shop._search
    search.discovery = Discovery(
        **{"id": 1, "status": status, "tested": tested, "total": 3974, "text": text}
        | {"also_known": True, "result": WEAKNESS if status == "found" else None}
        | more
    )
    call.shop._tell("discover", text)
    call.shop._publish()


def running(call: Call) -> list[tuple[str, str]]:
    return [(fault.kind, fault.target) for fault in call.shop.state.active_faults]


FOUND_FAULTS = [(fault.kind, fault.target) for fault in FAULTS]
STORM_FAULTS = [(fault.kind, fault.target) for fault in storm_faults()]


def test_it_starts_tells_how_far_it_is_and_stops() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        workers = Rules(lambda parts: result(), held=True)
        call.shop._search._make_workers = lambda: workers
        assert "not looking" in await call.say("stop looking")
        assert await call.say("find a hidden weakness") == case_words.SEARCH_STARTED
        assert call.shop.state.discovery.status == "searching"
        assert await call.say("what did you find?") == case_words.SEARCH_STARTED
        assert await call.say("find a hidden weakness") == case_words.SEARCH_STARTED
        assert call.shop.state.discovery.id == 1  # still the first one
        assert "hidden weakness" in await call.say("what now?")
        assert await call.say("run it on the shop") == case_words.SEARCH_STARTED
        assert (await call.say("stop looking")).startswith("I stopped looking.")
        assert call.shop.state.discovery.status == "stopped" and not running(call)
        await asyncio.sleep(0)

    asyncio.run(scenario())


@pytest.mark.parametrize("phrase", ["stop", "Stop it.", "no, stop", "please stop now"])
def test_a_bare_stop_ends_a_search_and_otherwise_pauses(phrase) -> None:
    async def scenario() -> None:
        for other in ("pause", "stop the shop"):  # these name the shop's clock
            call = Call()
            call.shop.advance(5)
            workers = Rules(lambda parts: result(), held=True)
            call.shop._search._make_workers = lambda workers=workers: workers
            await call.say("find a hidden weakness")
            assert await call.say(phrase) == "I stopped looking. Say break it."
            assert call.shop.state.discovery.status == "stopped" and call.shop.state.running
            assert (await call.say(phrase)).startswith("The shop is paused.")
            assert not call.shop.state.running

            await call.say("go on")
            await call.say("find a hidden weakness")
            assert (await call.say(other)).startswith("The shop is paused.")
            assert case_words.searching(call.shop.state) and not call.shop.state.running
            call.shop.stop()
            await asyncio.sleep(0)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "text", "more", "expected"),
    [
        (
            "searching",
            "",
            {"tested": 1240},
            "I have done thirty-one percent of my tests. Ask me in a moment: what did you find?",
        ),
        (
            "checking",
            "",
            {},
            "I am testing the worst ones again. Ask me in a moment: what did you find?",
        ),
        ("found", "", {}, FOUND),
        (
            "found",
            "",
            {"tested": 2900},
            "I had time for only two thousand nine hundred of three thousand nine hundred and "
            f"seventy-four tests: {FOUND[0].lower()}{FOUND[1:]}",
        ),
        (
            "none",
            "Tested 3,974 combinations. None of them kept the shop down. 5 still hurt customers "
            "for a while. In the worst one, 42% of orders failed.",
            {},
            "Tested three thousand nine hundred and seventy-four combinations: none of them kept "
            "the shop down, but five still hurt customers for a while. Say break it.",
        ),
        (
            "none",
            "Time ran out after 2,900 of 3,974 combinations. None of them kept the shop down so "
            "far.",
            {"tested": 2900},
            "Time ran out after two thousand nine hundred of three thousand nine hundred and "
            "seventy-four combinations: none of them kept the shop down so far. Say break it.",
        ),
        (
            "none",
            "Tested 3,974 combinations. 12 new ones kept the shop down, but there was only time "
            "to check 5 of them, and none passed. 2 of the 31 problems on the list were not "
            "combined, because each does harm alone when it is a bit stronger.",
            {},
            "Tested three thousand nine hundred and seventy-four combinations: twelve new ones "
            "kept the shop down, but there was only time to check five of them, and none passed. "
            "Say break it.",
        ),
        ("stopped", discover.STOPPED, {}, "The search was stopped. Say find a hidden weakness."),
        (
            "stopped",
            discover.SHOP_CHANGED,
            {},
            "The search stopped because the shop changed. Say find a hidden weakness.",
        ),
        (
            "failed",
            discover.FAILED,
            {},
            "The search stopped with an error. Say find a hidden weakness.",
        ),
    ],
)
def test_what_did_you_find(status, text, more, expected) -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        show(call, status, text, **more)
        assert await call.say("What did you find?") == expected
        for phrase in ("what now?", "next", "help", "yes", "what's happening?"):
            said = await call.say(phrase)
            assert len(re.findall(r"[.?!](?=\s|$)", said)) <= 2, said
            assert STEPS.search(said) or said.endswith(
                ("what did you find?", "say run it on the shop.")
            )
        assert running(call) == [] and call.approvals == []  # only named, never done

    asyncio.run(scenario())


def test_strengths_and_the_meaning_of_harmless_are_exact() -> None:
    small = FAULTS[2].model_copy(update={"magnitude": 0.025})
    assert catalog.fault_started(small) == "Payments loses calls: 2.5% never get an answer."
    assert catalog.fault_started(FAULTS[2]) == "Payments loses calls: 5% never get an answer."
    assert re.findall(r"\d[\d.]*", case_words.HARMLESS) == [f"{discover.MARGIN:g}"]  # one rule
    said = asyncio.run(Call().say("What does harmless mean?"))
    assert said == (
        "Each problem alone does no harm, even at one point five times its strength. "
        "If I show three together, the same is true for each pair."
    )


def test_two_problems_are_told_and_run_like_three() -> None:
    async def scenario() -> None:
        faults = [
            FaultRequest(kind="latency", target="redis", magnitude=100, duration_s=60),
            FaultRequest(kind="packet_loss", target="postgres", magnitude=0.05, duration_s=60),
        ]
        two = WEAKNESS.model_copy(
            update={"faults": faults, "parts": [catalog.fault_started(fault) for fault in faults]}
        )
        call = Call()
        call.shop.advance(5)
        show(call, "found", result=two)
        found = [(fault.kind, fault.target) for fault in faults]
        assert await call.say("what did you find?") == (
            "Slower answers at Cache and lost messages at Database are harmless alone, but "
            "together they keep the shop down. Say run it on the shop."
        )
        assert (await call.say("run it on the shop")).startswith(voice.BREAKING)
        assert running(call) == found
        call.shop.advance(61)
        assert (await call.say("break it again")).startswith(voice.BREAKING)
        assert running(call) == found

    asyncio.run(scenario())


def test_run_it_and_break_it_again_use_exactly_what_was_found() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        assert await call.say("run it on the shop") == case_words.NOTHING_TO_RUN
        show(call, "found")
        assert "I found a hidden weakness: say run it on the shop." in await call.say("next")
        assert (await call.say("prove it")).startswith("In the longest test, ninety-nine percent")
        assert running(call) == []

        assert (await call.say("run it on the shop")).startswith(voice.BREAKING)
        assert running(call) == FOUND_FAULTS and call.shop.state.discovery.result.ran
        assert (await call.say("try it")).startswith(voice.ALREADY_BREAKING)
        call.shop.advance(80)
        await call.settle()
        assert (await call.say("run it on the shop")).startswith(voice.NOT_HEALTHY)
        assert (await call.say("find a hidden weakness")).startswith(voice.NOT_HEALTHY)
        assert "Three small problems started it." in await call.say("what did you find?")
        assert SPOKEN_FIX in await call.say("apply it")
        assert await call.say("yes") == case_words.APPLIED
        call.shop.advance(35)
        assert (await call.say("what now?")).endswith("Say break it again to try the fix.")

        # A newer search does not change what "again" means.
        show(call, "none", "Tested 3,974 combinations. None of them kept the shop down.")
        assert (await call.say("what did you find?")).startswith("Tested three thousand")
        assert (await call.say("break it again")).startswith(voice.BREAKING)
        assert running(call) == FOUND_FAULTS

        call.shop.advance(100)
        await call.say("break it")
        assert running(call) == STORM_FAULTS
        call.shop.advance(100)
        await call.say("break it again")
        assert running(call) == STORM_FAULTS

    asyncio.run(scenario())


def test_after_a_run_from_the_screen_or_a_reset_again_is_right_too() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        show(call, "found")
        call.shop.break_shop(FAULTS)  # the button
        call.shop.advance(61)
        await call.say("break it again")
        assert running(call) == FOUND_FAULTS
        await call.say("start over")
        await call.say("break it again")
        assert running(call) == STORM_FAULTS

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "phrase",
    ["find a hidden weakness", "stop looking", "run it on the shop", "try it", "what did you find"],
)
def test_no_discover_phrase_is_a_yes_and_each_ends_the_offer(phrase) -> None:
    async def scenario() -> None:
        assert approval(phrase) is None
        call = await in_state("waiting")
        show(call, "found")
        assert SPOKEN_FIX in await call.say("apply it")
        await call.say(phrase)
        assert running(call) == [] and not call.applied  # a broken shop is not broken further
        assert "I changed nothing" in await call.say("yes")
        assert call.approvals == [] and not call.applied

    asyncio.run(scenario())


def test_our_words_contain_no_yes_and_claim_no_more_than_was_tested() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        said = [case_words.SEARCH_STARTED, case_words.NOTHING_TO_RUN]
        for status in ("searching", "checking", "found", "stopped", "failed"):
            show(call, status)
            said += [await call.say(p) for p in ("what did you find?", "next", "yes", "why")]
        for text in said:
            assert not re.search(r"\b(?:AI|intelligent|smart|safe|all weaknesses)\b", text), text
            words = [word.strip(".,:;?!") for word in text.split()]
            for i in range(len(words)):
                for j in range(i + 1, min(i + 6, len(words)) + 1):
                    assert approval(" ".join(words[i:j])) != "yes", text

    asyncio.run(scenario())


def test_the_model_never_learns_what_the_search_has_found() -> None:
    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        before = voice.question_prompt("Why?", call.shop.state)
        show(call, "found", "Slower Cache and lost calls to Payments.")
        state = call.shop.state
        assert voice.without_faults(state).discovery is None
        assert voice.question_prompt("Why?", state) == before

    asyncio.run(scenario())


def test_the_whole_way_by_voice_with_the_real_engine(monkeypatch) -> None:
    """Real copies of the shop in real processes. Only the list of problems is shorter."""
    kinds = ("traffic", "latency", "packet_loss")
    targets = {"traffic": ["users"], "latency": ["orders", "redis"], "packet_loss": ["postgres"]}
    real = catalog.targets

    async def scenario() -> None:
        call = Call()
        call.shop.advance(5)
        with monkeypatch.context() as patched:
            patched.setattr(discover, "LADDER", {kind: discover.LADDER[kind] for kind in kinds})
            patched.setattr(discover.catalog, "targets", lambda kind, config: targets[kind])
            assert await call.say("Find a hidden weakness") == case_words.SEARCH_STARTED
            async with asyncio.timeout(100):
                while case_words.searching(call.shop.state):
                    await asyncio.sleep(0.02)
        assert catalog.targets is real
        found = await call.say("What did you find?")
        assert "harmless alone" in found and found.endswith("Say run it on the shop.")
        assert (await call.say("Run it on the shop")).startswith(voice.BREAKING)
        assert len(running(call)) in (2, 3)
        call.shop.advance(80)
        assert not call.shop.state.served_normally  # it does stay down
        call.shop.stop()

    asyncio.run(scenario())
