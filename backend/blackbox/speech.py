"""What may be said, and how: numbers for the ear, the fixed summary, the check of AI answers."""

import json
import re
from collections.abc import Iterable

from blackbox.case import Case
from blackbox.case_words import digest, first, next_step, ruled_out, where_we_are
from blackbox.catalog import label
from blackbox.metrics import UNHEALTHY_FAILURES
from blackbox.schemas import State

MAX_SENTENCES = 2
MAX_SAY_CHARS = 350

_SMALL = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    " sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_VALUES = {word: i for i, word in enumerate(_SMALL)} | {
    word: 10 * i for i, word in enumerate(_TENS, start=2)
}
_NUMBER_WORD = rf"(?:{'|'.join([*_VALUES, 'hundred', 'thousand'])})\b"
_NUMBER_WORDS = re.compile(
    rf"\b{_NUMBER_WORD}(?:(?:[ -]| and ){_NUMBER_WORD})*(?: point(?: {_NUMBER_WORD})+)?", re.I
)
_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SENTENCE_END = re.compile(r"(?<=[.?!])\s+")

# ---------- Numbers for the ear ----------


def number_words(value: int) -> str:
    if value < 20:
        return _SMALL[value]
    if value < 100:
        tens, rest = divmod(value, 10)
        return _TENS[tens - 2] + (f"-{_SMALL[rest]}" if rest else "")
    if value < 1000:
        hundreds, rest = divmod(value, 100)
        return f"{_SMALL[hundreds]} hundred" + (f" and {number_words(rest)}" if rest else "")
    thousands, rest = divmod(value, 1000)
    if thousands >= 1000:
        return " ".join(_SMALL[int(digit)] for digit in str(value))
    joint = " and " if 0 < rest < 100 else " "
    return f"{number_words(thousands)} thousand" + (f"{joint}{number_words(rest)}" if rest else "")


def _spell(match: re.Match[str]) -> str:
    whole, _, part = match[0].rstrip(",").replace(",", "").partition(".")
    words = number_words(int(whole))
    if part.strip("0"):
        words += " point " + " ".join(_SMALL[int(digit)] for digit in part.rstrip("0"))
    return words + ("," if match[0].endswith(",") else "")


def for_ear(text: str) -> str:
    """Numbers and units as words, and a sentence end so that nothing waits unspoken."""
    text = re.sub(r"(?<=\d)\s*%", " percent", " ".join(text.split()))
    text = re.sub(r"(?<=\d)\s*ms\b", " milliseconds", text)
    text = _DIGITS.sub(_spell, text)
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "?", "!")) else text + "."


# ---------- The fixed summary ----------


def _about(value: float) -> int:
    """Two digits are enough for an ear."""
    whole = round(value)
    return round(whole, 2 - len(str(whole))) if whole >= 100 else whole


def summary(state: State) -> str:
    """What is going on, and the one next step."""
    if not state.running:
        return where_we_are(state)
    return f"{first(state.headline, 1)} {next_step(state)}"


def unhealthy(state: State) -> list[str]:
    return [service.name for service in state.services if service.status != "healthy"]


# ---------- The check of an AI answer ----------

_VAGUE = re.compile(
    r"\b(?:half|halves|thirds?|quarters?|twice|double[ds]?|triple[ds]?|dozens?|couple|hundreds"
    r"|thousands|millions?|billions?|\w+fold)\b",
    re.I,
)
_NUMBER = r"(\d+(?:\.\d+)?)"
_RATIO = re.compile(rf"{_NUMBER} (?:in|out of|of)(?: every)? {_NUMBER}")
_PERCENT = re.compile(rf"{_NUMBER} ?(?:%|percent|per cent)")
_DURATION = re.compile(rf"{_NUMBER}[ -]?(ms|milliseconds?|s|secs?|seconds?|minutes?)\b")
_COUNTED = re.compile(rf"{_NUMBER} (?:\w+ )?(?:services?|faults?|parts?|problems?)\b")
_PLAIN = re.compile(_NUMBER)
_UNIT_MS = {"m": 1.0, "s": 1000.0, "minute": 60_000.0}

