"""The voice brain in text, against the real API in this process. No spoken call, no credits."""

import asyncio
import json
import logging
import os
import re
import uuid
from types import SimpleNamespace

import certifi
import httpx
import pytest
from blackbox_stubs import Stub
from voqalize.conformance import DirectConnection, VoqalizeDriver, brain_server

from blackbox import api, voice
from blackbox.commands import parse
from blackbox.llm import LLMError
from blackbox.runtime import Runtime
from blackbox.settings import Settings
from blackbox.speech import for_ear, number_words, numbers_are_from, summary, trusted
from blackbox.voice import BlackboxBrain, ShopApi

PORT = 8124

# ---------- Which command is it? ----------

PHRASES = {
    "break": """break it|Break it!|Brake it.|break the shop|Please break the shop now|okay, break it
        |can you break it?|could you please crash the site|I want you to break something
        |something break the shop|go ahead and break it|just break it yaar|kindly break the shop
        |do one thing, break the website|start the storm|bring it down|take the whole shop down
        |make it crash|again break it|break it once more|cause some chaos|crash karo|tod do""",
    "pause": """pause|stop|Stop it.|please pause the simulation|wait|hold on|one minute
        |just a second|freeze everything|no, stop|stop breaking it""",
    "resume": """resume|continue please|go on|carry on|start|okay start it|unpause|start it again
        |start again|run it|run|continue|next|next please|next step|move on|aage badho""",
    "restart": "restart it|restart the server|reboot the system|restart the payments service",
    "again": "can it break again?|will the shop crash again|does the fix hold|is it safe now",
    "went_wrong": "what went wrong?|what went wrong with the shop",
    "trouble": """it's already broken|this is very bad|the shop is not working|oh no
        |we are losing money|how many orders are failing?""",
    "reset": """reset|reset the shop|start over|start over please|restart the shop
        |begin from the beginning|start from scratch|give me a fresh shop|can you reset it yaar""",
    "status": """what's happening?|What is happening now|is it healthy?|did it break?|is it broken
        |is the shop down|how is the shop doing|what is the status|status|it is working or not
        |is everything fine?|are customers okay
        |what happened to the shop|did you break it?
        |what's wrong with the shop|tell me the status|can you tell me what is happening
        |what is the scene here|kya ho raha hai""",
    "help": "what can you do?|what all can you do|who are you?|how does this work",
    "next": """what now?|now what|and what now|what next|what's next?|help|help me|what can I say?
        |what should I do now|what do I do|I don't understand|I'm lost|how do I break it?
        |what's the next step|ab kya karna hai""",
    "decline": """don't break it|please do not break the shop|Don\u2019t stop|never reset it
        |no need to break it|don't run it on the shop|don't stop looking|no|stop talking
        |don't save it|do not fix it|I don't approve|I do not approve it|mat karo
        |never mind|I don't want you to break it""",
    "break_part": "break payments|crash the database|break only the orders service",
    "investigate": """investigate|please investigate the problem|find the root cause
        |find out why it broke|find out why|can you find out what went wrong|debug it""",
    "findings": """what did you find?|why|why did it break?|why is it down|so why
        |did you find anything?|what is the weakness|is the search done
        |what caused it?|explain it to me|what have you found so far""",
    "evidence": "prove it|what evidence do you have?|how do you know that?|are you sure",
    "suspect": """is it the database?|is it because of the cache|is the database the problem
        |was it payments?|isn't it the database|should we restart the database""",
    "options": """what can we do?|test fixes|test the fixes|which fix is best
        |how can we fix it?|what do you suggest""",
    "repair": """fix it|can you fix it please|apply it|apply the fix|repair the shop
        |do the needful|make it healthy again|bring it back up|okay apply it now
        |yes, apply it now and also restart|Save it.|save|save the shop|please save my shop
        |rescue it|bring it back|bring back the shop|make it work again|make it normal
        |make the website normal again|get it working|can you save it?|recover the shop
        |theek karo|isko theek karo|wapas theek karo|theek kar do|thik kar do yaar|bachao
        |shop ko bacha lo""",
    "as_before": """Make it like previous one.|make it like the previous one|make it like before
        |put it back how it was|make it the way it was before|like before|bring it back to before
        |change it back to what it was|pehle jaisa karo|pehle jaisa kar do""",
    "recovery": "is it fixed?|did it recover?|did it work|has it recovered yet|theek ho gaya kya",
    "risk": """how risky is that fix?|how risky is it|how risky would that be|what does the fix cost
        |what's the downside|what does it cost|is it safe|is it safe to apply it|any risks
        |what is the risk of that""",
    "forecast": """what if you break it?|will it break|will it be okay|how strong is the fix
        |will the next storm hurt|does the fix protect us|is this permanent|what happens next
        |what happens if traffic doubles|does it handle a storm|when will it be back|are we safe""",
    "discover": """Find a hidden weakness.|please find a hidden weakness
        |can you find any weak spots?|find another weakness|find a hidden problem
        |search for a dangerous combination|look for weaknesses in the shop|find a hidden week spot
        |is there a hidden weakness?|search again|okay find a weakness""",
    "harmless": "what does harmless mean?|what do you mean by harmless|how are they harmless",
    "stop_search": """stop looking|Stop the search.|cancel the search please|stop searching
        |stop looking for a weakness""",
    "run_weakness": """Run it on the shop.|okay run it on the shop|run it on my shop please|try it
        |try it on the shop|run them on the shop|run the weakness|run the combination
        |run the problems on the shop|run it on the shop again""",
    None: """break it down for me|give me a break|did the search engine index us
        |if I say break it what happens|why is the cache slow
        |break it tomorrow|coffee break|reset and break it|which service is slowest
        |he said break it|tell me a joke|stop words are common
        |restarting takes how long|to do|let's take a break""",
}
CASES = [
    (phrase.strip(), command)
    for command, phrases in PHRASES.items()
    for phrase in phrases.split("|")
]


