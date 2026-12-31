"""What the voice says about an investigation: fixed sentences around what code found.

The parts of a Case that the AI wrote (strategy, why, explanation) and text from log lines are
never spoken here. Every reply has at most two short sentences, and the last one names the one next
thing to say, if there is one. Five phrases are enough for everything that is suggested here, next
to "go on" and "start over": break it, save it, apply it, yes, is it fixed. Discover mode adds
three: find a hidden weakness, what did you find, run it on the shop.
"""

import re

from blackbox.case import Case, Check, Proposal
from blackbox.casework import CASE_BEGINS, FIX_CHANGED
from blackbox.catalog import SOON_S, failing_orders, fault_name, label, problems_end
from blackbox.metrics import UNHEALTHY_FAILURES
from blackbox.schemas import State

# While a fix has been read back, an echo of our own voice must never count as an answer to it. So
# no fixed sentence contains one of the words that `commands.approval` takes for a yes.

SAVE_IT = "Say save it."
LOOK_AFTER = "If the shop is still in trouble when the problems end, I look for the cause."
SAVE_IT_SOON = f"Say save it, and {LOOK_AFTER[0].lower()}{LOOK_AFTER[1:]}"
SERVED = "The shop works normally."
NOTHING_BROKEN = "Nothing is broken right now. Say break it first."
WHEN_IT_FAILS = "When customer orders fail, say save it."
TOO_EARLY = "The trouble has only just begun. Say save it again in a moment."
INVESTIGATING = "I am testing causes and fixes on a copy of the shop. Ask me in a moment: what now?"
FAILED = "My tests stopped with an error, and I changed nothing. Say save it to try again."
STOPPED = "The shop was well again before my tests were done, so I stopped."
APPLIED = "The fix is in. Ask me in a moment: is it fixed?"
APPLIED_PAUSED = "The fix is in, but the shop is paused. Say go on."
TEST_PAUSED = "I have to test the fixes again, but the shop is paused. Say go on."
WATCH_PAUSED = "I cannot tell yet, because the shop is paused. Say go on."
TOO_SLOW = "It did not recover in time. But it works normally now."
NO_FORECAST = "I can only tell what I have measured."
OR_START_OVER = " Or say start over for a fresh shop."
NOTHING_CHANGED = "I changed nothing."
UNCLEAR = "I changed nothing, because I was not sure. Say apply it to hear the fix again."
STALE = "I changed nothing, because that test is out of date."
TESTED_AGAIN = " Say apply it to hear what works best now."
TESTING_AGAIN = " I am testing again."
EXPIRED = "I changed nothing, because my test is too old. Say save it to test again."
DECLINED_ON_SCREEN = (
    "I changed nothing, because that fix was declined on the screen. Say save it to test again."
)
WENT_ON = "I changed nothing, because you went on speaking. Say apply it to hear the fix again."
CUT_OFF = "I changed nothing, because your answer was cut off. Say apply it to hear the fix again."
FIND_IT = "Say find a hidden weakness."
RUN_IT = "Say run it on the shop."
ASK_WHAT_WAS_FOUND = "Ask me in a moment: what did you find?"
SEARCH_STARTED = (
    "I am testing small problems from a fixed list, alone and in groups of two or three. "
    + ASK_WHAT_WAS_FOUND
)
HARMLESS = (  # as in discover.MARGIN
    "Each problem alone does no harm, even at 1.5 times its strength. "
    "If I show three together, the same is true for each pair."
)
NOTHING_TO_RUN = f"No weakness is found yet. {FIND_IT}"

_SENTENCE_END = re.compile(r"(?<=[.?!])\s+")


def first(text: str, sentences: int = 2) -> str:
    return " ".join(_SENTENCE_END.split(text.strip())[:sentences])


def trouble(state: State) -> str | None:
    """What customers go through right now, as a part of a sentence. None if they are served.

    Everything that is said about "now" comes from here and not from the case, because the case
    ends while the shop goes on.
    """
    if state.served_normally:
        return None
    if state.users.failed_rate < UNHEALTHY_FAILURES:
        return "customers wait much longer than usual"
    return failing_orders(state.users.failed_rate)  # as in the headline