_CLAUSE = re.compile(r"[.,;:!?\u2013\u2014]\s+|\s(?:and|but|so|because|while|although)\s", re.I)
_NEGATED = re.compile(
    r"\b(?:no|not|never|cannot|without|nothing|none|hardly)\b|n['\u2019]t\b", re.I
)
_SAYS_WELL = re.compile(
    r"\b(?:healthy|fine|ok|okay|(?<!\bas )well|normal|normally|recovered|recovering|stable|back up"
    r"|worked|fixed|solved|resolved|repaired|cured)\b",
    re.I,
)
# A model may only describe what is and what was. So whatever is about the future, about what is
# possible or about how strong the shop is by now is refused, true or not: `commands` sends such
# questions to a fixed answer, and a refused answer only costs a sentence.
_BEYOND_NOW = re.compile(
    r"\b(?:will|shall|would|could|should|may|might|must|can|cannot|gonna|(?:going|about) to"
    r"|(?:won|wouldn|couldn|shouldn|can)['\u2019]?t|\w+['\u2019]ll"
    r"|if|when(?:ever)?|until|unless|(?<!\bat )once|next|another|future|soon|tomorrow|later"
    r"|ever|never|always|again|any ?more|no longer|from now on|for good|for ?ever|permanent\w*"
    r"|(?:un)?likely|(?:im)?possible|expect\w*|guarantee\w*|promis\w*|ensur\w*|sure|certain\w*"
    r"|storms?|attacks?|every (?!second)\w+|any (?:load|rush|trouble|problem|crash|failure)"
    r"|safe\w*|secure\w*|protect\w*|immune|prevent\w*|surviv\w*|handles?|withstand\w*|cop(?:e|es)"
    r"|resist\w*|holds?|strong\w*|robust|reliable|resilient|unbreakable|bulletproof|worry"
    r"|ready for|nothing to \w+|fear\w*|stays?|built to|to last|behind (?:us|you|them)"
    r"|(?:fix|change|this|that|it) (?:is|was) (?:more than )?enough"
    r"|(?:risk|danger|threat|chance|way|problem)s? (?:is|are|has|have) (?:\w+ )?(?:gone|over)"
    r"|no (?:\w+ )?(?:risk|danger|threat|chance|way|harm))\b",
    re.I,
)
_ADMITS = re.compile(  # "I cannot promise that" and "I do not know" say nothing about the shop
    r"\bi (?:cannot|can ?not|can['\u2019]t|do not|don['\u2019]t) (?:know|say|tell|see|promise)\b",
    re.I,
)
_CAN_ORDER = re.compile(  # the present, as long as nothing follows, like "even in a rush"
    r"\bcustomers can (?:now )?(?:place )?orders?(?: again| normally| as usual| right now)?"
    r"(?=\s*(?:[.,;!?]|and\b|$))",
    re.I,
)
_SAYS_DOWN = re.compile(r"\b(?:down|failing|broken|crashed|collapsed|offline)\b", re.I)
_CLAIMS_ACTION = re.compile(
    r"\b(?:i|we)(?:['\u2019](?:ve|ll|m|re))?(?: (?:have|will|am|are|can|could|just|now|already"
    r"|going to)){0,4} (?:break|broke|paus|stop|start|restart|reset|resum|fix|repair|investigat"
    r"|appl|scal|chang|roll|add|remov|increas|reduc|clear|restor)",
    re.I,
)


def _as_digits(text: str) -> str:
    """ "Two hundred and five" becomes "205". A lone "one" is a pronoun more often than a number."""

    def value(match: re.Match[str]) -> str:
        whole, _, part = match[0].lower().partition(" point ")
        if (
            whole == "one"
            and not part
            and not re.match(r" (?:in|out|percent)\b", text[match.end() :])
        ):
            return match[0]
        total = current = 0
        for word in re.split(r"[ -]", whole):
            if word == "thousand":
                total, current = total + (current or 1) * 1000, 0
            elif word == "hundred":
                current = (current or 1) * 100
            elif word != "and":
                current += _VALUES[word]
        digits = "".join(str(_VALUES.get(word, "")) for word in part.split())
        return f"{total + current}" + (f".{digits}" if digits else "")

    return _NUMBER_WORDS.sub(value, re.sub(r"(?<=\d),(?=\d{3})", "", text))


def _is(spoken: float, values: Iterable[float]) -> bool:
    """True if the spoken number is one of the values, exact or rounded as people round."""
    for value in values:
        rounded = {round(value), round(value, 1), round(value, 2)}
        if value >= 20:
            rounded.add(round(value, -1))
        if value >= 100:
            rounded |= {round(value, 1 - len(str(int(value)))), _about(value)}
        if any(abs(spoken - other) < 1e-6 for other in rounded) and (spoken or value < 0.05):
            return True
    return False


def _is_share(spoken: float, step: float, rates: Iterable[float]) -> bool:
    """`step` is how coarsely it was said: 0.1 for "nine in ten". All and none must be true."""
    if spoken in (0.0, 1.0):
        step = 0.01
    return any(abs(spoken - rate) <= step / 2 + 1e-9 for rate in rates)


def _without(text: str, source: str) -> str:
    """The text without the numbers that `source` has too, exactly and with the same unit."""
    for pattern in (_RATIO, _PERCENT, _DURATION, _COUNTED, _PLAIN):
        known = {_same(match) for match in pattern.finditer(source)}
        text = pattern.sub(lambda m, known=known: " " if _same(m) in known else m[0], text)
        source = pattern.sub(" ", source)
    return text


def _same(match: re.Match[str]) -> tuple[str, ...]:
    """The numbers and the unit, however the unit is written."""
    return tuple(part if part[0].isdigit() else _unit(part) for part in match.groups())


def _unit(word: str) -> str:
    return "minute" if word.startswith("minute") else "m" if word.startswith("m") else "s"


