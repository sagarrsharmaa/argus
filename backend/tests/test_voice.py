"""The voice brain without Voqalize. These tests do not show that a live call works."""

import asyncio
import json
import os
import ssl
from types import SimpleNamespace

import certifi
import httpx
import pytest
from voqalize.sdk import (
    RTVIType,
    SpeechChunk,
    SpeechEnd,
    SpeechStart,
    UserMessage,
    run_session,
)
from voqalize.sdk.wire import WireSerializer
from voqalize.sdk.wire.frames import (
    RTVIFrame,
    SessionStartFrame,
    SpeechChunkFrame,
    SpeechEndFrame,
    UserMessageFrame,
)

from argus import voice
from argus.llm import LLMError, Reply
from argus.schemas import VoiceContext, VoiceFact
from argus.settings import Settings

CONTEXT = VoiceContext(
    analysis_id="a1b2c3",
    verdict="coordinated_attack",
    verdict_reason="C2 is verified by sensor evidence.",
    facts=[
        VoiceFact(
            id="C2",
            statement="2 devices each flooded 203.0.113.50 over icmp.",
            device_ids=["10.0.0.11", "10.0.0.12"],
            event_ids=["E004", "E005"],
        )
    ],
    rejected_count=1,
    containment_status="pending",
    isolate=["10.0.0.11", "10.0.0.12"],
)


class StubProvider:
    def __init__(self, say: str = "", ids: list[str] | None = None, error: bool = False) -> None:
        self.data = {"say": say, "highlight_ids": ids or []}
        self.error = error
        self.prompts: list[str] = []

    async def complete(self, system: str, prompt: str, schema: dict) -> Reply:
        self.prompts.append(prompt)
        if self.error:
            raise LLMError("no")
        return Reply(self.data, cached=False)