def fix_changed(state: State) -> bool:
    """Did a later test of this case put another fix in the place of the first one?"""
    for event in reversed(state.events):
        if event.text in (FIX_CHANGED, CASE_BEGINS):
            return event.text == FIX_CHANGED
    return False


# ---------- The search for a hidden weakness ----------


def searching(state: State) -> bool:
    return state.discovery is not None and state.discovery.status in ("searching", "checking")


def search_is_newer(state: State) -> bool:
    """Is the search what was looked for last, and not the cause of an incident?"""
    if state.discovery is None or state.active_faults or trouble(state):
        return False
    if state.case is None or searching(state):
        return True
    kinds = [event.kind for event in state.events if event.kind in ("case", "discover")]
    return bool(kinds) and kinds[-1] == "discover"


def found_by_search(state: State) -> str:
    """What the search has found, or how far it is. Only for a state with a discovery."""
    search = state.discovery
    if search.status == "searching":
        if search.total is None:
            return SEARCH_STARTED
        done = 100 * search.tested // max(search.total, 1)
        return f"I have done {done} percent of my tests. {ASK_WHAT_WAS_FOUND}"
    if search.status == "checking":
        return f"I am testing the worst ones again. {ASK_WHAT_WAS_FOUND}"
    if search.status == "found":
        *others, last = map(fault_name, search.result.faults)
        found = f"{', '.join(others)} and {last} are harmless alone, but together they keep the "
        found += "shop down."
        if search.total is not None and search.tested < search.total:
            found = f"I had time for only {search.tested:,} of {search.total:,} tests: {found}"
        return f"{found} {RUN_IT if not search.result.ran else next_step(state)}"
    if search.status == "none":
        how_many, *found = _SENTENCE_END.split(search.text)
        said = f"{how_many.rstrip('.')}: {_sentence(' '.join(found[:1]))}"
        if len(found) > 1 and "still hurt" in found[1]:  # none of them is no praise for the shop
            said = f"{said.rstrip('.')}, but {found[1]}"
        return f"{said} {next_step(state)}"
    if search.status == "failed":
        return f"The search stopped with an error. {FIND_IT}"
    changed = search.text.startswith("The search stopped")  # and why, but not that you stopped it
    return f"{first(search.text, 1) if changed else 'The search was stopped.'} {FIND_IT}"


def proof_of_weakness(state: State) -> str:
    """What the longest test showed, if there is a result."""
    result = state.discovery.result
    return first(result.text) if result is not None else found_by_search(state)


def was_run_last(state: State, parts: list[str]) -> bool:
    """Were these the last problems that hit the shop? The storm brings its false log line along."""
    texts = [e.text for e in state.events if e.kind in ("fault", "planted")]
    # Nothing left of any of them: so much has happened since that the list forgot it.
    return not texts or texts[-len(parts) :] == parts


def _end_soon(state: State) -> bool:
    ends = [fault.ends_in_s / state.speed for fault in state.active_faults]
    return bool(ends) and max(ends) <= SOON_S


def _promised(state: State) -> bool:
    """Was somebody told to wait for a test, and is that still to come?"""
    kinds = [event.kind for event in state.events if event.kind in ("wait", "case", "fix")]
    return bool(kinds) and kinds[-1] == "wait"


def looked_into(state: State) -> str:
    """The answer to "find the cause" or "save it". The server decides whether to wait first."""
    case = state.case
    status = None if case is None else case.status
    if status not in ("investigating", "awaiting_approval", "recovering", "watching") or (
        status == "awaiting_approval" and case.proposal.status in ("declined", "expired")
    ):  # nothing has begun
        if not state.running:
            return where_we_are(state)
        ends_s = max((fault.ends_in_s for fault in state.active_faults), default=0.0)
        return problems_end(ends_s / state.speed, status == "recovered")
    if status == "investigating" and case.proposal is not None:
        ran_out = case.proposal.status == "expired"
        why = "The last offer ran out" if ran_out else "The last fix was declined"
        return f"{why}, so I am testing again. Ask me in a moment: what now?"
    return findings(case)