def numbers_are_from(state: State, say: str, source: str = "") -> bool:
    """True if every number in the text is in the state, with the right kind of unit.

    If the text names services, only their numbers and the customers' count. Numbers of the faults
    that were put in never count. `source` is text written by code, such as the case: its numbers
    may be repeated exactly.
    """
    if _VAGUE.search(say):
        return False
    text = _without(_as_digits(say.lower()), _as_digits(source.lower()))
    named = {s.name for s in state.services if s.name in text or label(s.name).lower() in text}
    services = [s for s in state.services if not named or s.name in named]
    edges = [e for e in state.edges if not named or {e.source, e.target} & named]
    users = state.users

    rates = [users.failed_rate, 1 - users.failed_rate]
    rates += [s.error_rate for s in services] + [e.timeout_rate for e in edges]
    times_ms = [users.latency_ms, *(s.latency_ms for s in services)]
    counts = [users.ok_rps, users.failed_rps, users.ok_rps + users.failed_rps]
    for s in services:
        counts += [s.in_flight, s.capacity, s.queue, s.queue_limit]
    for e in edges:
        counts += [e.attempts_rps, e.retry_rps, e.pool_in_use or 0, e.pool_size or 0]
    sick = len(unhealthy(state))
    parts = [sick, len(state.services) - sick, len(state.services)]

    for match in _RATIO.finditer(text):
        part, whole = float(match[1]), float(match[2])
        if whole > 20:
            continue  # "80 of 800 orders" is judged as two plain numbers below
        if whole == 0 or not _is_share(part / whole, 1 / whole, rates):
            return False
        text = text.replace(match[0], "")
    for match in _PERCENT.finditer(text):
        spoken = float(match[1])
        if not _is_share(spoken / 100, 0.1 if spoken % 10 == 0 else 0.01, rates):
            return False
    text = _PERCENT.sub("", text)
    for match in _DURATION.finditer(text):
        unit_ms = _UNIT_MS[_unit(match[2])]
        if not _is(float(match[1]), [time / unit_ms for time in times_ms]):
            return False
    text = _DURATION.sub("", text)
    if any(float(match[1]) not in parts for match in _COUNTED.finditer(text)):
        return False
    text = _COUNTED.sub("", text)
    return all(_is(float(match[0]), counts) for match in _PLAIN.finditer(text))


def _health_is_true(state: State, say: str) -> bool:
    """No clause about the shop as a whole may say it is well when it is not, or the reverse."""
    sick = not state.served_normally  # it may also be only slow, and then it is not down
    failing = state.users.failed_rate >= UNHEALTHY_FAILURES
    names = [label(service.name).lower() for service in state.services if service.name != "orders"]
    for clause in _CLAUSE.split(say):
        if any(name in clause.lower() for name in names):
            continue
        negated = bool(_NEGATED.search(clause))
        if sick and _SAYS_WELL.search(clause) and not negated:
            return False
        if not failing and _SAYS_DOWN.search(clause) and not negated:
            return False
    return True


_BLAMES = re.compile(
    r"\b(?:caus\w*|because|due|fault|blame|culprit|reason|problem|started|broke|responsible)\b",
    re.I,
)
_SAYS_APPLIED = re.compile(r"\b(?:applied|approved|deployed|rolled out|in place)\b", re.I)


def _case_is_true(case: Case, say: str) -> bool:
    """Nothing that a test ruled out may be blamed, and no fix called applied that was not."""
    applied = case.proposal is not None and case.proposal.status == "applied"
    innocent = ruled_out(case)
    for clause in re.split(r"[.;!?]\s+", say):
        if _NEGATED.search(clause):
            continue
        if _SAYS_APPLIED.search(clause) and not applied:
            return False
        if _BLAMES.search(clause) and any(name in clause.lower() for name in innocent):
            return False
    return True


def _without_quotes(text: str, case: Case) -> str:
    """The text without what code wrote about the case. Only whole parts of a sentence count, so
    that nothing can be cut out of its "not"."""
    written = [case.summary, *(check.statement for check in case.checks)]
    if case.proposal is not None:
        written += [case.proposal.text, case.proposal.risk]
    for part in re.split(r"[.,;:!?](?:\s+|$)", " . ".join(written)):
        if len(part.split()) >= 4:
            text = re.sub(rf"\b{re.escape(part.strip())}\b", " ", text, flags=re.I)
    return text


def trusted(say: str, state: State) -> str | None:
    """At most two sentences of an AI answer, or None if it says something that is not so."""
    short = " ".join(_SENTENCE_END.split(say.strip())[:MAX_SENTENCES])
    if not short or len(short) > MAX_SAY_CHARS or _CLAIMS_ACTION.search(short):
        return None
    rest = _ADMITS.sub(" ", short)
    if state.served_normally:
        rest = _CAN_ORDER.sub(" ", rest)
    if state.case is not None:
        rest = _without_quotes(rest, state.case)
    if _BEYOND_NOW.search(rest):
        return None
    source = "" if state.case is None else json.dumps(digest(state), ensure_ascii=False)
    if not numbers_are_from(state, short, source) or not _health_is_true(state, short):
        return None
    if state.case is not None and not _case_is_true(state.case, short):
        return None
    return short
