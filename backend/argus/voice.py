"""Read-only voice brain for Voqalize.

The relay connection and the answers were tested. A spoken call has NOT been tested.

It answers questions from VoiceContext (verified statements only) and can highlight items on
screen. It has no approval function, and its only HTTP call is one GET to the local API.

Run: uv run python -m argus.voice
"""

import asyncio
import json
import logging
import os
import re
import ssl
import sys
from collections import deque
from collections.abc import AsyncGenerator
from typing import Any

import certifi
import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from voqalize.sdk import (
    Action,
    Brain,
    Session,
    Speech,
    SpeechChunk,
    SpeechEnd,
    SpeechStart,
    UserMessage,
    serve,
)

from argus.llm import LLMError, Provider, make_provider
from argus.schemas import VoiceContext, VoiceStatus
from argus.settings import Settings, get_settings

VERSION = "0.1.0"
API_URL = "http://127.0.0.1:8000"
MAX_QUESTION_CHARS = 1000
MAX_SAY_CHARS = 450  # Voqalize refuses a sentence over about 500 characters

GREETING = "This is ARGUS. Ask me what was found, and why. I can explain, but I cannot approve."
CANNOT_APPROVE = (
    "I cannot approve, reject or start containment. "
    "A person must decide with the buttons on the screen. Containment here is only simulated."
)
UNREACHABLE = "I cannot read the incident from ARGUS right now. Please check that it is running."

APPROVAL_REQUEST = re.compile(
    r"\bapprove\b|\bauthori[sz]e\b|\bgo ahead\b"
    r"|^\W*(?:(?:please|ok|okay|now|just|argus|can you|could you)\W+)*"
    r"(?:isolate|quarantine|contain|block|reject|shut)\b",
    re.I,
)
_DONE = r"(?:approv|reject|isolat|quarantin|contain|block)"
CLAIMS_ACTION = re.compile(
    r"\b(?:i|we)(?:['’](?:ve|ll|m))?(?: (?:have|will|am|can|just|now|already)){0,4} " + _DONE,
    re.I,
)
# Checked one clause at a time, so "it is not X, it is Y" cannot borrow the "not".
CLAUSE = re.compile(r"[.,;:!?\u2013\u2014]\s+|\s(?:and|but|so|because)\s", re.I)
APPROVED_LIST = re.compile(
    r"\blist of approved\b|\bapproved (?:(?:update|internal) )?(?:list|servers?|services?)\b", re.I
)
CONTAINMENT = re.compile(
    r"approv|isolat|quarantin|\bcontain(?:ed|ing|ment)?\b|\bblocked\b"
    r"|disconnected|cut off|\boffline\b|shut down",
    re.I,
)
NEGATED = re.compile(r"\b(?:no|not|never|cannot|without|nothing)\b|n['\u2019]t\b", re.I)
UNDECIDED = re.compile(
    r"\b(?:pending|waiting|awaits?|awaiting|propos\w+|suggest\w*|recommend\w*|would|until)\b", re.I
)
DONE = re.compile(
    r"\b(?:already|now|complete[d]?|done|started|finished|success\w*|went through|in place"
    r"|in effect|active|no longer|not (?:pending|waiting|just|only))\b",
    re.I,
)
SAYS_BENIGN = re.compile(
    r"\b(?:benign|harmless|safe|innocent|legitimate|cleared|false (?:alarm|positive))\b"
    r"|nothing to worry"
    r"|\b(?:no|not|isn['\u2019]t|never)\b(?: \w+){0,4} (?:attack|threat|malicious)\b",
    re.I,
)
SAYS_ATTACK = re.compile(r"\b(?:attack\w*|malicious|compromised|infected|hostile)\b", re.I)
REFERENCE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[CEGKT]-?\d{1,4}\b", re.I)
ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")

SYSTEM = """You are the voice of ARGUS, a security analysis tool. Answer the operator's question \
using only the incident JSON in the message. If the answer is not there, say you do not know.
You are read-only. You cannot approve, reject or start containment; a person uses the button.
Containment is only simulated. Never say that you did anything.
Your answer is read aloud: lead with the answer, at most two short sentences and about 35 words in \
total, each sentence ending in a full stop. Give only the main reason, in plain words a \
non-expert knows. No lists, markdown or symbols.
Do not read out claim IDs, event IDs or addresses. Say "three devices", for example, and put the \
device, claim and event IDs in highlight_ids so that the screen shows them. Only if the operator \
asks for an address, say it, copied exactly as written.
Every fact in the JSON was verified by code. Do not add details that it does not state. Never call \
an address or server inside, outside, internal or external.
Mention containment, isolation or approval only if the question asks about it. While its status is \
pending, say only that nothing has been isolated yet; the status itself is added after your answer.\
"""


class SpokenReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    say: str
    highlight_ids: list[str]


class Highlight(Action):
    ids: list[str]


def voice_status(settings: Settings) -> VoiceStatus:
    for name in ("VOQALIZE_AGENT_ID", "VOQALIZE_SECRET_KEY", "VOQALIZE_CORTEX_URL"):
        if not getattr(settings, name.lower()):
            return VoiceStatus(configured=False, reason=f"not configured: {name} is empty")
    return VoiceStatus(configured=True, reason="configured, spoken call not tested")


def containment_sentence(context: VoiceContext) -> str:
    return {
        "none": "No containment is proposed.",
        "pending": "Simulated containment is waiting for a person to decide.",
        "approved": "A person approved the simulated containment.",
        "rejected": "A person rejected the simulated containment.",
    }[context.containment_status]