def next_step(state: State) -> str:
    """The one thing that helps now, as one sentence. It never does anything."""
    case = state.case
    status = None if case is None else case.status
    if status == "awaiting_approval" and case.proposal.status == "pending":
        what = "Another fix works best by now" if fix_changed(state) else "I have a tested fix"
        return f"{what}: say apply it to hear it."
    if status == "investigating":
        return "I am looking for a fix, so ask me again in a moment."
    if searching(state) and not trouble(state):  # it goes on while the shop is paused
        return "I am looking for a hidden weakness, so ask me in a moment: what did you find?"
    if not state.running:
        return "Say go on."
    if status == "awaiting_approval" and case.proposal.status == "stale":
        return "I am testing the fixes again, so ask me again in a moment."
    if status == "watching":
        return "The fix is in, so ask me: is it fixed?"
    if status == "recovering":
        return "It is getting well by itself, so just wait a moment."
    if status == "no_fix":
        return "I found no fix, so say start over for a fresh shop."
    if state.active_faults and status == "recovered" and state.users.failed_rate < 0.5:
        # Most orders get through this time, so the fix may be enough once the problems are over.
        return "The problems still go on, so ask me in a moment: is it fixed?"
    if trouble(state):
        if not _end_soon(state):
            return SAVE_IT
        if status == "recovered":
            return "The problems end soon, so ask me then: is it fixed?"
        # A new incident is looked at by itself, and an old one if somebody asked for it.
        by_itself = status in (None, "closed") or _promised(state)
        return LOOK_AFTER if by_itself else SAVE_IT_SOON
    if state.active_faults:
        return WHEN_IT_FAILS
    if search_is_newer(state) and state.discovery.result and not state.discovery.result.ran:
        return f"I found a hidden weakness: {_sentence(RUN_IT)}"
    if status == "recovered":
        return "Say break it again to try the fix."
    return "Say break it."


def after_a_break(state: State) -> str:
    """The next step, just after the shop was broken. A fix that waited is out of date by now."""
    status = None if state.case is None else state.case.status
    if status in ("watching", "recovered"):
        return "Ask me in a moment: is it fixed?"
    if status == "no_fix" or not state.running:
        return next_step(state)
    return "Say save it in a moment." if trouble(state) else WHEN_IT_FAILS


def where_we_are(state: State) -> str:
    """How the shop is, and the one next step."""
    now = trouble(state)
    if not state.running:
        how = f"The shop is paused, and {now}." if now else "The shop is paused."
    elif now:
        how = f"Right now {now}."
    else:
        how = "Customers can still order." if state.active_faults else SERVED
    return f"{how} {next_step(state)}"


def greeting(state: State) -> str:
    now = trouble(state)
    where = f"where {now}" if now else "a pretend shop that you can break"
    return f"This is Blackbox, {where}. {next_step(state)}"


def went_wrong(state: State) -> str:
    case = state.case
    if case is None or case.status in ("investigating", "failed") or not case.summary:
        return where_we_are(state)
    return f"{first(case.summary, 1)} {next_step(state)}"


def nothing_to_fix(state: State, sick: bool) -> str:
    """There is nothing to investigate yet. `sick` is true if some part is already in trouble."""
    if state.running and (sick or trouble(state)):
        return TOO_EARLY
    return where_we_are(state) if state.active_faults or not state.running else NOTHING_BROKEN


def no_case(state: State) -> str:
    broken = trouble(state) or state.active_faults
    how = "I have not looked for the cause yet." if broken else "Nothing is broken yet."
    return f"{how} {next_step(state)}"


def again(state: State) -> str:
    """Can it break again? Nobody can promise that it cannot. Measured, if it was."""
    if state.case is None or state.case.recovery is None:
        return f"It can break, because nothing is fixed yet. {next_step(state)}"
    return f"It can break again. {_with_the_fix(state)}"


def forecast(state: State) -> str:
    """For other questions about the future. A model never answers them."""
    fixed = state.case is not None and state.case.recovery is not None
    return f"{NO_FORECAST} {_with_the_fix(state) if fixed else next_step(state)}"