@pytest.mark.parametrize(("phrase", "command"), CASES)
def test_commands_are_recognised_and_near_misses_are_not(phrase, command) -> None:
    assert parse(phrase) == command


def test_there_are_enough_phrases_and_silence_is_none() -> None:
    assert len(CASES) >= 60
    assert parse("") is None and parse("...") is None and parse("please") is None


# ---------- Talking to the real API ----------


class StubProvider:
    def __init__(self, say: str = "", focus: list[str] | None = None, error: bool = False) -> None:
        self.data = {"say": say, "focus": focus or []}
        self.error = error
        self.prompts: list[str] = []

    async def complete(self, system: str, prompt: str, schema: dict) -> dict:
        self.prompts.append(prompt)
        if self.error:
            raise LLMError("no")
        return self.data


class Shop:
    """The real API without a port. The clock only moves when a test moves it."""

    def __init__(
        self, provider: StubProvider | None = None, delay_s: float = 0, detective=None
    ) -> None:
        self.runtime = Runtime(detective=detective)
        self.requests: list[tuple[str, str]] = []
        settings = Settings(blackbox_provider="offline", blackbox_port=PORT)
        inner = httpx.ASGITransport(api.create_app(settings, self.runtime))

        async def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append((request.method, request.url.path))
            await asyncio.sleep(delay_s)
            return await inner.handle_async_request(request)

        self.brain = BlackboxBrain(ShopApi(PORT, httpx.MockTransport(handle)), provider)

    def ask(self, *texts: str) -> list[voice.Reply]:
        async def talk() -> list[voice.Reply]:
            replies = [await self.brain.answer(text) for text in texts]
            return [
                await self.brain.look_up(reply.question) if reply.question else reply
                for reply in replies
            ]

        return asyncio.run(talk())


def sentences(text: str) -> int:
    return len(re.findall(r"[.?!](?=\s|$)", text))


def test_break_it_breaks_it_and_says_how() -> None:
    shop = Shop()
    [reply] = shop.ask("Break it")
    assert shop.runtime.state.phase == "faults_active"
    assert reply.say == f"{voice.BREAKING} When customer orders fail, say save it."
    assert reply.focus == ["payments", "redis"]


def test_a_repeated_command_has_one_effect() -> None:
    shop = Shop()
    _, second = shop.ask("break it", "please break the shop")
    assert second.say == f"{voice.ALREADY_BREAKING} When customer orders fail, say save it."
    kinds = [event.kind for event in shop.runtime.state.events]
    assert kinds.count("fault") == 3