def summary(context: VoiceContext) -> str:
    """The fixed answer, used whenever a model reply cannot be trusted or had."""
    verdict = {
        "coordinated_attack": "ARGUS found a coordinated attack.",
        "cleared": "ARGUS cleared the traffic these devices share, but not their other traffic.",
        "needs_review": "ARGUS could not decide, so a person must review this group.",
    }[context.verdict]
    return (
        f"{verdict} Verified claims: {len(context.facts)}. "
        f"Rejected claims: {context.rejected_count}. {containment_sentence(context)}"
    )


def _contradicts(clause: str, context: VoiceContext) -> bool:
    """True if this clause states a containment status or verdict that code did not give."""
    negated = NEGATED.search(clause)
    if context.containment_status != "approved" and CONTAINMENT.search(clause):
        if DONE.search(clause) or not (negated or UNDECIDED.search(clause)):
            return True
    if context.verdict != "cleared" and (match := SAYS_BENIGN.search(clause)):
        if NEGATED.match(match[0]) or not negated:
            return True
    return bool(
        context.verdict != "coordinated_attack" and SAYS_ATTACK.search(clause) and not negated
    )


def is_grounded(say: str, context: VoiceContext) -> bool:
    """True if every address and ID is in the context and no clause contradicts its status.

    This reads words, not meaning, so answer() also adds the containment status written by code.
    """

    def references(text: str) -> set[str]:
        return {match.upper().replace("-", "") for match in REFERENCE.findall(text)}

    plain = " ".join(say.split())
    return (
        0 < len(say.strip()) <= MAX_SAY_CHARS
        and references(say) <= references(context.model_dump_json())
        and not CLAIMS_ACTION.search(plain)
        and not any(
            _contradicts(clause, context) for clause in CLAUSE.split(APPROVED_LIST.sub("", plain))
        )
    )


def known_ids(context: VoiceContext) -> set[str]:
    ids = set(context.isolate)
    for fact in context.facts:
        ids |= {fact.id, *fact.device_ids, *fact.event_ids}
    return ids


def spoken(text: str) -> str:
    """Addresses the way a person says them, and a sentence end so that nothing waits unspoken."""
    text = ADDRESS.sub(lambda match: match[0].replace(".", " dot "), text.strip())
    return text if text[-1] in ".?!" else text + "."


async def fetch_context(analysis_id: str) -> VoiceContext:
    async with httpx.AsyncClient(base_url=API_URL, timeout=5) as http:
        reply = await http.get(f"/api/analyses/{analysis_id}/voice-context")
        reply.raise_for_status()
        return VoiceContext.model_validate_json(reply.content)


class ArgusBrain(Brain):
    def __init__(self, provider: Provider | None) -> None:
        super().__init__()
        self.provider = provider
        self.analysis_id = ""
        self.history: deque[dict[str, str]] = deque(maxlen=3)

    async def on_session_start(self, session: Session) -> None:
        analysis_id = session.init.get("analysis_id")
        if not isinstance(analysis_id, str) or not re.fullmatch(r"[a-z0-9]{1,32}", analysis_id):
            raise ValueError("The session has no valid analysis_id.")
        await fetch_context(analysis_id)  # fail now, not on the first question
        self.analysis_id = analysis_id

    async def greet(self, session: Session) -> str:
        return GREETING

    async def on_user_message(self, session: Session, msg: UserMessage) -> AsyncGenerator[Speech]:
        say, highlight = await self.answer(msg.text[:MAX_QUESTION_CHARS])
        if highlight:
            session.dispatch(Highlight(ids=highlight))
        yield SpeechStart()
        yield SpeechChunk(spoken(say))
        yield SpeechEnd()

    async def answer(self, question: str) -> tuple[str, list[str]]:
        if APPROVAL_REQUEST.search(question):
            return CANNOT_APPROVE, []
        try:
            context = await fetch_context(self.analysis_id)  # containment may have changed
        except (httpx.HTTPError, ValidationError):
            return UNREACHABLE, []
        if self.provider is None:
            return f"No AI model is running, so this is a fixed summary. {summary(context)}", []
        prompt = json.dumps(
            {
                "incident": context.model_dump(),
                "earlier": list(self.history),
                "question": question,
            },
            ensure_ascii=False,
        )
        try:
            result = await self.provider.complete(SYSTEM, prompt, SpokenReply.model_json_schema())
            reply = SpokenReply.model_validate(result.data)
        except (LLMError, ValidationError):
            return f"The model did not answer, so this is a fixed summary. {summary(context)}", []
        if not is_grounded(reply.say, context):
            return f"I could not verify my answer, so here is the summary. {summary(context)}", []
        self.history.append({"question": question, "answer": reply.say})
        known = known_ids(context)
        say = reply.say
        if CONTAINMENT.search(APPROVED_LIST.sub("", say)):
            say = f"{spoken(say)} {containment_sentence(context)}"
        return say, [i for i in dict.fromkeys(reply.highlight_ids) if i in known]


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
    options: dict[str, Any] = {
        "version": VERSION,
        "cortex_url": settings.voqalize_cortex_url,
        "api_key": settings.voqalize_secret_key,
    }
    await serve(lambda: ArgusBrain(provider), **options)


def main() -> None:
    settings = get_settings()
    status = voice_status(settings)
    if not status.configured:
        sys.exit(f"Voice is {status.reason}. Fill in .env (see .env.example).")
    logging.basicConfig(level=logging.INFO)
    ensure_ca_file()
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