def breaks_since_the_fix(state: State) -> list[float]:
    """When somebody broke the shop after a fix was applied, oldest first."""
    if state.case is None or state.case.recovery is None:
        return []
    applied_s = state.case.recovery.applied_at_s
    return [e.t_s for e in state.events if e.kind == "fault" and e.t_s >= applied_s]


def _worst_since(state: State, since_s: float) -> float | None:
    """The highest share of customer orders that failed. None if the history is too short."""
    history = state.history
    if not history.t_s or history.t_s[0] > since_s:
        return None
    rows = zip(history.t_s, history.ok_rps, history.failed_rps, strict=True)
    shares = [
        failed / (ok + failed) for t_s, ok, failed in rows if t_s >= since_s and ok + failed > 0
    ]
    return max(shares, default=0.0)


def _with_the_fix(state: State) -> str:
    """How the shop did since a fix is in place."""
    recovery, now = state.case.recovery, trouble(state)
    storms = breaks_since_the_fix(state)
    if storms and now:
        return f"Right now, with the fix in place, {now}."
    if storms and not state.active_faults:
        worst = round(100 * (_worst_since(state, storms[-1]) or 0))
        if worst:
            return (
                f"Last time, up to {worst} percent of customer orders failed, and then the shop "
                "recovered by itself."
            )
    if recovery.status == "watching":
        return "I am still checking the fix."
    if recovery.status != "recovered":
        return "I have not seen this fix work in time yet."
    return "Some customer orders may still fail then, but the shop should recover by itself."


def _part(target: str) -> str:
    """A call belongs to the service that is called, not to the one that calls."""
    return target.split("->")[-1]


def _sentence(text: str) -> str:
    """The same words after an opening such as "No, "."""
    return text[:1].lower() + text[1:]


def _fix(proposal: Proposal) -> str:
    """Every change of the fix, as one part of a sentence."""
    return ", and ".join(_sentence(part) for part in proposal.text.split("; "))


def _checks(case: Case, status: str, ids: set[str] | None = None) -> list[Check]:
    return [
        check
        for check in case.checks
        if check.status == status and (ids is None or check.hypothesis_id in ids)
    ]


def findings(case: Case) -> str:
    if case.status == "investigating":
        return INVESTIGATING
    if case.status == "failed":
        return FAILED
    return first(case.summary) or STOPPED


def _statement(check: Check) -> str:
    """What was seen without a cause was seen in a replay, so say so."""
    if check.statement.startswith("Without "):
        return f"In a replay {_sentence(check.statement)}"
    return check.statement


def evidence(case: Case) -> str:
    """The strongest proof first: what keeps it down, then what started it."""
    if case.status in ("investigating", "failed") or not case.checks:
        return findings(case)
    named = _checks(case, "verified", set(case.sustaining)) or _checks(
        case, "verified", set(case.triggers)
    )
    if not named:
        return f"I could not prove a cause. {first(case.summary, 1)}"
    return first(f"{_statement(named[0])} {named[0].result}")


def suspect(case: Case, name: str) -> str | None:
    """Is this part of the shop to blame? None if it was never a suspect."""
    ids = {item.id for item in case.hypotheses if _part(item.target) == name}
    for status, opening in (("verified", "Proven"), ("unverified", "I could not prove it")):
        if found := _checks(case, status, ids):
            return first(f"{opening}: {_sentence(_statement(found[0]))}")
    found = _checks(case, "rejected", ids)
    for check in found:
        if check.reason == "not_needed":  # it was there, so "no" would say too much
            if check.statement.startswith("Not needed"):
                return first(check.statement)
            return first(f"It is not needed to explain it: {_sentence(check.statement)}")
    if found:
        return first(f"No: {_sentence(found[0].statement)}")
    return None


_NOW = {
    "healthy": "looks healthy",
    "degraded": "is struggling",
    "saturated": "is overloaded",
    "critical": "fails most of the time",
    "down": "is down",
}