def test_controls_reach_the_shop() -> None:
    shop = Shop()
    [reply] = shop.ask("pause")
    assert reply.say.startswith("The shop is paused.") and not shop.runtime.state.running
    shop.ask("resume")
    assert shop.runtime.state.running
    shop.ask("break it", "start over")
    assert shop.runtime.state.phase == "healthy"


@pytest.mark.parametrize("phrase", ["don't break it", "what can you do", "break payments"])
def test_these_answers_do_nothing(phrase) -> None:
    shop = Shop()
    [reply] = shop.ask(phrase)
    assert {method for method, _ in shop.requests} <= {"GET"} and sentences(reply.say) <= 2


def test_status_comes_from_the_current_state() -> None:
    shop = Shop()
    shop.runtime.advance(5)
    assert shop.ask("is it healthy?") == [voice.Reply("The shop is healthy. Say break it.")]
    shop.runtime.break_shop()
    shop.runtime.advance(80)
    [reply] = shop.ask("what's happening?")
    assert reply.say == "The problems are over, but the shop is still stuck. Say save it."
    assert "orders" in reply.focus and sentences(reply.say) == 2
    shop.runtime.control("pause")
    assert shop.ask("status")[0].say.startswith("The shop is paused, and all customer orders")


def test_a_slow_shop_is_not_waited_for_and_nothing_is_claimed() -> None:
    shop = Shop(delay_s=0.6)

    async def talk() -> tuple[voice.Reply, float]:
        loop = asyncio.get_running_loop()
        start = loop.time()
        reply = await shop.brain.answer("break it")
        took = loop.time() - start
        await asyncio.sleep(1)
        return reply, took

    reply, took = asyncio.run(talk())
    assert reply.say == voice.SENT and took < 0.5
    assert shop.runtime.state.phase == "faults_active"  # it still arrived


def test_a_cancelled_turn_does_not_cut_the_command_and_can_be_repeated() -> None:
    shop = Shop(delay_s=0.05)

    async def talk() -> voice.Reply:
        turn = asyncio.create_task(shop.brain.answer("break it"))
        await asyncio.sleep(0.01)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        return await shop.brain.answer("break it")

    reply = asyncio.run(talk())
    assert reply.say.startswith(voice.ALREADY_BREAKING)
    assert [event.kind for event in shop.runtime.state.events].count("fault") == 3


def test_commands_arrive_in_the_order_they_were_said() -> None:
    shop = Shop(delay_s=0.02)

    async def talk() -> None:
        await asyncio.gather(*(shop.brain.answer(text) for text in ("pause", "resume", "pause")))

    asyncio.run(talk())
    assert not shop.runtime.state.running


@pytest.mark.parametrize("phrase", ["break it", "pause", "status", "why is it slow"])
def test_an_unreachable_shop_is_said(phrase) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    brain = BlackboxBrain(ShopApi(PORT, httpx.MockTransport(down)), StubProvider("Fine."))
    assert asyncio.run(brain.answer(phrase)).say == voice.UNREACHABLE


# ---------- Other questions go to a model, and code checks the answer ----------


def test_a_question_gets_the_state_and_only_known_services_are_shown() -> None:
    provider = StubProvider("Orders has a long line of waiting requests.", ["orders", "nonsense"])
    shop = Shop(provider)
    shop.runtime.break_shop()
    shop.runtime.advance(80)
    [reply] = shop.ask("Which part has the longest line?")
    assert reply == voice.Reply("Orders has a long line of waiting requests.", ["orders"])
    prompt = json.loads(provider.prompts[0])
    assert prompt["question"] == "Which part has the longest line?"
    assert prompt["state"]["users"] == shop.runtime.state.users.model_dump()
    assert set(prompt["state"]) == {
        "running", "users", "served_normally", "services", "edges", "events", "investigation",
    }  # fmt: skip
    hidden = [e for e in shop.runtime.state.events if e.kind in ("fault", "fault_end", "planted")]
    assert len(hidden) == 7
    assert not any(event.text in provider.prompts[0] for event in hidden)
    assert {method for method, _ in shop.requests} == {"GET"}


def test_commands_never_reach_the_model() -> None:
    provider = StubProvider("Done.")
    Shop(provider).ask("break it", "pause", "don't break it", "fix it", "status", "help")
    assert provider.prompts == []


