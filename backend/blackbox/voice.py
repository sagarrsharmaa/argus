"""The voice brain for Voqalize: it hears a sentence, uses the local API and says what happened.

Fixed patterns decide what is a command, never a model. A model only answers other questions, from
the current state, and code checks its answer. Approving a fix in a spoken call has NOT been tested.

A fix is applied only like this: "apply it" reads the exact fix back; the person hears it to the
end; the very next thing they say, within 30 seconds, is one of the few sentences that `approval`
knows as a yes. Everything else changes nothing, and the API checks the proposal once more.

Run: uv run python -m blackbox.voice
"""

import asyncio
import json
import logging
import os
import ssl
import sys
import time
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

import certifi
import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from voqalize.sdk import (
    Action,
    Brain,
    Finalize,
    RequestRejected,
    Session,
    Speech,
    SpeechChunk,
    SpeechEnd,
    SpeechStart,
    UserIdle,
    UserMessage,
    serve,
)
from voqalize.sdk.wire import AckConfig, Config, IdleConfig

from blackbox import case_words
from blackbox.case import Case, Proposal
from blackbox.catalog import label
from blackbox.commands import approval, is_bare_stop, is_question, is_repeat, parse, suspect_in
from blackbox.llm import LLMError, Provider, make_provider
from blackbox.schemas import ActiveFault, FaultRequest, State, VoiceStatus, Weakness
from blackbox.settings import Settings, get_settings
from blackbox.speech import for_ear, summary, trusted, unhealthy

VERSION = "0.1.0"
MAX_QUESTION_CHARS = 1000
ACTION_WAIT_S = 0.25  # the local API answers in a few milliseconds; never wait longer to speak
ANSWER_WAIT_S = 8.0
YES_WITHIN_S = 30.0  # after the fix was read back to the end
SETTLE_S = 1.0  # "yes, but wait": a newer turn or a cancel within this time stops the yes
# Voqalize never calls on_user_idle unless it is told a time. It is short, because a result should
# arrive soon, and nobody is interrupted while they think about a fix: see `_still_asking`.
IDLE_MS = 4000
GREET_WAIT_S = 1.0
TELL_TRIES = 3  # how often a noise may stop the same news; after that it is told on request only

log = logging.getLogger(__name__)

HELP = "You break a pretend shop, I find a fix, and you decide."
LET_ME_CHECK = "Let me check."
DECLINED = "Okay. I changed nothing."
ONLY_WHOLE_SHOP = "I can only break the whole shop. Say break it."
NO_RESTART = "I cannot restart a server. For a fresh shop, say start over."
UNREACHABLE = "I cannot reach the shop. Please check that Blackbox is running."
SENT = "I have asked the shop, but it has not answered yet. Ask me in a moment: what now?"
BREAKING = "I am breaking the shop now."
ALREADY_BREAKING = "The shop is already being broken."
NOT_HEALTHY = "The shop must be healthy first."
CONCLUDED = ("recovered", "not_recovered")
CONTROL_SAY = {
    "pause": "The shop is paused. Say go on.",
    "reset": "Here is a fresh shop. Say break it.",
}

SYSTEM = """You are the voice of BLACKBOX. The operator watches a simulated online shop that they \
can break on purpose. Answer the question using only the state JSON in the message. If the answer \
is not there, say that you do not know.
You can do nothing yourself. Never say that you did, are doing or will do something.
Your answer is read aloud: lead with the answer, at most two short sentences and about 20 words in \
total, one idea in each, in everyday words for a person who is not technical. \
No lists, markdown or symbols.
Call the services by the labels in "names". Say "customer orders" for purchases, \
because "Orders" alone is a service.
Use few numbers. Copy each one from the state or round it, in digits and with its unit. Never \
calculate, compare or estimate a number. A rate of 0.8 is 80 percent.
"investigation" holds what tests have shown. Say that something is the cause only if it is listed \
under "proven" there. If there is no investigation, the cause is not known yet.
"users" is what happens right now, and it counts more than an earlier recovery. "served_normally" \
tells whether customers are served as usual. Describe only the present and the past: never say \
what will or may happen, or how strong or safe a fix is.
Put the names of the services you talk about in "focus", so that the screen shows them."""


class SpokenReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    say: str
    focus: list[str]


class Focus(Action):
    """Highlight these services on the screen."""

    services: list[str]


@dataclass(frozen=True)
class Offer:
    """Exactly the proposal that was read back. A yes counts for no other."""

    id: str
    run_id: str
    revision: int
    speech_id: str = ""
    text: str = ""  # what has to be heard
    asked_again: bool = False  # after an unclear answer; a second one ends the offer
    since: float = 0.0  # when it was heard to the end, or before that, when it began


News = tuple[str, str, str, str]


@dataclass(frozen=True)
class Reply:
    say: str
    focus: list[str] = field(default_factory=list)
    offer: Offer | None = None
    news: News | None = None  # what this tells, once it is heard to the end
    question: str = ""  # to be answered by the model after `say`, which fills the silence


class Refused(Exception):
    """The API said no, for a reason with a name, and nothing was changed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ShopApi:
    """The local HTTP API, the only thing the voice can use. Failures are httpx.HTTPError."""

    def __init__(self, port: int, transport: httpx.AsyncBaseTransport | None = None) -> None:
        url = f"http://127.0.0.1:{port}"
        self._http = httpx.AsyncClient(
            base_url=url, headers={"Origin": url}, timeout=5, trust_env=False, transport=transport
        )

    async def state(self) -> State:
        return self._read(await self._http.get("/api/state"))

    async def control(self, action: str) -> State:
        return await self._command("/api/control", {"action": action})

    async def break_shop(self, faults: list[FaultRequest] | None = None) -> State:
        """With these problems, or with the retry storm."""
        if faults is None:
            return await self._command("/api/break", {"scenario": "retry_storm"})
        return await self._command("/api/break", {"faults": [f.model_dump() for f in faults]})

    async def discover(self, action: str) -> State:
        return await self._command("/api/discover", {"action": action})

    async def investigate(self) -> State:
        return await self._command("/api/investigate", {})

    async def approve(self, offer: Offer) -> State:
        return await self._command(
            f"/api/proposals/{offer.id}/approve",
            {"run_id": offer.run_id, "revision": offer.revision},
        )

    async def _command(self, path: str, body: dict[str, Any]) -> State:
        """Raises Refused."""
        reply = await self._http.post(path, json=body)
        if reply.status_code == 409:
            raise Refused(reply.json()["error"]["code"])
        return self._read(reply)

    async def aclose(self) -> None:
        await self._http.aclose()

    @staticmethod
    def _read(reply: httpx.Response) -> State:
        reply.raise_for_status()
        try:
            return State.model_validate_json(reply.content)
        except ValidationError:
            raise httpx.DecodingError("not a state", request=reply.request) from None


def voice_status(settings: Settings) -> VoiceStatus:
    for name in ("VOQALIZE_AGENT_ID", "VOQALIZE_SECRET_KEY", "VOQALIZE_CORTEX_URL"):
        if not getattr(settings, name.lower()):
            return VoiceStatus(configured=False, reason=f"not configured: {name} is empty")
    return VoiceStatus(configured=True, reason="configured, spoken approval not tested")


def _being_broken(say: str, state: State) -> Reply:
    """What exactly breaks is on the screen, so the voice only points to it."""
    return Reply(say, _hit_by(state.active_faults, state))


def _hit_by(faults: Iterable[ActiveFault | FaultRequest], state: State) -> list[str]:
    hit = {name for fault in faults for name in fault.target.split("->")}
    return [service.name for service in state.services if service.name in hit]


def _targets(proposal: Proposal) -> list[str]:
    names = [name for change in proposal.changes for name in change.target.split("->")]
    return list(dict.fromkeys(names))


def without_faults(state: State) -> State:
    """The state without what only the operator may know: which faults were put in, and when, and
    which ones the search found, because those may be put in next."""
    hidden = ("fault", "fault_end", "planted", "discover", "wait")
    events = [event for event in state.events if event.kind not in hidden]
    known = {"active_faults": [], "events": events, "headline": "", "discovery": None}
    return state.model_copy(update=known)


def question_prompt(question: str, state: State) -> str:
    """What is measured and what tests have shown. No history and ids: nobody reads them aloud."""
    broken_again = bool(case_words.breaks_since_the_fix(state))
    state = without_faults(state)
    shown = {"running", "users", "served_normally", "services", "edges"}
    known = state.model_dump(include=shown)
    known["events"] = [event.text for event in state.events[-10:]]
    known["investigation"] = case_words.digest(state)
    if broken_again and case_words.trouble(state) is None:
        known["investigation"]["recovery"] = None  # it is about an earlier time, not about now
    names = {service.name: label(service.name) for service in state.services}
    return json.dumps({"state": known, "names": names, "question": question}, ensure_ascii=False)


def _news(case: Case | None) -> News | None:
    """What is worth saying without being asked, or None."""
    if case is None or case.status not in ("awaiting_approval", "no_fix", *CONCLUDED):
        return None
    what = str(case.revision)
    if case.status == "awaiting_approval":
        if case.proposal.status != "pending":
            return None
        what = case.proposal.text  # an old offer is tested again and again: the same is no news
    elif case.status in CONCLUDED:
        what = case.recovery.text  # it can still change
    return case.run_id, case.id, case.status, what


def _offer_news(state: State) -> News | None:
    """For answers that end with the next step: "I have a tested fix" is the news of an offer."""
    offered = state.case is not None and state.case.status == "awaiting_approval"
    return _news(state.case) if offered else None


class BlackboxBrain(Brain):
    def __init__(self, api: ShopApi, provider: Provider | None) -> None:
        super().__init__()
        self._api = api
        self._provider = provider
        self._order = asyncio.Lock()
        self._actions: set[asyncio.Task[State]] = set()
        self._read_back: Offer | None = None  # being spoken now
        self._offer: Offer | None = None  # heard to the end, and nothing was said since
        self._confirmed: Offer | None = None  # the last one that got a yes
        self._cut_off = 0  # a yes was cancelled: how many more times to try to tell it
        self._tries: Counter[News] = Counter()  # how often it was told without being asked
        self._turn = 0  # which of the person's turns is the newest
        self._telling: dict[str, tuple[str, Reply]] = {}  # spoken, and not yet known to be heard
        self._told: News | None = None  # heard to the end
        self._ran: tuple[str, Weakness] | None = None  # in which run, for "break it again"

    async def on_session_start(self, session: Session) -> None:
        """Voqalize's own openers off: "Sure." after "apply it" would sound like an approval, and
        with a second opener next to ours the person would hear two. Idle calls on, for results
        that nobody asked for."""
        for config in (
            Config(ack=AckConfig(enabled=False)),
            Config(idle=IdleConfig(timeout_ms=IDLE_MS)),
        ):
            try:
                await session.configure(config)
            except RequestRejected as error:
                log.warning("Voqalize refused a setting: %s", error.code)

    async def greet(self, session: Session) -> str:
        """The shop may have been broken long before the call."""
        try:
            async with asyncio.timeout(GREET_WAIT_S):
                state = await self._api.state()
        except (TimeoutError, httpx.HTTPError):
            return UNREACHABLE
        self._told = _offer_news(state)
        return for_ear(case_words.greeting(state))

    async def on_user_message(self, session: Session, msg: UserMessage) -> AsyncGenerator[Speech]:
        reply = await self.hear(msg.text[:MAX_QUESTION_CHARS])
        async for speech in self._speak(session, reply):
            yield speech
        if reply.question:
            async for speech in self._speak(session, await self.look_up(reply.question)):
                yield speech

    async def on_user_idle(self, session: Session, idle: UserIdle) -> AsyncGenerator[Speech]:
        """Tells a result that nobody asked for yet, but never into an open yes-or-no question."""
        turn = self._turn
        try:
            state = await self._api.state()
        except httpx.HTTPError:
            return
        if self._turn != turn:
            return
        telling = [reply for _, reply in self._telling.values()]
        if self._cut_off:
            # Asking again would need the whole fix once more, so the offer is over.
            self._offer = None
            if any(reply.say == case_words.CUT_OFF for reply in telling):
                return
            self._cut_off -= 1
            async for speech in self._speak(session, Reply(case_words.CUT_OFF)):
                yield speech
            return
        news = _news(state.case)
        if news is None or news in (self._told, *(reply.news for reply in telling)):
            return
        if self._still_asking(state.case) or self._tries[news] >= TELL_TRIES:
            return
        self._tries[news] += 1
        self._offer = self._read_back = None  # a yes would no longer be about the fix
        say = case_words.recovery if state.case.status in CONCLUDED else case_words.result
        async for speech in self._speak(session, self._about(state.case, say(state))):
            yield speech

    def _still_asking(self, case: Case) -> bool:
        """Was a fix just read back that could still get its yes?"""
        offer = self._offer or self._read_back
        if offer is None or time.monotonic() - offer.since > YES_WITHIN_S:
            return False
        proposal = case.proposal
        return proposal is not None and (proposal.id, proposal.status) == (offer.id, "pending")

    async def _speak(self, session: Session, reply: Reply) -> AsyncGenerator[Speech]:
        if reply.focus:
            session.dispatch(Focus(services=reply.focus))
        start, text = SpeechStart(), for_ear(reply.say)
        yield start  # the SDK sets the id now
        self._telling[start.speech_id] = text, reply
        if reply.offer is not None:
            self._read_back = replace(
                reply.offer, speech_id=start.speech_id, text=text, since=time.monotonic()
            )
        yield SpeechChunk(text)
        yield SpeechEnd()

    async def on_finalize(self, session: Session, fin: Finalize) -> None:
        """Only a fix that was heard to its last word can be approved, and only news that was heard
        to its last word is told: a noise can stop our voice without any new turn."""
        text, reply = self._telling.pop(fin.speech_id, ("", None))
        if reply is not None and fin.heard.split() == text.split():
            self._told = reply.news or self._told
            if reply.say == case_words.CUT_OFF:
                self._cut_off = 0
        read_back = self._read_back
        if read_back is None or fin.speech_id != read_back.speech_id:
            return
        self._read_back = None
        if fin.heard.split() == read_back.text.split():
            self._offer = replace(read_back, since=time.monotonic())

    async def hear(self, text: str) -> Reply:
        """One turn. Whatever is said uses up the offer, so a yes counts only right after it."""
        self._turn += 1
        offer, self._offer, self._read_back, self._cut_off = self._offer, None, None, 0
        if offer is not None and time.monotonic() - offer.since > YES_WITHIN_S:
            offer = None
        said, command = approval(text), parse(text)
        # "Will it be okay" has an answer of its own, and "apply it" asks for the read-back.
        unclear = said == "unsure" and command != "repair"
        unclear = unclear and not (command is not None and is_question(text))
        try:
            if said == "yes":
                return await (self._no_offer() if offer is None else self._approve(offer))
            if offer is not None and unclear:
                if offer.asked_again:
                    return Reply(case_words.UNCLEAR)
                reply = self._ask_for_yes(await self._api.state())
                if reply.offer is None:
                    return reply
                return replace(reply, offer=replace(reply.offer, asked_again=True))
        except httpx.HTTPError as error:
            return self._unreachable(error)
        if offer is not None and said == "no":
            return Reply(DECLINED)
        if (offer is not None or said == "no") and command is None and not is_question(text):
            return Reply(DECLINED)
        return await self.answer(text)

    async def _approve(self, offer: Offer) -> Reply:
        turn = self._turn
        try:
            await asyncio.sleep(SETTLE_S)
        except asyncio.CancelledError:
            if self._turn == turn:
                # The person goes on speaking: the whole sentence decides.
                self._offer, self._cut_off = offer, TELL_TRIES
            raise
        if self._turn != turn:  # a newer turn does not always cancel this one
            return Reply(case_words.WENT_ON)
        self._confirmed = offer
        try:
            state = await self._act(lambda: self._api.approve(offer))
        except Refused as refusal:
            state = await self._api.state()
            self._listen_for_a_new_offer()
            return Reply(case_words.refused(refusal.code, state, offer.id))
        if state is not None and state.case.status in CONCLUDED:  # approved on the screen before
            return self._about(state.case, case_words.recovery(state))
        return Reply(case_words.applied(state) if state else SENT)

    async def _no_offer(self) -> Reply:
        """A yes to nothing, or the same yes again after its answer was cut off."""
        state, yes = await self._api.state(), self._confirmed
        case = state.case
        proposal = None if case is None else case.proposal
        if proposal is not None and yes is not None and proposal.status == "applied":
            if (proposal.id, proposal.run_id) == (yes.id, yes.run_id):
                watching = case.status == "watching"
                return Reply((case_words.applied if watching else case_words.recovery)(state))
        return Reply(f"{case_words.NOTHING_CHANGED} {case_words.next_step(state)}")

    def _ask_for_yes(self, state: State, or_start_over: bool = False) -> Reply:
        """Reads the fix back. This changes nothing."""
        case = state.case
        if case is None:
            return Reply(case_words.no_case(state))
        proposal = case.proposal
        if case.status != "awaiting_approval" or proposal.status != "pending":
            return self._about(case, case_words.options(state))
        return Reply(
            case_words.read_back(proposal, or_start_over, case_words.fix_changed(state)),
            _targets(proposal),
            Offer(proposal.id, proposal.run_id, proposal.revision),
            _news(case),
        )

    async def _repair(self, or_start_over: bool = False) -> Reply:
        """Somebody wants the shop well again: do the next step towards it, but change nothing.

        "Like before" may also mean a fresh shop. That is only mentioned, never done.
        """
        state = await self._api.state()
        case = state.case
        status = None if case is None else case.status
        if status == "awaiting_approval" and case.proposal.status == "pending":
            return self._ask_for_yes(state, or_start_over)
        if status in ("watching", "recovering"):
            reply = self._about(case, case_words.recovery(state))
        elif status in ("investigating", "no_fix") or (
            status == "awaiting_approval" and case.proposal.status == "stale"
        ):
            reply = self._about(case, case_words.options(state))
        elif not unhealthy(state) and case_words.trouble(state) is None:
            return Reply(case_words.nothing_to_fix(state, sick=False))
        else:
            reply = await self._investigate()
        if or_start_over:
            say = case_words.first(reply.say, 1) + case_words.OR_START_OVER
            return replace(reply, say=say)
        return reply

    def _listen_for_a_new_offer(self) -> None:
        """The person knows that it is being tested again, so its end is news, whatever it is."""
        self._told = None
        self._tries.clear()

    def _about(self, case: Case, say: str) -> Reply:
        if case.status == "awaiting_approval" and case.proposal.status == "stale":
            self._listen_for_a_new_offer()
        return Reply(say, case_words.focus(case), news=_news(case))

    async def _investigate(self) -> Reply:
        try:
            state = await self._act(self._api.investigate)
        except Refused:
            state = await self._api.state()
            return Reply(case_words.nothing_to_fix(state, sick=bool(unhealthy(state))))
        if state is None:
            return Reply(SENT)
        say = case_words.looked_into(state)
        return Reply(say) if state.case is None else self._about(state.case, say)

    async def _suspect(self, text: str) -> Reply:
        state, name = await self._api.state(), suspect_in(text)
        say = None if state.case is None else case_words.suspect(state.case, name)
        if say is None:
            status = {service.name: service.status for service in state.services}.get(name)
            say = case_words.not_a_suspect(state.case, name, status)
        return Reply(say, [name] if name != "users" else [])

    async def answer(self, text: str) -> Reply:
        """Everything but a yes. Nothing here can apply a fix."""
        try:
            match parse(text):
                case "investigate":
                    return await self._investigate()
                case "findings" | "evidence" | "options" as asked:
                    state = await self._api.state()
                    case = state.case
                    if asked != "options" and case_words.search_is_newer(state):
                        return self._weakness(state, proof=asked == "evidence")
                    if case is None:
                        return Reply(case_words.no_case(state))
                    if asked == "options":
                        return self._about(case, case_words.options(state))
                    return self._about(case, getattr(case_words, asked)(case))
                case "suspect":
                    return await self._suspect(text)
                case "repair" | "as_before" as asked:
                    return await self._repair(or_start_over=asked == "as_before")
                case "recovery":
                    state = await self._api.state()
                    if state.case is None:
                        return Reply(case_words.recovery(state), unhealthy(state))
                    return self._about(state.case, case_words.recovery(state))
                case "again":
                    return Reply(case_words.again(await self._api.state()))
                case "risk":
                    state = await self._api.state()
                    applied = state.case is not None and state.case.recovery is not None
                    if applied and "safe" in text.lower():  # by now this asks about the shop
                        return Reply(case_words.again(state))
                    return Reply(case_words.risk(state))
                case "forecast":
                    return Reply(case_words.forecast(await self._api.state()))
                case "went_wrong":
                    state = await self._api.state()
                    return Reply(case_words.went_wrong(state), unhealthy(state))
                case "resume":
                    return await self._go_on()
                case "trouble" | "next":
                    state = await self._api.state()
                    say = case_words.where_we_are(state)
                    return Reply(say, unhealthy(state), news=_offer_news(state))
                case "restart":
                    return Reply(NO_RESTART)
                case "break":
                    return await self._break(again=is_repeat(text))
                case "discover":
                    return await self._discover()
                case "stop_search":
                    return await self._stop_search()
                case "run_weakness":
                    return await self._run_weakness()
                case "harmless":
                    return Reply(case_words.HARMLESS)
                case "pause" | "reset" as action:
                    if is_bare_stop(text) and case_words.searching(await self._api.state()):
                        return await self._stop_search()
                    done = await self._act(lambda: self._api.control(action))
                    return Reply(CONTROL_SAY[action] if done else SENT)
                case "status":
                    state = await self._api.state()
                    return Reply(summary(state), unhealthy(state), news=_offer_news(state))
                case "help":
                    return Reply(f"{HELP} {case_words.next_step(await self._api.state())}")
                case "decline":
                    return Reply(DECLINED)
                case "break_part":
                    return Reply(ONLY_WHOLE_SHOP)
                case None if not is_question(text):
                    state = await self._api.state()
                    return Reply(case_words.not_understood(state), unhealthy(state))
                case None if self._provider is not None:
                    return Reply(LET_ME_CHECK, question=text)
                case None:
                    return await self.look_up(text)
        except httpx.HTTPError as error:
            return self._unreachable(error)

    @staticmethod
    def _unreachable(error: httpx.HTTPError) -> Reply:
        log.warning("the shop API failed: %s", type(error).__name__)
        return Reply(UNREACHABLE)

    @staticmethod
    def _weakness(state: State, proof: bool = False) -> Reply:
        say = (case_words.proof_of_weakness if proof else case_words.found_by_search)(state)
        result = state.discovery.result
        return Reply(say, _hit_by(result.faults, state) if result else [])

    async def _discover(self) -> Reply:
        """Repeating it while a search runs only tells how far it is."""
        try:
            state = await self._act(lambda: self._api.discover("start"))
        except Refused:
            return Reply(f"{NOT_HEALTHY} {case_words.next_step(await self._api.state())}")
        return self._weakness(state) if state else Reply(SENT)

    async def _stop_search(self) -> Reply:
        if not case_words.searching(state := await self._api.state()):
            return Reply(f"I am not looking for a weakness. {case_words.next_step(state)}")
        state = await self._act(lambda: self._api.discover("stop"))
        return Reply(f"I stopped looking. {case_words.next_step(state)}" if state else SENT)

    async def _run_weakness(self) -> Reply:
        """Only what the search has found, and only on a healthy shop."""
        state = await self._api.state()
        if state.active_faults:
            return _being_broken(f"{ALREADY_BREAKING} {case_words.next_step(state)}", state)
        if case_words.trouble(state):
            return Reply(f"{NOT_HEALTHY} {case_words.next_step(state)}", unhealthy(state))
        if case_words.searching(state):
            return self._weakness(state)
        if state.discovery is None or state.discovery.result is None:
            return Reply(case_words.NOTHING_TO_RUN)
        return await self._break_with(state.discovery.result)

    async def _break(self, again: bool) -> Reply:
        """The retry storm, or for "again" what the search had found, if that was run last."""
        if again:
            state = await self._api.state()
            result = None if state.discovery is None else state.discovery.result
            if result is not None and result.ran:
                self._ran = state.run_id, result
            if self._ran is not None:
                run_id, ran = self._ran  # a newer search may have replaced the result
                if run_id == state.run_id and case_words.was_run_last(state, ran.parts):
                    return await self._break_with(ran)
        return await self._break_with(None)

    async def _break_with(self, weakness: Weakness | None) -> Reply:
        faults = None if weakness is None else weakness.faults
        try:
            state = await self._act(lambda: self._api.break_shop(faults))
        except Refused:
            # Also the answer to a turn that was cut off and then sent again.
            state = await self._api.state()
            return _being_broken(f"{ALREADY_BREAKING} {case_words.next_step(state)}", state)
        if state is None:
            return Reply(SENT)
        if weakness is not None:
            self._ran = state.run_id, weakness
        return _being_broken(f"{BREAKING} {case_words.after_a_break(state)}", state)

    async def _go_on(self) -> Reply:
        """The one next step, if it is only to look for the cause. Never a yes, a break or a reset:
        those are named, and the person has to say them."""
        state = await self._api.state()
        if not state.running:
            state = await self._act(lambda: self._api.control("resume"))
            return Reply(f"The shop is running. {case_words.next_step(state)}" if state else SENT)
        if case_words.next_step(state) in (case_words.SAVE_IT, case_words.SAVE_IT_SOON):
            return await self._investigate()
        return Reply(case_words.where_we_are(state), unhealthy(state))

    async def _act(self, call: Callable[[], Awaitable[State]]) -> State | None:
        """Run a command in a task of its own, so that a cancelled turn cannot cut it in half.

        None if there is no answer yet. Repeating a command is safe: the API sees to that.
        """

        async def in_order() -> State:
            async with self._order:
                return await call()

        task = asyncio.create_task(in_order())
        self._actions.add(task)
        task.add_done_callback(self._finished)
        await asyncio.wait({task}, timeout=ACTION_WAIT_S)
        return task.result() if task.done() else None

    def _finished(self, task: asyncio.Task[State]) -> None:
        self._actions.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log.warning("a command had no effect: %s", type(error).__name__)

    async def look_up(self, question: str) -> Reply:
        """The slow way: a model answers. Something has to be said before."""
        try:
            state = await self._api.state()
        except httpx.HTTPError as error:
            return self._unreachable(error)
        if self._provider is None:
            return self._fixed("I cannot answer that without AI.", state)
        try:
            async with asyncio.timeout(ANSWER_WAIT_S):
                data = await self._provider.complete(
                    SYSTEM, question_prompt(question, state), SpokenReply.model_json_schema()
                )
            reply = SpokenReply.model_validate(data)
        except (TimeoutError, LLMError, ValidationError) as error:
            log.warning("no usable answer from the model: %s", type(error).__name__)
            return self._fixed("I have no answer to that.", state)
        say = trusted(reply.say, without_faults(state))
        if say is None:
            log.warning("the model's answer was not backed by the state")
            return self._fixed("I am not sure about that.", state)
        known = [service.name for service in state.services]
        return Reply(say, [name for name in known if name in reply.focus])

    @staticmethod
    def _fixed(why: str, state: State) -> Reply:
        return Reply(f"{why} {case_words.next_step(state)}", unhealthy(state))


def ensure_ca_file() -> None:
    """Give TLS a CA file if Python has none, as on python.org builds for macOS.

    The SDK takes no TLS options and uses Python's defaults, which read SSL_CERT_FILE.
    """
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return
    if ssl.get_default_verify_paths().cafile is None:
        os.environ["SSL_CERT_FILE"] = certifi.where()


async def run(settings: Settings) -> None:
    provider = make_provider(settings)
    api = ShopApi(settings.blackbox_port)
    options: dict[str, Any] = {
        "version": VERSION,
        "cortex_url": settings.voqalize_cortex_url,
        "api_key": settings.voqalize_secret_key,
    }
    try:
        await serve(lambda: BlackboxBrain(api, provider), **options)
    finally:
        await api.aclose()


def main() -> None:
    settings = get_settings()
    status = voice_status(settings)
    if not status.configured:
        sys.exit(f"Voice is {status.reason}. Fill in .env (see .env.example).")
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ensure_ca_file()
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