def not_a_suspect(case: Case | None, name: str, status: str | None) -> str:
    """For a part that no test was about. `status` is None for the customers."""
    tested = case is not None and case.status not in ("investigating", "failed") and case.checks
    opening = "No test points to that." if tested else "I do not know that yet."
    return f"{opening} Right now {label(name)} {_NOW[status]}." if status else opening


def refused(code: str, state: State, proposal_id: str) -> str:
    """The answer to a yes that came too late. Nothing was changed."""
    case = state.case
    proposal = None if case is None else case.proposal
    if code == "proposal_expired" and (proposal is None or proposal.status == "expired"):
        return EXPIRED  # and nobody has started to test it again since
    if proposal is not None and (proposal.id, proposal.status) == (proposal_id, "declined"):
        return DECLINED_ON_SCREEN
    if proposal is not None and proposal.status == "pending":
        return STALE + TESTED_AGAIN
    testing = case is not None and (
        case.status == "investigating" or (proposal is not None and proposal.status == "stale")
    )
    if testing and case.status not in ("closed", "failed") and state.running:
        return STALE + TESTING_AGAIN
    return f"{STALE} {next_step(state)}"


def result(state: State) -> str:
    """The news that the tests are done. The fix itself is told when somebody asks for it."""
    case = state.case
    if case.status != "awaiting_approval":
        return options(state)
    if fix_changed(state):
        return f"{FIX_CHANGED} Say apply it."
    proven = case.triggers or case.sustaining
    return f"I found {'the cause and ' if proven else ''}a fix. Say apply it."


def options(state: State) -> str:
    """Only for a state with a case."""
    case, proposal = state.case, state.case.proposal
    if case.status in ("investigating", "failed") or not case.summary:
        return findings(case)
    if proposal is not None and proposal.status == "stale" and case.status == "awaiting_approval":
        if not state.running:
            return TEST_PAUSED
        return f"My last test is out of date.{TESTING_AGAIN}"
    if proposal is not None and proposal.status == "expired":
        return "My test of the fix is too old by now. Say save it to test again."
    if proposal is not None and proposal.status == "declined":
        return "That fix was declined. Say save it to test again."
    if proposal is not None and proposal.status == "pending":
        opening = "By now another fix" if fix_changed(state) else "This fix"
        return f"{opening} works best on a copy: {_fix(proposal)}. If you want it, say apply it."
    if case.status == "no_fix":
        tested = any(experiment.purpose == "fix" for experiment in case.experiments)
        why = "None of the fixes that I tested helps" if tested else "I could not prove the cause"
        return f"{why}, so I change nothing. Say start over for a fresh shop."
    if case.recovery is not None:
        return recovery(state)
    return f"No fix is waiting. {next_step(state)}"


def risk(state: State) -> str:
    """The downside of the fix that waits or is in place, in the words of the proposal."""
    if state.case is None:
        return no_case(state)
    proposal = state.case.proposal
    if proposal is None or proposal.status not in ("pending", "applied"):
        return options(state)
    head, *more = (_sentence(part) for part in _SENTENCE_END.split(proposal.risk))
    also = ", and ".join(part.rstrip(".") for part in more)
    return f"The downside, in the simulated shop only: {head}" + (f" Also, {also}." if also else "")


def applied(state: State) -> str:
    return APPLIED if state.running else APPLIED_PAUSED


def read_back(proposal: Proposal, or_start_over: bool = False, changed: bool = False) -> str:
    """Exactly what a yes would do. It must be heard to the end before a yes counts."""
    opening = "The fix has changed. In" if changed else "The fix, in"
    return (
        f"{opening} the simulated shop: {_fix(proposal)}. "
        + ("For a fresh shop instead, say start over; or do" if or_start_over else "Do")
        + " you approve?"
    )


def not_understood(state: State) -> str:
    """For words that are no command and no question: what helps now, without waiting for an AI."""
    return f"I did not get that. {next_step(state)}"


def _seconds(value: float) -> str:
    return f"{value:g} second{'' if value == 1 else 's'}"