@pytest.mark.parametrize(
    ("provider", "start"),
    [
        (None, "I cannot answer that without AI."),
        (StubProvider(error=True), "I have no answer to that"),
        (StubProvider("Exactly 4321 orders were lost."), "I am not sure about that"),
        (StubProvider("I have fixed it."), "I am not sure about that"),
    ],
)
def test_without_a_trusted_answer_the_fixed_status_is_said(provider, start) -> None:
    [reply] = Shop(provider).ask("Which service is slowest?")
    assert reply.say.startswith(start) and reply.say.endswith(" Say break it.")
    assert sentences(reply.say) == 2


def test_a_model_that_hangs_is_not_waited_for(monkeypatch) -> None:
    class Hanging(StubProvider):
        async def complete(self, *_: object) -> dict:
            await asyncio.sleep(60)
            return {}

    monkeypatch.setattr(voice, "ANSWER_WAIT_S", 0.05)
    [reply] = Shop(Hanging()).ask("Which part is slowest?")
    assert reply.say.startswith("I have no answer to that")


@pytest.fixture(scope="module")
def down():
    """A partly working shop with fixed numbers, whatever the simulator is tuned to."""
    runtime = Runtime()
    runtime.break_shop()
    state = runtime.advance(80)
    users = state.users.model_copy(
        update={"ok_rps": 156.0, "failed_rps": 644.0, "failed_rate": 0.805, "latency_ms": 2412.0}
    )
    services = [
        s.model_copy(update={"queue": 3987.4, "latency_ms": 2391.9, "error_rate": 0.27})
        if s.name == "orders"
        else s
        for s in state.services
    ]
    return state.model_copy(update={"users": users, "services": services})


@pytest.mark.parametrize(
    "say",
    [
        "Eight in ten orders fail.",
        "80 percent of orders are failing.",
        "Eight in ten customer orders fail.",
        "About 640 orders fail every second.",
        "Six hundred and forty-four orders fail every second.",
        "Customers wait 2.4 seconds.",
        "Customers wait about two point four seconds.",
        "Orders has about 4,000 requests waiting in line.",
        "Orders is full, and that is the one to watch.",
        "The shop is not healthy.",
        "Payments is healthy, but orders is overloaded.",
        "Only 156 of 800 orders get through.",
    ],
)
def test_true_answers_are_trusted(down, say) -> None:
    assert trusted(say, down) == say


@pytest.mark.parametrize(
    "say",
    [
        "Six in ten orders fail.",
        "95 percent of orders are failing.",
        "About 700 orders fail every second.",
        "Customers wait 9 seconds.",
        "Customers wait 4,000 milliseconds.",
        "Payments has 4,000 requests waiting.",
        "Half of all orders fail.",
        "Orders are twice as slow.",
        "Six services are down.",
        "Three hundred orders are lost.",
        "The shop is healthy.",
        "Everything is working normally.",
        "The faults are over, so the shop has recovered.",
        "I'll restart the orders service.",
        "I have now cleared the line.",
        "",
        "word " * 100,
    ],
)
def test_false_answers_are_not(down, say) -> None:
    assert trusted(say, down) is None


def test_a_long_answer_is_cut_to_two_sentences(down) -> None:
    assert trusted("Orders is full. It is slow. More words.", down) == "Orders is full. It is slow."


def test_every_fixed_sentence_is_short_and_backed_by_the_state() -> None:
    runtime = Runtime()
    for step in range(60):
        if step == 5:
            runtime.break_shop()
        state = runtime.advance(2)
        said = summary(state)
        assert sentences(said) == 2 and numbers_are_from(state, said), said
    for fixed in (voice.NO_RESTART, voice.HELP, voice.DECLINED, *voice.CONTROL_SAY.values()):
        assert sentences(fixed) <= 2


def test_numbers_are_written_for_the_ear() -> None:
    assert for_ear("9 in 10 fail") == "Nine in ten fail."
    assert for_ear("About 2,236 orders wait 2.4 seconds, 80% fail!") == (
        "About two thousand two hundred and thirty-six orders wait two point four seconds, "
        "eighty percent fail!"
    )
    assert for_ear("It takes 100 ms, 5") == "It takes one hundred milliseconds, five."
    assert [number_words(n) for n in (0, 40, 101, 4000, 1005)] == [
        "zero", "forty", "one hundred and one", "four thousand", "one thousand and five",
    ]  # fmt: skip