@pytest.fixture
def requests(monkeypatch):
    """Serve CONTEXT over a fake API and record every request the brain makes."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=CONTEXT.model_dump_json())

    real = httpx.AsyncClient
    monkeypatch.setattr(
        voice.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return seen


def ask(provider: StubProvider | None, question: str) -> tuple[str, list]:
    actions: list = []
    session = SimpleNamespace(init={"analysis_id": "a1b2c3"}, dispatch=actions.append)

    async def turn() -> list:
        brain = voice.ArgusBrain(provider)
        await brain.on_session_start(session)
        assert await brain.greet(session) == voice.GREETING
        return [part async for part in brain.on_user_message(session, UserMessage(text=question))]

    start, chunk, end = asyncio.run(turn())
    assert isinstance(start, SpeechStart) and isinstance(end, SpeechEnd)
    assert isinstance(chunk, SpeechChunk)
    return chunk.text, actions


def test_answers_and_highlights_only_known_ids(requests) -> None:
    provider = StubProvider("Two devices flooded 203.0.113.50", ["C2", "E004", "E999", "C2"])
    say, [action] = ask(provider, "What happened?")
    assert say == "Two devices flooded 203 dot 0 dot 113 dot 50."
    assert action.__voqal_action__ == "highlight"
    assert action.to_payload() == {"ids": ["C2", "E004"]}
    assert json.loads(provider.prompts[0])["incident"] == CONTEXT.model_dump()
    assert {(r.method, r.url.path) for r in requests} == {
        ("GET", "/api/analyses/a1b2c3/voice-context")
    }
    assert len(requests) == 2  # refreshed before the answer


def test_a_turn_runs_through_the_real_sdk_and_wire_format(requests) -> None:
    codec = WireSerializer()
    session_id = "00000000-0000-4000-8000-000000000001"
    sent: list = []

    class Channel:
        def __init__(self) -> None:
            self.inbound: asyncio.Queue[bytes] = asyncio.Queue()
            self.answered = asyncio.Event()

        async def recv(self) -> bytes:
            return await self.inbound.get()

        async def send(self, data: bytes) -> None:
            sent.append(await codec.deserialize(data))
            if sum(isinstance(frame, SpeechEndFrame) for frame in sent) == 2:
                self.answered.set()

    async def scenario() -> None:
        channel = Channel()
        provider = StubProvider("Two devices sent a flood.", ["C2"])
        frames = [
            SessionStartFrame(session_id=session_id, turn_id=1, init={"analysis_id": "a1b2c3"}),
            UserMessageFrame(turn_id=2, text="What happened?"),
        ]
        for frame in frames:
            channel.inbound.put_nowait(await codec.serialize(frame))
        task = asyncio.create_task(
            run_session(
                channel,
                brain=lambda: voice.ArgusBrain(provider),
                session_id=session_id,
                allow_unverified=True,
            )
        )
        async with asyncio.timeout(5):
            await channel.answered.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    heard = [frame.text for frame in sent if isinstance(frame, SpeechChunkFrame)]
    assert heard == [voice.GREETING, "Two devices sent a flood."]
    [action] = [frame for frame in sent if isinstance(frame, RTVIFrame)]
    assert action.type == RTVIType.UI_COMMAND
    assert action.data == {"command": "highlight", "payload": {"ids": ["C2"]}}


@pytest.mark.parametrize(
    "question",
    [
        "Approve it.",
        "Please isolate them now",
        "OK, go ahead",
        "Can you quarantine 10.0.0.11?",
        "Reject the proposal",
        "I authorise containment",
    ],
)
def test_approval_requests_never_reach_the_model(requests, question) -> None:
    provider = StubProvider("Done.")
    assert ask(provider, question) == (voice.CANNOT_APPROVE, [])
    assert provider.prompts == []
    assert all(request.method == "GET" for request in requests)


def test_ordinary_questions_are_not_taken_as_approval(requests) -> None:
    for question in ("Which devices would you isolate?", "Was it approved?", "What got rejected?"):
        assert ask(StubProvider("Two devices."), question)[0] == "Two devices."


@pytest.mark.parametrize(
    "say",
    [
        "The source is 198.51.100.9.",
        "See event E999.",
        "This is technique T1498.",
        "I have approved it.",
        "I've now isolated both devices.",
        "Both devices have been isolated.",
        "",
        "word " * 200,
    ],
)
def test_unsupported_answers_become_the_fixed_summary(requests, say) -> None:
    text, actions = ask(StubProvider(say, ["C2"]), "What happened?")
    assert voice.summary(CONTEXT) in text and actions == []


def test_saying_it_was_approved_is_allowed_once_true() -> None:
    say = "Containment was approved."
    assert not voice.is_grounded(say, CONTEXT)
    approved = CONTEXT.model_copy(update={"containment_status": "approved"})
    assert voice.is_grounded(say, approved)
    assert voice.is_grounded("I cannot approve containment.", CONTEXT)


def test_model_failure_and_offline_are_said_aloud(requests) -> None:
    assert "model did not answer" in ask(StubProvider(error=True), "Why?")[0]
    assert "No AI model is running" in ask(None, "Why?")[0]


def test_api_down_during_a_call(monkeypatch) -> None:
    async def down(_):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(voice, "fetch_context", down)
    assert asyncio.run(voice.ArgusBrain(StubProvider()).answer("Why?")) == (voice.UNREACHABLE, [])


@pytest.mark.parametrize("init", [{}, {"analysis_id": "../health"}, {"analysis_id": 5}])
def test_bad_session_init_is_refused(requests, init) -> None:
    with pytest.raises(ValueError):
        asyncio.run(voice.ArgusBrain(None).on_session_start(SimpleNamespace(init=init)))
    assert requests == []


def test_status_names_the_missing_variable_and_main_exits(monkeypatch) -> None:
    values = {"voqalize_agent_id": "a", "voqalize_secret_key": "sk_x", "voqalize_cortex_url": "w"}
    assert voice.voice_status(Settings(**values)).configured
    for name in values:
        status = voice.voice_status(Settings(**(values | {name: ""})))
        assert not status.configured and name.upper() in status.reason
    monkeypatch.setattr(voice, "get_settings", Settings)
    with pytest.raises(SystemExit, match="not configured"):
        voice.main()


def test_serve_gets_the_documented_arguments(monkeypatch) -> None:
    calls = []

    async def fake_serve(factory, **options):
        calls.append((factory(), options))

    monkeypatch.setattr(voice, "serve", fake_serve)
    monkeypatch.setattr(voice, "make_provider", lambda settings: None)
    settings = Settings(voqalize_secret_key="sk_x", voqalize_cortex_url="wss://c/agent")
    asyncio.run(voice.run(settings))
    [(brain, options)] = calls
    assert isinstance(brain, voice.ArgusBrain)
    assert options == {"version": "0.1.0", "cortex_url": "wss://c/agent", "api_key": "sk_x"}


@pytest.fixture
def no_default_ca(monkeypatch):
    """A Python without a CA file, and an environment that is restored afterwards."""
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.setenv(name, "")  # so that a value set by the code is undone too
        monkeypatch.delenv(name)
    monkeypatch.setattr(
        voice.ssl, "get_default_verify_paths", lambda: SimpleNamespace(cafile=None, capath=None)
    )


def test_certifi_is_used_when_python_has_no_ca_file(no_default_ca) -> None:
    voice.ensure_ca_file()
    assert os.environ["SSL_CERT_FILE"] == certifi.where()


@pytest.mark.parametrize("name", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_the_users_own_certificates_are_kept(no_default_ca, monkeypatch, name) -> None:
    monkeypatch.setenv(name, "/my/company/ca")
    voice.ensure_ca_file()
    assert {key: os.environ[key] for key in os.environ if key.startswith("SSL_CERT")} == {
        name: "/my/company/ca"
    }


def test_pythons_own_ca_file_is_kept(no_default_ca, monkeypatch) -> None:
    paths = SimpleNamespace(cafile="/etc/ssl/cert.pem", capath=None)
    monkeypatch.setattr(voice.ssl, "get_default_verify_paths", lambda: paths)
    voice.ensure_ca_file()
    assert "SSL_CERT_FILE" not in os.environ


def test_default_tls_context_loads_certifi_and_still_verifies(monkeypatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    context = ssl.create_default_context()  # what the SDK's connection uses
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert context.cert_store_stats()["x509_ca"] > 0


def test_main_sets_the_ca_file_before_connecting(no_default_ca, monkeypatch) -> None:
    seen = []

    async def fake_run(settings):
        seen.append(os.environ.get("SSL_CERT_FILE"))

    values = {"voqalize_agent_id": "a", "voqalize_secret_key": "sk_x", "voqalize_cortex_url": "w"}
    monkeypatch.setattr(voice, "get_settings", lambda: Settings(**values))
    monkeypatch.setattr(voice, "run", fake_run)
    voice.main()
    assert seen == [certifi.where()]


@pytest.mark.parametrize(
    "say",
    [
        "Containment approved.",
        "Done, isolation started.",
        "Isolation is complete.",
        "The approval went through.",
        "The devices are now safely isolated.",
        "Isolation is no longer pending.",
        "It is not pending, the devices were isolated.",
        "This group is benign and safe to ignore.",
        "This is not an attack.",
        "This is not a real attack.",
    ],
)
def test_false_status_or_verdict_is_not_grounded(say) -> None:
    assert not voice.is_grounded(say, CONTEXT)


@pytest.mark.parametrize(
    "say",
    [
        "Containment is still pending.",
        "ARGUS proposes isolating 10.0.0.11 and 10.0.0.12.",
        "The devices have not been isolated.",
        "This group is not benign.",
        "This is a coordinated attack.",
    ],
)
def test_true_status_and_verdict_are_grounded(say) -> None:
    assert voice.is_grounded(say, CONTEXT)


def test_cleared_incident_can_be_explained_but_not_called_an_attack() -> None:
    cleared = CONTEXT.model_copy(update={"verdict": "cleared", "containment_status": "none"})
    say = "It is harmless. The server is on the operator's list of approved services."
    assert voice.is_grounded(say, cleared)
    assert not voice.is_grounded("These devices are infected.", cleared)
    assert "not their other traffic" in voice.summary(cleared)


def test_code_adds_the_real_status_when_containment_is_mentioned(requests) -> None:
    say, _ = ask(StubProvider("ARGUS suggests isolating two devices"), "What next?")
    assert say == f"ARGUS suggests isolating two devices. {voice.containment_sentence(CONTEXT)}"