def _since_the_break(state: State, broken_s: float) -> str:
    """Is it fixed, after somebody broke it again? Only for a shop that serves its customers now."""
    if state.active_faults:
        return (
            "Customers can still order, but the problems still go on. "
            "Ask me in a moment: is it fixed?"
        )
    share = _worst_since(state, broken_s)
    if share is None:
        return "It was broken again since the fix. The shop works normally now."
    if round(100 * share) == 0:
        few = "almost no" if share else "no"
        return f"This time, {few} customer orders failed. The shop works normally."
    return (
        f"This time, up to {round(100 * share)} percent of customer orders failed. "
        "Then the shop recovered by itself."
    )


def recovery(state: State) -> str:
    """Is it fixed? What customers go through now comes first: a verdict is about an earlier moment.

    From the live shop, never from a copy.
    """
    now = trouble(state)
    watch = None if state.case is None else state.case.recovery
    if watch is None:
        return f"Not yet: {now}. {next_step(state)}" if now else where_we_are(state)
    if watch.status == "watching":
        if not state.running:
            return WATCH_PAUSED
        so_far = f"Not yet: {now}." if now else "It works so far, but I am still checking."
        return f"{so_far} Ask me again in a moment."
    if now is not None and (watch.status == "recovered" or watch.actual_s is not None):
        return f"Not now: {now}. {next_step(state)}"  # it had recovered, so this is new
    if now is not None:
        return f"{first(watch.text, 1)} {next_step(state)}"
    breaks = breaks_since_the_fix(state)
    if breaks and (watch.status == "recovered" or watch.actual_s is not None):
        return _since_the_break(state, breaks[-1])  # the verdict is about an earlier recovery
    forgotten = bool(state.events) and state.events[0].t_s > watch.applied_at_s
    if forgotten and (watch.status == "recovered" or watch.actual_s is not None):
        # The list of events is short: it may have been broken again, so this gives no time.
        return "It recovered after the fix. The shop works normally now."
    if watch.status == "recovered":
        took, said = _seconds(watch.actual_s or 0), _seconds(watch.predicted_s)
        return f"The shop works again. It took {took}, and my test had said {said}."
    if watch.actual_s is None and watch.text.startswith("It did not recover"):
        return TOO_SLOW  # the check calls it late only after it has seen it served for a while
    return f"{first(watch.text, 1)} {SERVED}"


def focus(case: Case) -> list[str]:
    """The services that the proven causes are about."""
    causes = {*case.triggers, *case.sustaining}
    return [_part(hypothesis.target) for hypothesis in case.hypotheses if hypothesis.id in causes]


def digest(state: State) -> dict | None:
    """What a model may know about the case when it answers a free question. No log text."""
    case = state.case
    if case is None:
        return None
    names = {hypothesis.id: hypothesis.text for hypothesis in case.hypotheses}
    proposal = case.proposal
    rejected: dict[bool, list[str]] = {True: [], False: []}
    for check in _checks(case, "rejected"):
        text = f"{names[check.hypothesis_id]}: {check.statement}"
        rejected[check.reason == "not_needed"].append(text)
    return {
        "status": case.status,
        "summary": case.summary,
        "proven": [
            f"{names[c.hypothesis_id]}: {_statement(c)} {c.result}"
            for c in _checks(case, "verified")
        ],
        "ruled_out": rejected[False],
        "there_but_not_needed_to_explain_it": rejected[True],
        "not_proven": [names[c.hypothesis_id] for c in _checks(case, "unverified")],
        "fix": None
        if proposal is None
        else {
            "text": proposal.text,
            "why": proposal.why,
            "risk": proposal.risk,
            "status": proposal.status,
        },
        "recovery": None if case.recovery is None else recovery(state),
        "limits": case.limits,
    }


def ruled_out(case: Case) -> set[str]:
    """Labels of parts that were suspects and are not part of any proven cause."""
    targets = {hypothesis.id: _part(hypothesis.target) for hypothesis in case.hypotheses}
    proven = {targets[c.hypothesis_id] for c in _checks(case, "verified")}
    rejected = {targets[c.hypothesis_id] for c in _checks(case, "rejected")}
    return {label(name).lower() for name in rejected - proven}