# ---------- Over the real wire format, with the SDK's own driver ----------


def test_a_conversation_over_the_wire() -> None:
    shop = Shop(StubProvider("Orders is overloaded.", ["orders"]), detective=Stub().detective)

    async def call() -> tuple[list, list]:
        session_id = str(uuid.uuid4())
        async with brain_server(lambda: shop.brain, allow_unverified=True) as server:
            connection = DirectConnection(server.url, session_id, token="none")
            driver = VoqalizeDriver(connection, session_id=session_id, quiet_for=0.05)
            await driver.open()
            turns = [await driver.start_session()]
            turns.append(await driver.user_says("Is it healthy?"))
            await driver.barge_in("Break it", wait_for_speech=False, speak_delay=0.05)
            turns.append(await driver.user_says("Break it now"))
            shop.runtime.advance(80)
            turns.append(await driver.user_says("Did it break?"))
            turns.append(await driver.user_says("Which part is the slowest?"))
            turns.append(await driver.user_says("Okay, fix it"))
            turns.append(await driver.user_says("Start over"))
            await driver.end_session()
            commands = list(driver.ui_commands)
            assert driver.errors == []
            await driver.aclose()
            return turns, commands

    turns, commands = asyncio.run(call())
    assert all(turn.completed and sentences(turn.text) <= 2 for turn in turns)
    said = [turn.text for turn in turns]
    assert said[0] == "This is Blackbox, a pretend shop that you can break. Say break it."
    assert said[2].startswith(voice.ALREADY_BREAKING)
    assert "still stuck" in said[3] and said[4].endswith("Orders is overloaded.")
    assert said[4].startswith(voice.LET_ME_CHECK)
    assert said[5].startswith("The fix, in the simulated shop: ") and "a fresh shop" in said[6]
    assert not any(re.search(r"\d", text) for text in said)
    assert {"command": "focus", "payload": {"services": ["payments", "redis"]}} in commands
    assert {"command": "focus", "payload": {"services": ["orders"]}} in commands
    assert {command["command"] for command in commands} == {"focus"}
    assert shop.runtime.state.phase == "healthy"


# ---------- Starting it ----------

VALUES = {"voqalize_agent_id": "a", "voqalize_secret_key": "sk_x", "voqalize_cortex_url": "w"}


def test_status_names_the_missing_variable_and_main_exits(monkeypatch) -> None:
    assert voice.voice_status(Settings(**VALUES)).configured
    for name in VALUES:
        status = voice.voice_status(Settings(**(VALUES | {name: ""})))
        assert not status.configured and name.upper() in status.reason
    monkeypatch.setattr(voice, "get_settings", Settings)
    with pytest.raises(SystemExit, match="not configured"):
        voice.main()


def test_serve_gets_the_documented_arguments_and_no_key_is_logged(monkeypatch, caplog) -> None:
    made = []

    async def fake_serve(factory, **options):
        made.append((factory(), options))

    monkeypatch.setattr(voice, "serve", fake_serve)
    monkeypatch.setattr(voice, "make_provider", lambda settings: None)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(voice.run(Settings(**VALUES)))
    [(brain, options)] = made
    assert isinstance(brain, BlackboxBrain)
    assert options == {"version": "0.1.0", "cortex_url": "w", "api_key": "sk_x"}
    assert "sk_x" not in caplog.text


def test_the_ca_file_is_set_only_when_python_has_none(monkeypatch) -> None:
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.setenv(name, "")  # so that a value set by the code is undone too
        monkeypatch.delenv(name)
    paths = SimpleNamespace(cafile="/etc/ssl/cert.pem", capath=None)
    monkeypatch.setattr(voice.ssl, "get_default_verify_paths", lambda: paths)
    voice.ensure_ca_file()
    assert "SSL_CERT_FILE" not in os.environ

    seen = []

    async def fake_run(settings):
        seen.append(os.environ["SSL_CERT_FILE"])

    paths.cafile = None
    monkeypatch.setattr(voice, "get_settings", lambda: Settings(**VALUES))
    monkeypatch.setattr(voice, "run", fake_run)
    voice.main()
    assert seen == [certifi.where()]
    monkeypatch.setenv("SSL_CERT_FILE", "/my/company/ca")
    voice.ensure_ca_file()
    assert os.environ["SSL_CERT_FILE"] == "/my/company/ca"
