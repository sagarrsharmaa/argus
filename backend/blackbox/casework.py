"""The case file of one run: when to investigate, what a person decided, and whether it helped.

The investigator works in the background and only gets measurements and copies of the shop. If it
fails or comes too late, the shop goes on. The one change to the live shop is in `approve`.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from blackbox import catalog, investigator
from blackbox.case import AiUsed, Case, Proposal, Step
from blackbox.investigator import check_recovery, is_stale, watch
from blackbox.lab import Lab
from blackbox.live import LiveShop, Tick, shop_config
from blackbox.llm import Provider
from blackbox.metrics import UNHEALTHY_FAILURES, UNHEALTHY_SLOWDOWN
from blackbox.recorder import OFF_S, SETTLED_S, Recorder, Telemetry

UNDECIDED = ("investigating", "awaiting_approval", "no_fix", "recovering")  # nothing was applied
SEEN_S = OFF_S + 1.0  # after this long the measurements show what was broken
# The verdict is "not_recovered" in both cases, because the check was not passed.
BROKEN_AGAIN = "Broken again before we could tell."
MAX_RENEWALS = 10  # how often an offer that ran out is tested again without being asked
CASE_BEGINS = "The investigation begins."
FIX_CHANGED = "After more tests, another fix works best."
NO_TEST_NEEDED = "The shop recovered by itself, so no test is needed."

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Detective:
    """The investigator as it is used here, so that a test can put another in its place."""

    provider: Provider | None = None
    investigate: Callable[
        [Telemetry, Callable[[], Lab], Provider | None, Callable[[Step], None]], Awaitable[Case]
    ] = investigator.investigate
    retest: Callable[[Case, Telemetry, Lab], Case] = investigator.retest
    explain: Callable[[Case, Provider | None], Awaitable[Case]] = investigator.explain
    # The slow part, after the first case can already be decided. None for a test without it.
    second_opinion: (
        Callable[[Case, Telemetry, Callable[[], Lab], Provider | None], Awaitable[Case]] | None
    ) = investigator.second_opinion


class NoIncident(Exception):
    """Customers are served, so there is nothing to investigate."""


class ProposalError(Exception):
    """The decision does not count and nothing was changed. The message is safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _stale() -> ProposalError:
    return ProposalError(
        "stale_proposal", "This fix no longer fits what is happening. Nothing was changed."
    )


def _expired() -> ProposalError:
    return ProposalError("proposal_expired", "This offer ran out. Nothing was changed.")


def _suffer(telemetry: Telemetry) -> bool:
    """Right now. An incident stays open for a while after customers are served again."""
    users = telemetry.samples[-1].users
    failing = users.failed_rps >= UNHEALTHY_FAILURES * (users.failed_rps + users.ok_rps)
    slow = users.latency_ms >= UNHEALTHY_SLOWDOWN * telemetry.normal_latency_ms
    return failing or slow


class Casework:
    def __init__(
        self,
        shop: LiveShop,
        run_id: str,
        detective: Detective | None,
        tell: Callable[[str, str], None],
        changed: Callable[[], object],
        watched: Callable[[], bool] = lambda: False,
        speed: float = 4.0,
    ) -> None:
        """`tell` adds an event. `changed` is called when the case changed between two steps.
        `watched` tells whether anybody is looking: only then is an old offer tested again.
        `speed` is how many seconds pass in the shop in one real second."""
        self.case: Case | None = None
        self.recorder = Recorder(shop_config(), run_id, shop.tick_s)
        self._shop = shop
        self._run_id = run_id
        self._detective = detective
        self._tell = tell
        self._changed = changed
        self._watched = watched
        self._speed = speed
        self._look_at_s: float | None = None  # somebody asked, and was told to wait until then
        self._reported_s: float | None = None  # the last recovery that the case has told about
        self._task: asyncio.Task[None] | None = None
        self._testing = False  # a result is on its way
        self._renewals = 0  # since the case began or a person asked for a test
        self._renewing = False  # the test on its way is only because an offer ran out
        self._onset_s: float | None = None  # of the incident that the case is about
        self._cases = self._proposals = self._revision = 0
        self._applied: set[tuple[str, int]] = set()
        self._broken_s: float | None = None  # when somebody last broke the shop
        self._problem_ends: list[float] = []  # of those that went on when the fix was applied
        self._tested_s = 0.0  # from when the shop was that the last tests ran on

    def broken(self) -> None:
        """Somebody broke the shop just now. The investigator is not told: this only decides
        which tests and checks do not count any more."""
        self._broken_s = self._shop.time_s
        if self._look_at_s is not None:
            self._look_after(self._problems_left_s())
        if self.case is not None and self.case.status == "watching":
            self._conclude(BROKEN_AGAIN)

    # ---------- What was measured ----------

    def record(self, ticks: Sequence[Tick]) -> None:
        for tick in ticks:
            news = self.recorder.add(tick.t_s, tick.users, tick.services, tick.edges, tick.changes)
            if news == "recovered":
                self._close()

    def review(self) -> None:
        """Judge a fix, start by itself when it is time, and test again if the shop changed.

        An error here ends the case, not the shop.
        """
        if self._detective is None:
            return
        try:
            self._review()
        except Exception:
            log.exception("the case could not be reviewed")
            self.stop()
            if self.case is not None:
                self._mark_failed()

    def _review(self) -> None:
        if self.case is not None and self.case.status == "watching":
            self._watch()
            return
        if self._look_at_s is not None:
            self._keep_the_promise()
            return
        if self.recorder.should_start:
            telemetry = self.recorder.telemetry()
            if telemetry.onset_s != self._onset_s and _suffer(telemetry):
                self._start(telemetry)
                return
        case = self.case
        if case is None or self._testing:
            return
        offer = None if case.proposal is None else case.proposal.status
        # It may have run out before anybody was there to see it.
        ran_out = case.status == "awaiting_approval" and offer == "expired" and self._may_renew()
        if not ran_out and not self._depends_on_now(case):
            return
        if self._just_broken():
            if offer == "pending":
                self._mark("stale")
            return
        telemetry = self.recorder.telemetry()
        if ran_out:
            self._renew(telemetry)
        elif offer == "stale" or self._outdated(telemetry):
            self._test_again(telemetry)
        elif case.proposal is not None and telemetry.now_s >= case.proposal.expires_at_s:
            if self._may_renew():
                self._renew(telemetry)
            else:
                self._mark("expired")

    def _keep_the_promise(self) -> None:
        """Somebody was told to wait, so nothing else starts by itself before this one test."""
        if self._shop.time_s < self._look_at_s:
            return
        if not self.recorder.incident_open:
            self._look_at_s = None
            if self.recorder.telemetry().recovered_s != self._reported_s:
                self._tell("case", NO_TEST_NEEDED)
        elif _suffer(telemetry := self.recorder.telemetry()):
            self._begin(telemetry)
        # Else customers are served, but not yet for long enough to say that it is over.

    def _may_renew(self) -> bool:
        return self._renewals < MAX_RENEWALS and self._watched()

    def _renew(self, telemetry: Telemetry) -> None:
        """An offer ran out and nobody has decided: test it again without being asked. The old
        offer is dead from now on, and the new one gets its own id and revision."""
        self._renewals += 1
        self._mark("stale")
        self._test_again(telemetry)
        self._renewing = True

    @staticmethod
    def _depends_on_now(case: Case) -> bool:
        if case.status == "awaiting_approval":
            return case.proposal.status in ("pending", "stale")
        return case.status in ("no_fix", "recovering")

    def _just_broken(self) -> bool:
        """The measurements do not show it yet, so testing now would be too early."""
        return self._broken_s is not None and self._shop.time_s - self._broken_s < SEEN_S

    def _outdated(self, telemetry: Telemetry) -> bool:
        """The shop is not the one that was tested any more."""
        broken = self._broken_s is not None and self._broken_s >= self._tested_s
        return broken or is_stale(self.case, telemetry)

    # ---------- What a person can ask for ----------

    def investigate(self, may_wait: bool = False) -> None:
        """Repeating it changes nothing while an answer waits or is on its way.

        With `may_wait`, problems that end soon are waited for: tests in the middle of them find a
        bigger fix, which is out of date a moment later. Raises NoIncident.
        """
        if self._detective is None:
            raise RuntimeError("this shop has no investigator")
        if self._has_answer():
            return
        if not self.recorder.incident_open:
            raise NoIncident
        if may_wait and self._wait_for_the_end():
            return
        self._begin(self.recorder.telemetry())

    def _has_answer(self) -> bool:
        """It waits for a decision, or is on its way."""
        case = self.case
        return case is not None and (
            self._testing
            or case.status in ("recovering", "watching")
            or (case.status == "awaiting_approval" and self._depends_on_now(case))
        )

    def _wait_for_the_end(self) -> bool:
        """Whether all problems end by themselves so soon that a test now is not worth it. Only
        people are told: the investigator still learns nothing about problems that were put in."""
        left_s = self._problems_left_s()
        if not 0 < left_s <= catalog.SOON_S * self._speed:
            return False
        if self._look_at_s is None:
            fixed = self.case is not None and self.case.status == "recovered"
            self._tell("wait", catalog.problems_end(left_s / self._speed, fixed))
        self._look_after(left_s)
        return True

    def _problems_left_s(self) -> float:
        return max((item.ends_in_s for item in self._shop.active()), default=0.0)

    def _look_after(self, left_s: float) -> None:
        """When the problems are over and the measurements have settled."""
        self._look_at_s = self._shop.time_s + left_s + SETTLED_S + OFF_S

    def _begin(self, telemetry: Telemetry) -> None:
        self._look_at_s = None
        self._renewals = 0
        same_incident = telemetry.onset_s == self._onset_s
        if same_incident and self.case.status == "awaiting_approval":
            # It was declined or ran out, but the cause is known.
            case = self.case
            self._test_again(telemetry)
            self.case = case.model_copy(update={"status": "investigating"})
        else:
            self._start(telemetry)

    def approve(self, proposal_id: str, run_id: str, revision: int) -> None:
        """Make exactly the changes of this proposal, once. Raises ProposalError.

        Nothing here awaits, so nothing can happen between the checks and the change.
        """
        if run_id == self._run_id and (proposal_id, revision) in self._applied:
            return
        proposal = self._open_offer(proposal_id, run_id, revision)
        telemetry = self.recorder.telemetry()
        if self._outdated(telemetry):
            if self._just_broken():
                self._mark("stale")  # `review` tests again when there is something to see
            else:
                self._test_again(telemetry)
            raise _stale()
        self._problem_ends = [self._shop.time_s + item.ends_in_s for item in self._shop.active()]
        self._shop.apply(proposal.changes)
        self._applied.add((proposal.id, proposal.revision))
        self._mark(
            "applied", status="watching", recovery=watch(proposal, round(self._shop.time_s, 3))
        )
        self._tell("fix", f"Approved and applied: {proposal.text}.")

    def decline(self, proposal_id: str, run_id: str, revision: int) -> None:
        """Raises ProposalError."""
        if self._offer_is(proposal_id, run_id, revision, "declined"):
            return
        self._open_offer(proposal_id, run_id, revision)
        self._mark("declined")
        self._tell("fix", "The fix was declined. Nothing was changed.")

    def _offer_is(self, proposal_id: str, run_id: str, revision: int, status: str) -> bool:
        offer = None if self.case is None else self.case.proposal
        return offer is not None and (offer.id, offer.run_id, offer.revision, offer.status) == (
            proposal_id,
            run_id,
            revision,
            status,
        )

    def _open_offer(self, proposal_id: str, run_id: str, revision: int) -> Proposal:
        if self._offer_is(proposal_id, run_id, revision, "expired"):
            raise _expired()
        if not self._offer_is(proposal_id, run_id, revision, "pending"):
            raise _stale()
        proposal = self.case.proposal
        if self.case.status != "awaiting_approval":
            raise _stale()
        if self._shop.time_s >= proposal.expires_at_s:
            self._mark("expired")
            raise _expired()
        return proposal

    # ---------- The detective at work ----------

    def stop(self) -> None:
        """Drop what is still being worked on, and whatever comes of it."""
        if self._task is not None:
            self._task.cancel()
        self._task, self._testing = None, False

    def _start(self, telemetry: Telemetry) -> None:
        self._cases += 1
        self._renewals = 0
        self._look_at_s = None
        self._onset_s = telemetry.onset_s
        self.case = self._blank(telemetry)
        self._tell("case", CASE_BEGINS)
        self._launch(lambda: self._investigation(telemetry), telemetry)

    async def _investigation(self, telemetry: Telemetry) -> Case:
        task = asyncio.current_task()

        def emit(step: Step) -> None:
            if self._task is task and self._testing:
                self.case = self.case.model_copy(update={"steps": [*self.case.steps, step]})
                self._changed()

        detective = self._detective
        return await detective.investigate(telemetry, self._shop.lab, detective.provider, emit)

    def _test_again(self, telemetry: Telemetry) -> None:
        case = self.case
        if case.proposal is not None and case.proposal.status == "pending":
            self._mark("stale")
        lab = self._shop.lab()
        self._launch(lambda: asyncio.to_thread(self._detective.retest, case, telemetry, lab))

    def _launch(self, work: Callable[[], Awaitable[Case]], for_ai: Telemetry | None = None) -> None:
        """With `for_ai`, the AI looks at the case too, once it can already be decided."""
        self.stop()
        self._testing, self._renewing = True, False
        self._tested_s = self._shop.time_s
        self._task = asyncio.create_task(self._finish(work, for_ai))

    async def _finish(self, work: Callable[[], Awaitable[Case]], for_ai: Telemetry | None) -> None:
        task = asyncio.current_task()
        try:
            case = await work()
        except Exception:
            log.exception("the investigation failed")
            case = None
        if self._task is not task:
            return  # stopped, or something newer is on its way
        self._testing = False
        if case is None:
            self._mark_failed()
            self._changed()
            return
        self._take(case)
        self._changed()
        if for_ai is not None:
            await self._second_opinion(task, for_ai)
            if self.case.explanation_by != "ai":  # the second opinion may have brought the words
                await self._explain(task)

    async def _second_opinion(self, task: asyncio.Task[None] | None, telemetry: Telemetry) -> None:
        """Take what the AI adds, unless somebody has decided or the shop has changed meanwhile."""
        detective, revision = self._detective, self._revision
        if detective.second_opinion is None or not self._open_to_a_second_opinion():
            return
        try:
            new = await detective.second_opinion(
                self.case, telemetry, self._shop.lab, detective.provider
            )
        except Exception:
            log.exception("the second opinion failed")
            return
        if self._task is not task or self._revision != revision:
            return  # something newer is there
        if not self._open_to_a_second_opinion() or self._outdated(self.recorder.telemetry()):
            return
        if new.status not in ("awaiting_approval", "no_fix"):
            return
        old = self.case.proposal
        if self._is_same_offer(old, new.proposal):
            # What was read aloud or is on the screen stays valid.
            ours = {"id": self.case.id, "run_id": self._run_id, "revision": revision}
            offer = new.proposal
            if offer is not None:
                ids = {"id": old.id, "run_id": old.run_id, "revision": old.revision}
                offer = offer.model_copy(update=ids)
            self.case = new.model_copy(update=ours | {"proposal": offer})
        else:
            self._take(new)
        self._changed()

    def _open_to_a_second_opinion(self) -> bool:
        """Nobody has decided, and the offer still counts."""
        if self.case.status == "no_fix":
            return True
        return self.case.status == "awaiting_approval" and self.case.proposal.status == "pending"

    @staticmethod
    def _is_same_offer(old: Proposal | None, new: Proposal | None) -> bool:
        if old is None or new is None:
            return old is new
        return (old.changes, old.text) == (new.changes, new.text)

    async def _explain(self, task: asyncio.Task[None] | None) -> None:
        """Better words for a case that can already be decided. Only the words are taken."""
        revision = self._revision
        try:
            case = await self._detective.explain(self.case, self._detective.provider)
        except Exception:
            log.exception("the explanation failed")
            return
        if self._task is task and self._revision == revision and case.explanation_by == "ai":
            words = {"explanation": case.explanation, "explanation_by": "ai"}
            self.case = self.case.model_copy(update=words)
            self._changed()

    def _take(self, new: Case) -> None:
        """Ids and revisions are given here, so that no decision can ever fit two proposals."""
        self._revision += 1
        ours = {"run_id": self._run_id, "revision": self._revision}
        old, proposal = self.case.proposal, new.proposal
        if proposal is not None:
            self._proposals += 1
            proposal = proposal.model_copy(update=ours | {"id": f"P-{self._proposals}"})
        self.case = new.model_copy(update=ours | {"id": f"I-{self._cases}", "proposal": proposal})
        if new.status == "awaiting_approval":
            if old is not None and old.text != proposal.text:
                self._tell("case", FIX_CHANGED)
            elif not self._renewing:  # the same offer again is no news
                self._tell(
                    "case", "Fixes were tested on copies. The best one waits for a decision."
                )
        elif new.status == "no_fix":
            self._tell("case", "The investigation is over. There is no fix to offer.")

    def _mark_failed(self) -> None:
        if self.case.status in (*UNDECIDED, "watching"):
            if self.case.proposal is not None and self.case.proposal.status == "pending":
                self._mark("stale")
            self.case = self.case.model_copy(update={"status": "failed"})
            self._tell("case", "The investigation stopped with an error. The shop goes on.")

    # ---------- How it ends ----------

    @property
    def fix_worked(self) -> bool:
        """The shop recovered after the fix, in time, and nobody has broken it since. If a problem
        ended before it recovered, that may have been the reason, so the fix gets no credit."""
        if self.case is None or self.case.status != "recovered":
            return False
        recovery = self.case.recovery
        if recovery.actual_s is None:
            return False
        if self._broken_s is not None and self._broken_s >= recovery.applied_at_s:
            return False
        # The recovery is known to the second only: it may have begun at the end of that second.
        recovered_s = recovery.applied_at_s + recovery.actual_s + 1
        return all(end_s > recovered_s for end_s in self._problem_ends)

    def _watch(self) -> None:
        recovery = check_recovery(self.case.recovery, self.recorder.telemetry())
        self.case = self.case.model_copy(update={"recovery": recovery, "status": recovery.status})
        if recovery.status != "watching":
            self._tell("case", recovery.text)

    def _conclude(self, text: str, **update: object) -> None:
        """The check of a fix is over, and it was not passed."""
        recovery = self.case.recovery.model_copy(
            update={"status": "not_recovered", "text": text, **update}
        )
        self.case = self.case.model_copy(update={"status": "not_recovered", "recovery": recovery})
        self._tell("case", text)

    def _served_too_late(self) -> None:
        """Customers are served again after a check that was not passed."""
        recovery, again = self.case.recovery, "Customers are served again by now."
        if again in recovery.text or recovery.actual_s is not None:
            return  # told before, and this was the end of a later incident
        self._reported_s = self.recorder.telemetry().recovered_s
        if self._broken_s is not None and self._broken_s >= recovery.applied_at_s:
            broken = recovery.text.startswith(BROKEN_AGAIN)
            self._conclude(f"{BROKEN_AGAIN if broken else 'It did not recover in time.'} {again}")
            return
        after_s = round(self.recorder.telemetry().recovered_s - recovery.applied_at_s, 1)
        self._conclude(
            f"It recovered late, {after_s:g} seconds after the change. "
            f"The limit was {recovery.deadline_s:g} seconds.",
            actual_s=after_s,
        )

    def _close(self) -> None:
        """Customers are served again."""
        if self.case is not None and self.case.status == "not_recovered":
            self._served_too_late()
            return
        if self.case is None or self.case.status not in UNDECIDED:
            return  # nothing is open
        self.stop()
        if self.case.proposal is not None and self.case.proposal.status == "pending":
            self._mark("stale")
        self.case = self.case.model_copy(update={"status": "closed"})
        self._reported_s = self.recorder.telemetry().recovered_s
        self._tell("case", "Customers are served again without a change. The case is closed.")

    def _mark(self, proposal_status: str, **update: object) -> None:
        proposal = self.case.proposal.model_copy(update={"status": proposal_status})
        self.case = self.case.model_copy(update={"proposal": proposal, **update})

    def _blank(self, telemetry: Telemetry) -> Case:
        self._revision += 1
        return Case(
            id=f"I-{self._cases}",
            run_id=self._run_id,
            revision=self._revision,
            status="investigating",
            onset_s=telemetry.onset_s,
            measured_until_s=telemetry.now_s,
            ai=AiUsed(ai=False, model=None, label="No AI answer yet"),
            strategy="",
            summary="",
            explanation="",
            explanation_by="rules",
            steps=[],
            evidence=[],
            hypotheses=[],
            checks=[],
            replay=None,
            triggers=[],
            sustaining=[],
            nodes=[],
            edges=[],
            experiments=[],
            tested=0,
            rejected=0,
            proposal=None,
            recovery=None,
            conditions=[],
            limits=[],
        )
