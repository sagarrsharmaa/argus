"""Tests every suspect. Verdicts come from experiments and measurements, never from an opinion.

What started it is tested in a replay: the measured inputs in a fresh shop, with one left out.
What keeps it down is tested on a copy of the shop as it is now, by changing one thing.
"""

from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from blackbox.case import (
    CausalEdge,
    CausalNode,
    Check,
    Experiment,
    Hypothesis,
    HypothesisKind,
    Outcome,
    ReplayFit,
    SettingChange,
)
from blackbox.catalog import label
from blackbox.config import USERS
from blackbox.evidence import MANY_RETRIES, Picture, number, place
from blackbox.lab import WINDOW_S, Lab
from blackbox.metrics import UNHEALTHY_FAILURES, UNHEALTHY_SLOWDOWN
from blackbox.recorder import ConfigChange, Disturbance, Sample, Telemetry, as_measured

FIT_PCT = 5.0  # the replay may differ this much in failed requests
FIT_S = 5.0  # and this much in the moment it began
PREVENTS = 50.0  # a cause is needed if this share of the damage does not happen without it
SLACK_S = 0.5  # the start of an input is only known this well
AFTER_S = 180.0  # what comes later than this after the incident began is not judged in a replay
AHEAD_S = 60.0  # how long a replay goes on when a condition is ended now
EARLY_S = 10.0  # an incident younger than this may not be explained for that reason alone
LARGER = 2
UNEXPLAINED = (
    "Not explained: a replay of what was measured does not behave like the real incident. "
    "Something is missing, or was not measured exactly enough."
)
UNLIKE = (
    "Not explained: the replay looks like the real incident so far, but from now on it behaves "
    "differently from a copy of the real shop. So nothing is concluded from it."
)
TOO_EARLY = (
    "Too early to tell: the trouble has only just begun, and a replay of what was measured does "
    "not behave like it yet."
)

Cause = Disturbance | ConfigChange
Key = tuple[HypothesisKind, str]
Say = Callable[..., None]


@dataclass(frozen=True)
class Needed:
    """Which causes the damage needs: every one in `all`, and any single one in `either`.

    `complete`: these are enough. If not, some mix of the others is needed as well.
    """

    all: frozenset = frozenset()
    either: frozenset = frozenset()
    complete: bool = False


def find_needed[T: Hashable](
    causes: Sequence[T],
    damage: Callable[[frozenset], float],
    in_time: Callable[[frozenset], bool] = lambda kept: True,
) -> Needed:
    """`damage` says how bad it gets with only these causes, and `in_time` whether that begins when
    the real trouble did. Leave each one out in turn."""
    everything = frozenset(causes)
    much = damage(everything) * (1 - PREVENTS / 100)
    if much <= 0:
        return Needed()

    def enough(kept: frozenset) -> bool:
        return damage(kept) > much and in_time(kept)

    needed = frozenset(c for c in causes if damage(everything - {c}) <= much)
    if needed and (needed == everything or enough(needed)):
        return Needed(needed, complete=True)
    either = frozenset(c for c in causes if c not in needed and enough(needed | {c}))
    return Needed(needed, either, complete=bool(either))


def started_until(onset_s: float, later: Iterable[float], until_s: float) -> float:
    """What started an incident is judged up to the moment when the next cause began. The first
    seconds always count, as too little happens in less time."""
    return min(until_s, max(onset_s + EARLY_S, min(later, default=until_s)))


@dataclass
class Findings:
    checks: list[Check] = field(default_factory=list)
    experiments: list[Experiment] = field(default_factory=list)
    replay: ReplayFit | None = None
    triggers: list[str] = field(default_factory=list)
    sustaining: list[str] = field(default_factory=list)
    recovers_alone: bool = False
    too_early: bool = False
    more_needed: bool = False  # the proven triggers are not enough, and nobody knows what else was
    nodes: list[CausalNode] = field(default_factory=list)
    edges: list[CausalEdge] = field(default_factory=list)


def key_of(cause: Cause) -> Key:
    return ("config_change" if isinstance(cause, ConfigChange) else cause.kind, cause.target)


def start_of(cause: Cause) -> float:
    return cause.t_s if isinstance(cause, ConfigChange) else cause.start_s


def related(one: str, other: str) -> bool:
    """The same part, or a call and one of its ends."""
    if one == other:
        return True
    if ("->" in one) == ("->" in other):
        return False
    return bool(set(one.split("->")) & set(other.split("->")))


def resolve(kind: HypothesisKind, target: str, picture: Picture) -> str:
    """The part at which this kind of thing is measured. 'Lost calls at payments' is measured on
    the calls to payments, for example. An input that was off normal wins over a normal one."""
    off = [t for k, t in map(key_of, [*picture.disturbances, *picture.changes]) if k == kind]
    if kind == "traffic_surge":
        return USERS
    if kind == "retry_loop":
        calls = [e.key for e in picture.settings.edges if target in (e.key, e.callee)]
        return max(calls, key=lambda key: picture.retries[key], default=target)
    if kind == "capacity_shortage":
        return target.partition("->")[2] or target
    if target in off:
        return target
    known = [t for k, t in picture.levels if k == kind]
    close = [t for t in off if related(t, target)]
    close += [target] if target in known else []
    # A normal time on the way says nothing about a service whose own time nobody measured.
    if kind != "slow_component":
        close += [t for t in known if related(t, target)]
    return close[0] if close else target


def noun(kind: HypothesisKind, target: str) -> str:
    """The suspect inside a sentence."""
    where = place(target)
    return {
        "traffic_surge": "the extra customer requests",
        "slow_component": f"the slow {where}",
        "lost_calls": f"the lost {where}",
        "capacity_loss": f"the loss of workers at {where}",
        "pool_limit": f"the missing connections for {where}",
        "component_errors": f"the errors of {where}",
        "cache_misses": f"the forgetful {where}",
        "config_change": f"the changed settings of {where}",
        "retry_loop": f"the repeated {where}",
        "capacity_shortage": f"too few machines at {where}",
        "other": f"something else at {where}",
    }[kind]


def suspect(kind: HypothesisKind, target: str) -> str:
    """The suspect as a line of its own."""
    return _capital(clause(kind, target))


def clause(kind: HypothesisKind, target: str) -> str:
    """The suspect after a colon."""
    where = place(target)
    if kind == "retry_loop":
        caller, _, callee = target.partition("->")
        asks = (
            f"{label(caller)} keeps asking {label(callee)}" if callee else f"calls to {where} come"
        )
        return f"{asks} again, and that keeps the waiting line full"
    if kind == "capacity_shortage":
        return f"{where} has too few machines for what arrives now"
    return noun(kind, target).removeprefix("the ")


class Bench:
    """Runs experiments and files every one of them under a number. None is run twice."""

    def __init__(self, lab: Lab, telemetry: Telemetry, picture: Picture) -> None:
        self.experiments: list[Experiment] = []
        self._lab = lab
        self._t = telemetry
        self._done: dict[tuple, Experiment] = {}
        self.settings = as_measured(telemetry)
        onset_s = telemetry.onset_s or 0.0
        self.causes: list[Cause] = [*picture.disturbances, *picture.changes]
        starts = [start_of(cause) for cause in self.causes]
        # Settings changed before the replay begins are in force from its first moment on.
        self.since_s = max(picture.since_s, min([onset_s, *starts]))
        self.until_s = min(telemetry.now_s, onset_s + AFTER_S)

    def replay(
        self,
        purpose: str,
        name: str,
        causes: Sequence[Cause],
        extra: ConfigChange | None = None,
        until_s: float | None = None,
    ) -> Experiment:
        """The time since just before the incident, with only these causes."""
        until_s = self.until_s if until_s is None else until_s
        causes = [cause for cause in causes if start_of(cause) < until_s]
        changes = [c for c in causes if isinstance(c, ConfigChange)]
        added = extra and (extra.kind, extra.target)
        return self._file(
            ("replay", until_s, frozenset(map(_mark, causes)), added),
            "replay",
            purpose,
            name,
            until_s - self.since_s,
            lambda: self._lab.replay(
                [c for c in causes if isinstance(c, Disturbance)],
                self.settings,
                [*changes, extra] if extra else changes,
                since_s=self.since_s,
                until_s=until_s,
            ),
        )

    def documented(self, target: str, t_s: float) -> ConfigChange:
        """This part gets the settings again that it had before any change."""
        parts = {s.name: s for s in self.settings.services} | {
            e.key: e for e in self.settings.edges
        }
        settings = parts[target].model_dump(exclude={"name", "caller", "callee"})
        return ConfigChange(t_s, "rollback", target, settings)

    def go_on(
        self,
        name: str,
        ended: Sequence[Disturbance],
        undone: Sequence[str] = (),
        lines: Sequence[str] = (),
        ahead_s: float = AHEAD_S,
    ) -> Experiment:
        """Replay everything, then end these conditions now, undo these changes, empty these lines
        and see what comes next."""
        now_s = self._t.now_s
        causes: list[Cause] = [replace(c, end_s=now_s) if c in ended else c for c in self.causes]
        causes += [self.documented(target, now_s) for target in undone]
        return self._file(
            ("ahead", ahead_s, frozenset(map(_mark, ended)), tuple(undone), tuple(lines)),
            "replay",
            "diagnostic",
            name,
            ahead_s,
            lambda: self._lab.replay(
                [c for c in causes if isinstance(c, Disturbance)],
                self.settings,
                [c for c in causes if isinstance(c, ConfigChange)],
                since_s=self.since_s,
                until_s=now_s + ahead_s,
                judge_from_s=now_s,
                empty_line=lines,
            ),
        )

    def copy(
        self,
        purpose: str,
        name: str,
        changes: Sequence[SettingChange] = (),
        lines: Sequence[str] = (),
        **more: object,
    ) -> Experiment:
        """Two minutes from now on a copy of the shop as it is."""
        what = "|".join(f"{c.kind}:{c.target}:{c.changes}" for c in changes)
        return self._file(
            ("copy", purpose == "fix", what, tuple(lines)),
            "live_copy",
            purpose,
            name,
            WINDOW_S,
            lambda: self._lab.try_now(changes, lines),
            changes=list(changes),
            **more,
        )

    def _file(
        self,
        key: tuple,
        basis: str,
        purpose: str,
        name: str,
        window_s: float,
        run: Callable[[], Outcome],
        **more: object,
    ) -> Experiment:
        if key not in self._done:
            outcome = run()
            done = Experiment(
                id=f"X{len(self.experiments) + 1}",
                basis=basis,
                purpose=purpose,
                name=name,
                window_s=round(window_s, 1),
                outcome=outcome,
                prevented_pct=self._prevented(basis, purpose, outcome),
                holds=outcome.recovery_s is not None,
                **more,
            )
            self.experiments.append(done)
            self._done[key] = done
        return self._done[key]

    def _prevented(self, basis: str, purpose: str, outcome: Outcome) -> float | None:
        """Compared with the last experiment of its kind in which nothing was changed. That one
        covers the same time."""
        if purpose in ("baseline", "diagnostic") and basis == "replay":
            return None
        bases = [e for e in self.experiments if e.basis == basis and e.purpose == "baseline"]
        base = bases[-1] if bases else None
        if base is None or not damage(base.outcome, base.outcome):
            return None
        share = 1 - damage(outcome, base.outcome) / damage(base.outcome, base.outcome)
        return round(100 * min(1.0, max(0.0, share)), 1)


def damage(outcome: Outcome, base: Outcome) -> float:
    """Failed requests. If customers were only kept waiting, the time they were."""
    if base.failed_pct >= 100 * UNHEALTHY_FAILURES:
        return outcome.failed_pct
    return outcome.bad_s


def check_all(
    telemetry: Telemetry, picture: Picture, hypotheses: Sequence[Hypothesis], lab: Lab, say: Say
) -> tuple[Findings, Bench]:
    bench = Bench(lab, telemetry, picture)
    found = Findings()
    base = bench.replay("baseline", "Everything that was measured", bench.causes)
    fit = _fit(telemetry, bench, base.outcome)
    sustaining = _Sustaining(telemetry, picture, bench)
    if fit.fits and not sustaining.agrees_with_replay():
        fit = fit.model_copy(update={"fits": False, "text": UNLIKE})
    sustaining.fit = fit
    triggers = _Triggers(telemetry, picture, bench, fit)
    say(fit.text, "the replay is fed only with measurements")
    found.replay = fit
    found.too_early = fit.text == TOO_EARLY
    found.recovers_alone = sustaining.recovers_alone
    found.more_needed = triggers.more_needed
    for hypothesis in hypotheses:
        judge = triggers if hypothesis.role == "trigger" else sustaining
        verdict = judge.check(hypothesis)
        number_ = len(found.checks) + 1
        check = Check(id=f"C{number_}", hypothesis_id=hypothesis.id, **verdict)
        found.checks.append(check)
        words = {"verified": "Proven", "rejected": "Rejected", "unverified": "Not proven"}
        say(f"{words[check.status]}: {hypothesis.text}. {check.statement}", check.result)
        if check.status == "verified":
            names = found.triggers if hypothesis.role == "trigger" else found.sustaining
            names.append(hypothesis.id)
    _draw(telemetry, picture, hypotheses, found, bench)
    found.experiments = bench.experiments
    return found, bench


# ---------- What started it ----------


class _Triggers:
    def __init__(
        self, telemetry: Telemetry, picture: Picture, bench: Bench, fit: ReplayFit
    ) -> None:
        self._t, self._p, self._bench, self._fit = telemetry, picture, bench, fit
        onset_s = telemetry.onset_s or 0.0
        # Customers were fine with these settings after the incident before. They stay in place in
        # every replay. Without them, that incident would come back, and be blamed for this one.
        self._settled = [
            c
            for c in bench.causes
            if isinstance(c, ConfigChange)
            and telemetry.calm_from_s is not None
            and c.t_s <= telemetry.calm_from_s
        ]
        rest = [c for c in bench.causes if c not in self._settled]
        self._early = [c for c in rest if start_of(c) <= onset_s + SLACK_S]
        self._late = [c for c in rest if c not in self._early]
        # What came later did damage of its own, which says nothing about how it started.
        self._until_s = started_until(onset_s, map(start_of, self._late), bench.until_s)
        name = "Everything that was measured"
        if self._until_s < bench.until_s:
            name += f", up to second {self._until_s:.0f}"
        self._base = bench.replay("baseline", name, bench.causes, until_s=self._until_s)
        self._needed = Needed()
        if fit.fits:
            marks = {_mark(cause): cause for cause in self._early}

            def with_only(kept: frozenset) -> Outcome:
                return self._with([marks[m] for m in marks if m in kept]).outcome

            self._needed = find_needed(
                list(marks),
                lambda kept: damage(with_only(kept), self._base.outcome),
                lambda kept: self._in_time(with_only(kept)),
            )
        self.more_needed = fit.fits and not self._needed.complete

    def _with(self, kept: Sequence[Cause]) -> Experiment:
        left_out = [c for c in self._early if c not in kept]
        if not left_out:
            return self._base
        purpose, name = "remove_cause", "Without " + _listed(left_out)
        if len(kept) <= len(left_out) and len(left_out) > 1:
            purpose = "only_cause"
            name = f"Only {_listed(kept)}" if kept else "None of the suspects"
        causes = [*kept, *self._settled, *self._late]
        return self._bench.replay(purpose, name, causes, until_s=self._until_s)

    def _in_time(self, outcome: Outcome) -> bool:
        """The trouble in a replay begins at about the time of the real one."""
        onset_s = self._t.onset_s or 0.0
        return outcome.onset_s is not None and abs(outcome.onset_s - onset_s) <= FIT_S

    def check(self, h: Hypothesis) -> dict:
        if h.kind == "other":
            return _no_test()
        causes = [c for c in self._bench.causes if key_of(c) == (h.kind, h.target)]
        if not causes:
            return _normal(h, self._p)
        early = [c for c in causes if c in self._early]
        settled = [c for c in causes if c in self._settled]
        if not early and not settled:
            times = (
                f"The trouble began at second {self._t.onset_s:.1f}.",
                f"It began at second {start_of(causes[0]):.1f}.",
            )
            if self._fine_before(max(map(start_of, causes))):
                return _verdict(
                    "unverified",
                    "cannot_separate_yet",
                    "measurement",
                    "Customers were fine again for a moment before it began, so it may have caused "
                    "trouble of its own. That is not settled.",
                    *times,
                )
            return _verdict(
                "rejected",
                "began_too_late",
                "measurement",
                "It began after customers were already in trouble.",
                *times,
            )
        if not self._fit.fits:
            return _verdict(
                "unverified",
                "not_explained",
                "replay",
                f"It was off normal, but {_why_not(self._fit)}. So nothing is blamed.",
                f"In the real shop {number(self._fit.observed_failed_pct)}% failed.",
                f"In the replay {number(self._fit.replay_failed_pct)}% failed.",
                [self._base],
            )
        return self._judge(h, early) if early else self._judge_settled(h, settled)

    def _fine_before(self, time_s: float) -> bool:
        """For a whole second since the trouble began."""
        return any(
            self._t.onset_s <= s.t_s <= time_s - 1 and not _suffer(self._t, s)
            for s in self._t.samples
        )

    def _judge_settled(self, h: Hypothesis, changes: list[Cause]) -> dict:
        """A setting that customers were fine with. It can still have made this worse."""
        calm = self._t.calm_from_s
        base = self._base.outcome
        # Undone from the start, the incident before would come back. So undo it just before this.
        before_s = min([self._t.onset_s, *(start_of(c) for c in self._early if start_of(c) > calm)])
        without = self._bench.replay(
            "remove_cause",
            f"Undo {_listed(changes)} just before this incident",
            self._bench.causes,
            self._bench.documented(h.target, before_s),
            until_s=self._until_s,
        )
        told = (
            f"The same replay with everything that was measured: {_felt(base, base)}.",
            f"Without it: {_felt(without.outcome, base)}.",
            [self._base, without],
        )
        much = damage(base, base) * (1 - PREVENTS / 100)
        if damage(without.outcome, base) > much and self._in_time(without.outcome):
            return _verdict(
                "rejected",
                "not_needed",
                "replay",
                f"It was there, but the same trouble comes without {noun(h.kind, h.target)}.",
                *told,
            )
        return _verdict(
            "unverified",
            "cannot_separate_yet",
            "replay",
            "Customers were fine with it in place, before this incident. Whether it made this one "
            "worse is not settled.",
            *told,
        )

    def _judge(self, h: Hypothesis, early: list[Cause]) -> dict:
        marks = {_mark(c) for c in early}
        base = self._base.outcome
        what = noun(h.kind, h.target)
        control = f"The same replay with everything that was measured: {_felt(base, base)}."
        rest = [c for c in self._early if _mark(c) not in marks]
        without = self._with(rest)
        result = f"Without it: {_felt(without.outcome, base)}."
        detail = f"replay {without.id} against {self._base.id}: {without.prevented_pct}% prevented"
        if marks & self._needed.all:
            share = without.prevented_pct or 0.0
            how = "none of this happens" if share >= 99.5 else f"{number(share)}% less goes wrong"
            if without.outcome.bad_s > base.bad_s * (1 - PREVENTS / 100):
                fewer = "almost no" if share >= 99.5 else f"{number(share)}% fewer"
                how = f"{fewer} requests fail, but customers are still kept waiting too long"
            return _verdict(
                "verified",
                "proven",
                "replay",
                f"In a replay without {what}, {how}.",
                control,
                result,
                [self._base, without],
                detail,
            )
        if marks & self._needed.either:
            needed = [c for c in self._early if _mark(c) in self._needed.all]
            alone = self._with([*needed, *early])
            others = [
                c for c in self._early if _mark(c) in self._needed.either and _mark(c) not in marks
            ]
            also = f" The same is true of {_listed(others)}." if others else ""
            return _verdict(
                "verified",
                "either_is_enough",
                "replay",
                f"{_capital(_listed([*needed, *early]))}: nothing more was needed for this.{also}",
                control,
                f"With {_listed([*needed, *early])} and nothing else: "
                f"{_felt(alone.outcome, base)}.",
                [self._base, alone, without],
                f"replay {alone.id} against {self._base.id}",
            )
        if not self._needed.complete:
            return _verdict(
                "unverified",
                "cannot_separate_yet",
                "replay",
                "The same trouble comes without it, but no other single suspect explains it "
                "either. The measurements cannot tell them apart.",
                control,
                result,
                [self._base, without],
                detail,
            )
        return _verdict(
            "rejected",
            "not_needed",
            "replay",
            f"It was there, but the same trouble comes without {what}.",
            control,
            result,
            [self._base, without],
            detail,
        )


def too_early(onset_s: float, now_s: float) -> bool:
    """After a few seconds, a small difference in time is a large one in failed requests."""
    return now_s - onset_s < EARLY_S


def _suffer(telemetry: Telemetry, sample: Sample) -> bool:
    """Customers were failed or kept waiting in this second."""
    users = sample.users
    done = users.failed_rps + users.ok_rps
    return done > 0 and (
        users.latency_ms >= UNHEALTHY_SLOWDOWN * telemetry.normal_latency_ms
        or users.failed_rps >= UNHEALTHY_FAILURES * done
    )


def _fit(telemetry: Telemetry, bench: Bench, replayed: Outcome) -> ReplayFit:
    rows = [s for s in telemetry.samples if bench.since_s - 0.5 <= s.t_s < bench.until_s]
    failed = sum(s.users.failed_rps for s in rows)
    done = failed + sum(s.users.ok_rps for s in rows)
    observed = 100 * failed / done if done > 0 else 0.0
    bad_s = sum(_suffer(telemetry, s) for s in rows)
    onset_s = telemetry.onset_s or 0.0
    fits = (
        abs(observed - replayed.failed_pct) <= FIT_PCT
        and replayed.onset_s is not None
        and abs(replayed.onset_s - onset_s) <= FIT_S
        and (
            observed >= 100 * UNHEALTHY_FAILURES
            or abs(bad_s - replayed.bad_s) <= max(FIT_S, 0.1 * len(rows))
        )
    )
    text = "The replay, fed only with what was measured, behaves like the real incident."
    if not fits:
        text = TOO_EARLY if too_early(onset_s, telemetry.now_s) else UNEXPLAINED
    return ReplayFit(
        fits=fits,
        observed_failed_pct=round(observed, 1),
        replay_failed_pct=round(replayed.failed_pct, 1),
        observed_onset_s=round(onset_s, 1),
        replay_onset_s=replayed.onset_s,
        text=text,
    )


def _why_not(fit: ReplayFit) -> str:
    """Inside a sentence, for a replay that does not fit."""
    if fit.text == TOO_EARLY:
        return "it is too early to tell"
    return "the measurements do not explain this incident"


# ---------- What keeps it down ----------


@dataclass
class _WayBack:
    """What has to happen besides the end of outside conditions."""

    undone: Sequence[str] = ()
    lines: Sequence[str] = ()
    experiment: Experiment | None = None

    def name(self, ended: Sequence[Disturbance], undone: Sequence[str]) -> str:
        steps = [f"End {_listed(ended)} now"] if ended else []
        steps += [_undo_name(undone)] if undone else []
        steps += [f"Empty the line at {_names(self.lines)} once"] if self.lines else []
        return "; ".join(steps)


class _Sustaining:
    def __init__(self, telemetry: Telemetry, picture: Picture, bench: Bench) -> None:
        self._t, self._p, self._bench = telemetry, picture, bench
        self.fit: ReplayFit | None = None  # whether a replay may be used. Set once it is known.
        self._nothing = bench.copy("baseline", "Change nothing")
        self.recovers_alone = self._nothing.holds
        self._ongoing = [c for c in bench.causes if isinstance(c, Disturbance) and c.end_s is None]
        self._looping = [
            edge for edge in picture.settings.edges if picture.retries[edge.key] >= MANY_RETRIES
        ]
        services = [e.callee for e in self._looping] + [
            s.service for s in picture.stressed if s.line > 0
        ]
        self._lines = list(dict.fromkeys(services))
        last = {change.target: change for change in picture.changes}
        self._undoable = [c.target for c in last.values() if c.kind != "rollback"]
        self._undo: tuple[str, ...] = ()
        self._empty: Experiment | None = None  # brings the shop back, undoing what is in _undo
        self._undone: Experiment | None = None  # undoing alone brings it back
        self._back: _WayBack | bool | None = None  # None: not looked for yet, False: none
        if not self.recovers_alone:
            self._search()

    def _search(self) -> None:
        """The smallest set of interventions that brings the shop back names the cause."""
        if self._lines and self._emptied(()).holds:
            self._empty = self._emptied(())
            return
        if any(self._comes_back((target,)) for target in self._undoable):
            return
        everything = tuple(self._undoable)
        if len(everything) > 1 and self._comes_back(everything):
            for target in everything:  # each one that the shop comes back without is not needed
                self._comes_back(tuple(kept for kept in self._undo if kept != target))

    def _comes_back(self, undone: tuple[str, ...]) -> bool:
        """With these changes undone, if need be with the line emptied as well."""
        alone = self._bench.copy("diagnostic", _undo_name(undone), _undo(undone))
        if alone.holds:
            self._undo, self._undone, self._empty = undone, alone, None
            return True
        emptied = self._emptied(undone) if self._lines else alone
        if emptied.holds:
            self._undo, self._undone, self._empty = undone, None, emptied
        return emptied.holds

    def agrees_with_replay(self) -> bool:
        """Do the replay and the copy of the real shop go on in the same way from now, left alone
        and with the line emptied? If not, the replay is not that shop."""
        pairs = [(self._nothing, "Go on from now", ())]
        if self._lines and not self.recovers_alone:
            name = f"Go on from now, with the line at {_names(self._lines)} emptied once"
            pairs.append((self._emptied(()), name, self._lines))
        return all(
            self._bench.go_on(name, (), (), lines, ahead_s=WINDOW_S).holds == live.holds
            for live, name, lines in pairs
        )

    def _emptied(
        self, undone: Sequence[str], more: Sequence[SettingChange] = (), also: str = ""
    ) -> Experiment:
        name = f"Empty the line at {_names(self._lines)} once"
        if undone:
            name = f"{_undo_name(undone)}, and empty the line at {_names(self._lines)} once"
        return self._bench.copy("diagnostic", name + also, [*_undo(undone), *more], self._lines)

    def check(self, h: Hypothesis) -> dict:
        if h.kind == "other":
            return _no_test()
        if self.recovers_alone:
            return self._rejected("The shop gets well without any change.", self._nothing)
        if h.kind == "retry_loop":
            return self._loop(h)
        if h.kind == "capacity_shortage":
            return self._shortage(h)
        if h.kind == "config_change":
            return self._change(h)
        causes = [c for c in self._bench.causes if key_of(c) == (h.kind, h.target)]
        if not causes:
            return _normal(h, self._p)
        ongoing = [c for c in causes if c in self._ongoing]
        if not ongoing:
            end_s = max(c.end_s for c in causes)
            return _verdict(
                "rejected",
                "not_what_keeps_it_down",
                "measurement",
                "It is over, and customers still suffer. So it is not what keeps the shop down.",
                f"It ended at second {end_s:.0f}.",
                f"At second {self._t.now_s:.0f}, doing nothing: "
                f"{_felt(self._nothing.outcome, self._nothing.outcome)}.",
                [self._nothing],
            )
        return self._condition(h, ongoing[0])

    def _loop(self, h: Hypothesis) -> dict:
        edge = next((e for e in self._p.settings.edges if e.key == h.target), None)
        share = 100 * self._p.retries.get(h.target, 0.0)
        repeats = f"{number(share)}% of the {place(h.target)} are repeats."
        if edge is None or edge not in self._looping:
            return _verdict(
                "rejected",
                "was_normal",
                "measurement",
                "There are not enough repeated calls to keep a line full.",
                f"At least {100 * MANY_RETRIES:.0f}% repeats are needed.",
                repeats,
            )
        control = f"Doing nothing: {_felt(self._nothing.outcome, self._nothing.outcome)}."
        if self._empty is not None:
            once = self._bench.copy(
                "diagnostic",
                "Stop all repeated " + place(edge.key),
                [
                    *_undo(self._undo),
                    SettingChange(kind="retry_policy", target=edge.key, changes={"attempts": 1}),
                ],
            )
            first = f"Once {_undo_noun(self._undo)} undone, " if self._undo else ""
            line = f"the line at {_names(self._lines)}"
            if once.holds:
                text = f"{first}emptying {line} a single time brings the shop back"
                return _verdict(
                    "verified",
                    "proven",
                    "live_copy",
                    f"{text[0].upper()}{text[1:]}, and so does stopping the repeats. The repeats "
                    "keep that line full.",
                    control,
                    f"Emptied: customers are fine after {number(self._empty.outcome.recovery_s)} "
                    f"seconds. No repeats: after {number(once.outcome.recovery_s)} seconds.",
                    [self._nothing, self._empty, once],
                    f"{repeats} {self._empty.id}, {once.id}",
                )
            return self._rejected(
                "Stopping only these repeats does not bring the shop back, so they alone are not "
                "what keeps it down.",
                once,
            )
        if self._undone is not None:
            return self._rejected(
                "Undoing the changed settings alone brings the shop back, repeats or not.",
                self._undone,
            )
        failed = self._emptied(())
        if self._ongoing:
            return _verdict(
                "unverified",
                "cannot_separate_yet",
                "live_copy",
                f"Cannot separate yet from what is still going on: {_listed(self._ongoing)}. An "
                "emptied line fills up again at once. This must be tested again when that is over.",
                control,
                f"Line emptied once: {_felt(failed.outcome, self._nothing.outcome)}.",
                [self._nothing, failed],
                repeats,
            )
        return self._open("Emptying the line does not bring the shop back.", failed)

    def _shortage(self, h: Hypothesis) -> dict:
        service = next((s for s in self._p.settings.services if s.name == h.target), None)
        if service is None:
            return _no_test()
        where = label(service.name)
        if self._empty is not None or self._undone is not None:
            enough = self._empty or self._undone
            text = f"The shop comes back without a single extra machine at {where}"
            if self._undo:
                text += f", once {_undo_noun(self._undo)} undone"
            return self._rejected(f"{text}.", enough)
        more = SettingChange(
            kind="scale_out",
            target=service.name,
            changes={"replicas": LARGER * service.replicas},
        )
        if not self._lines:
            larger = self._bench.copy("diagnostic", f"Twice the machines at {where}", [more])
        else:
            larger = self._emptied((), [more], f", with twice the machines at {where}")
        if not larger.holds:
            text = f"Twice the machines at {where} do not bring the shop back to normal."
            return (self._rejected if self._ongoing else self._open)(text, larger)
        same = self._emptied(()) if self._lines else self._nothing
        return _verdict(
            "verified",
            "proven",
            "live_copy",
            f"As things are now, {where} has too few machines. Even with an empty line it fails "
            "again. With twice the machines it holds.",
            f"Same machines, empty line: {_felt(same.outcome, self._nothing.outcome)}.",
            f"Twice the machines: {_felt(larger.outcome, self._nothing.outcome)}.",
            [self._nothing, same, larger],
            f"replicas {service.replicas} -> {LARGER * service.replicas}",
        )

    def _change(self, h: Hypothesis) -> dict:
        if h.target not in self._undoable:
            known = any(c.target == h.target for c in self._p.changes)
            if not known:
                return _normal(h, self._p)
            return _verdict(
                "rejected",
                "not_what_keeps_it_down",
                "measurement",
                "These settings were already set back, and customers still suffer.",
                "",
                "",
            )
        worked = self._undone or self._empty
        control = f"Doing nothing: {_felt(self._nothing.outcome, self._nothing.outcome)}."
        if h.target in self._undo and worked is not None:
            alone = self._bench.copy("diagnostic", _undo_name([h.target]), _undo([h.target]))
            others = [target for target in self._undo if target != h.target]
            also = _also(others, line=self._undone is None)
            text = "Undoing this change brings the shop back."
            if also:
                text = (
                    "The shop only comes back when this change is undone. That alone is not "
                    f"enough: it also takes {also}."
                )
            return _verdict(
                "verified",
                "proven",
                "live_copy",
                text,
                control,
                f"{worked.name}: {_felt(worked.outcome, self._nothing.outcome)}. "
                f"Only undoing it: {_felt(alone.outcome, self._nothing.outcome)}.",
                [self._nothing, worked, alone],
            )
        if worked is not None:
            return self._rejected("The shop comes back with this change still in place.", worked)
        tried = self._bench.copy("diagnostic", _undo_name([h.target]), _undo([h.target]))
        if not self._ongoing:
            return self._open("Undoing this change does not bring the shop back.", tried)
        back = self._way_back() if self.fit.fits else None
        if back is None:
            return _verdict(
                "unverified",
                "cannot_separate_yet",
                "live_copy",
                f"Cannot separate yet from what is still going on: {_listed(self._ongoing)}. This "
                "must be tested again when that is over.",
                control,
                f"{tried.name}: {_felt(tried.outcome, self._nothing.outcome)}.",
                [self._nothing, tried],
            )
        others = [target for target in back.undone if target != h.target]
        kept = self._bench.go_on(
            back.name(self._ongoing, others) + ", but keep this change",
            self._ongoing,
            others,
            back.lines,
        )
        if h.target not in back.undone or kept.holds:
            # There can be two ways out, so this does not say that the change does no harm.
            also = _also(others, line=bool(back.lines))
            text = (
                "Not needed to explain it: once this is over, the shop comes back with the change "
                f"still in place: {_listed(self._ongoing)}. "
                + (f"In that replay it also took {also}. " if also else "")
                + "Undoing the change might help as well."
            )
            return self._rejected(text, kept) | {"reason": "not_needed"}
        return _verdict(
            "verified",
            "proven",
            "replay",
            "The shop cannot recover while this change is in place. But undoing it is not enough "
            f"as long as this goes on: {_listed(self._ongoing)}.",
            f"In a replay that keeps the change: {_felt(kept.outcome, kept.outcome)}.",
            "In a replay that undoes it as well: customers are fine after "
            f"{number(back.experiment.outcome.recovery_s)} seconds.",
            [kept, back.experiment],
            "judged in the replay, not on the live copy",
        )

    def _way_back(self) -> "_WayBack | None":
        """The least that must happen, besides the end of what goes on outside, in a replay."""
        if self._back is None:
            self._back = False
            for undone, lines in (
                ((), ()),
                ((), self._lines),
                (self._undoable, ()),
                (self._undoable, self._lines),
            ):
                way = _WayBack(undone, lines)
                way.experiment = self._bench.go_on(
                    way.name(self._ongoing, undone), self._ongoing, undone, lines
                )
                if way.experiment.holds:
                    self._back = way
                    break
        return self._back or None

    def _condition(self, h: Hypothesis, cause: Disturbance) -> dict:
        """Something outside that is still going on. An operator cannot end it, a replay can."""
        worked = self._empty or self._undone
        if worked is not None:
            return self._rejected(
                "It is still going on, and the shop comes back in spite of it.", worked
            )
        if not self.fit.fits:
            return _verdict(
                "unverified",
                "not_explained",
                "replay",
                f"It is still going on, but {_why_not(self.fit)}. So nothing is blamed.",
                "",
                "",
            )
        back = self._way_back()
        if back is None:
            ended = self._bench.go_on(_WayBack().name(self._ongoing, ()), self._ongoing)
            return _verdict(
                "unverified",
                "cannot_separate_yet",
                "replay",
                "It is still going on, but the replay does not recover even when it ends.",
                "",
                f"Ended: {_felt(ended.outcome, ended.outcome)}.",
                [ended],
            )
        others = [c for c in self._ongoing if c != cause]
        also = _also(back.undone, line=bool(back.lines))
        more = f" Afterwards it also takes {also}." if also else ""

        def leave(going_on: Sequence[Disturbance]) -> Experiment:
            ended = [c for c in self._ongoing if c not in going_on]
            steps = [back.name(ended, back.undone)]
            steps += [f"Let this go on: {_listed(going_on)}"] if going_on else []
            return self._bench.go_on("; ".join(filter(None, steps)), ended, back.undone, back.lines)

        # It matters if, next to some of the others, it decides whether the shop recovers: next
        # to none of them, to one, or to all.
        mixes = [[], *([o] for o in others), *([others] if len(others) > 1 else [])]
        for mix in mixes:
            still, everything = leave([*mix, cause]), leave(mix)
            if everything.holds and not still.holds:
                break
        else:
            if len(others) > 2:  # then not every mix was tried
                text = "It is still going on. In the mixes that were tried, its end did not matter."
                return self._open(text, still)
            return self._rejected(
                "It is still going on, but whether it ends makes no difference.", still
            )
        text = f"It is still going on, and the shop cannot recover before it ends.{more}"
        if mix:
            text = (
                "It is still going on. Alone it would do no harm now, but together with this it "
                f"keeps the shop down: {_listed(mix)}.{more}"
            )
        return _verdict(
            "verified",
            "still_present",
            "replay",
            text,
            f"In a replay in which it goes on: {_felt(still.outcome, still.outcome)}.",
            f"In a replay in which it ends now: customers are fine after "
            f"{number(everything.outcome.recovery_s)} seconds.",
            [still, everything],
            "judged in the replay, not on the live copy: nobody can end this in the real shop",
        )

    def _open(self, text: str, experiment: Experiment) -> dict:
        """The search for what brings the shop back ended without an answer, so a test that shows no
        effect does not rule anything out."""
        text += " But the tests did not settle what does, so this is not ruled out."
        return self._rejected(text, experiment) | {
            "status": "unverified",
            "reason": "not_explained",
        }

    def _rejected(self, text: str, experiment: Experiment) -> dict:
        base = self._nothing.outcome
        control = [] if experiment is self._nothing else [self._nothing]
        return _verdict(
            "rejected",
            "not_what_keeps_it_down",
            experiment.basis,
            text,
            f"Doing nothing: {_felt(base, base)}.",
            f"{experiment.name}: {_felt(experiment.outcome, base)}.",
            [*control, experiment],
        )


# ---------- The picture of cause and effect ----------


def _draw(
    telemetry: Telemetry,
    picture: Picture,
    hypotheses: Sequence[Hypothesis],
    found: Findings,
    bench: Bench,
) -> None:
    """Causes, the services they made sick, and the customers."""
    since_s = bench.since_s - SLACK_S
    onsets: dict[str, float] = {}
    for spell in telemetry.spells:
        if spell.start_s >= since_s:
            onsets.setdefault(spell.service, spell.start_s)
    by_id = {h.id: h for h in hypotheses}
    calls = [(e.caller, e.callee) for e in telemetry.settings.edges if e.caller != USERS]
    nodes: dict[str, CausalNode] = {}
    edges: list[CausalEdge] = []

    def node(kind: str, target: str, text: str, onset_s: float | None) -> str:
        key = f"{kind}:{target}:{text}"
        if key not in nodes:
            nodes[key] = CausalNode(
                id=f"N{len(nodes) + 1}",
                kind=kind,
                target=target,
                label=text,
                onset_s=None if onset_s is None else round(onset_s, 1),
            )
        return nodes[key].id

    def edge(source: str, target: str, order: bool, held: bool, text: str, loop=False) -> None:
        edges.append(
            CausalEdge(
                source=source,
                target=target,
                dependency=True,  # only parts that use each other are ever connected
                onset_order=order,
                intervention=held,
                loop=loop,
                proven=order and held,
                text=text,
            )
        )

    causes = {}
    for id_ in found.triggers:
        h = by_id[id_]
        cause = next(c for c in bench.causes if key_of(c) == (h.kind, h.target))
        causes[id_] = (h, cause, node("trigger", h.target, h.text, start_of(cause)))
    services = {
        name: node("service", name, label(name), onset_s)
        for name, onset_s in sorted(onsets.items(), key=lambda item: item[1])
    }
    users = node("users", USERS, label(USERS), telemetry.onset_s)

    direct = {part for h, _, _ in causes.values() for part in [h.target] if part in onsets}
    for h, cause, id_ in causes.values():
        hit = _first_hit(h.target, onsets, calls, direct)
        if hit is None:
            continue
        check = next(c for c in found.checks if c.hypothesis_id == h.id)
        without = next(
            (
                e
                for e in bench.experiments
                if e.id in check.experiment_ids and e.purpose == "remove_cause"
            ),
            None,
        )
        held = without is not None and hit not in without.outcome.sick
        order = start_of(cause) <= onsets[hit] + SLACK_S
        edge(id_, services[hit], order, held, f"{noun(h.kind, h.target)} hits {label(hit)}")

    fits = found.replay is not None and found.replay.fits
    sources: dict[str, str] = {}
    for name, onset_s in onsets.items():
        if name in direct:
            continue
        below = [b for a, b in calls if a == name and b in onsets and onsets[b] <= onset_s]
        above = [a for a, b in calls if b == name and a in onsets and onsets[a] <= onset_s]
        above = [a for a in above if sources.get(a) != name]
        linked = below or above
        if not linked:
            continue
        source = max(linked, key=lambda other: onsets[other])
        sources[name] = source
        held = fits and _kept_well(source, name, bench)
        text = f"{label(name)} waits for {label(source)}"
        if not below:
            text = f"{label(source)} sends more to {label(name)}"
        edge(services[source], services[name], True, held, text)
    entry = next(e.callee for e in telemetry.settings.edges if e.caller == USERS)
    if entry in onsets:
        order = onsets[entry] <= (telemetry.onset_s or 0.0) + 0.05
        held = fits and _kept_well(entry, USERS, bench)
        edge(services[entry], users, order, held, f"Customers wait at {label(entry)}")

    for h in hypotheses:
        check = next(c for c in found.checks if c.hypothesis_id == h.id)
        shown = check.status == "verified" or check.reason == "cannot_separate_yet"
        callee = h.target.partition("->")[2]
        if h.kind != "retry_loop" or not shown or callee not in onsets:
            continue
        loop = node("loop", h.target, "Repeated calls", onsets[callee])
        proven = check.status == "verified"
        late = f"Answers from {label(callee)} come too late, so the calls are repeated"
        edge(services[callee], loop, True, proven, late, loop=True)
        full = f"The repeats keep the line at {label(callee)} full"
        edge(loop, services[callee], True, proven, full, loop=True)
    found.nodes, found.edges = list(nodes.values()), edges


def _first_hit(
    target: str, onsets: Mapping[str, float], calls: Sequence[tuple[str, str]], direct: set[str]
) -> str | None:
    """The first service that got sick among those a cause acts on directly."""
    if target in onsets:
        return target
    caller, arrow, callee = target.partition("->")
    if target == USERS:
        linked = [name for name in onsets if name not in direct]
        # More requests strain the service that has the least room, which is the deepest one hit.
        deepest = [n for n in linked if not any(a == n and b in linked for a, b in calls)]
        linked = deepest or linked
    elif arrow:
        linked = [name for name in (caller, callee) if name in onsets]
    else:
        linked = [a for a, b in calls if b == target and a in onsets]
    return min(linked, key=lambda name: onsets[name], default=None)


def _kept_well(source: str, target: str, bench: Bench) -> bool:
    """With every cause in place and only the source kept well, did the target stay well too?

    Taking away a cause would not do: it cures both of them, whether one hurts the other or not.
    """
    service = next(s for s in bench.settings.services if s.name == source)
    extra = ConfigChange(bench.since_s, "scale_out", source, {"replicas": 3 * service.replicas})
    name = f"Three times the machines at {label(source)} from the start"
    base = bench.replay("baseline", "", bench.causes).outcome
    tried = bench.replay("diagnostic", name, bench.causes, extra).outcome

    def sick(outcome: Outcome, part: str) -> bool:
        return outcome.onset_s is not None if part == USERS else part in outcome.sick

    return (
        sick(base, source) and sick(base, target)
        and not sick(tried, source) and not sick(tried, target)
    )  # fmt: skip


# ---------- Words ----------


def _verdict(
    status: str,
    reason: str,
    method: str,
    statement: str,
    control: str,
    result: str,
    experiments: Sequence[Experiment] = (),
    detail: str = "",
) -> dict:
    return dict(
        status=status,
        reason=reason,
        method=method,
        statement=statement,
        control=control,
        result=result,
        detail=detail,
        experiment_ids=list(dict.fromkeys(e.id for e in experiments)),
    )


def _no_test() -> dict:
    return _verdict(
        "unverified",
        "no_test",
        "none",
        "There is no experiment that could prove or reject this.",
        "",
        "",
    )


def _normal(h: Hypothesis, picture: Picture) -> dict:
    """The suspect was never off normal."""
    cited = [e.trusted for e in picture.evidence if e.id in h.evidence_ids]
    only_logs = bool(cited) and not any(cited)
    doubt = "A log line says so, but " if only_logs else ""
    claim = " A log line is a claim, not proof." if only_logs else ""
    if h.kind == "config_change":
        text = f"{doubt}no setting of {place(h.target)} was changed.{claim}"
        return _verdict(
            "rejected", "was_normal", "measurement", _capital(text), "The deploy log.", "No entry."
        )
    level = picture.levels.get((h.kind, h.target))
    if level is None:
        verdict = _no_test()
        if only_logs:
            verdict["reason"] = "log_only"
            verdict["statement"] = (
                "Only a log line says so, and nothing measured it. A log line is a claim, not "
                "proof."
            )
        return verdict
    value, normal = level.value, level.normal
    unit = {
        "traffic_surge": " requests a second",
        "slow_component": " ms",
        "capacity_loss": " workers",
        "pool_limit": " connections",
    }.get(h.kind, "%")
    if unit == "%":
        value, normal = 100 * value, 100 * normal
    measured = {
        "traffic_surge": "no more customer requests than usual arrived",
        "slow_component": f"{place(h.target)} kept its normal speed",
        "lost_calls": f"no {place(h.target)} got lost",
        "capacity_loss": f"{place(h.target)} had all its workers",
        "pool_limit": f"no connections for {place(h.target)} were missing",
        "component_errors": f"{place(h.target)} made no errors of its own",
        "cache_misses": f"{place(h.target)} remembered as much as usual",
    }[h.kind]
    return _verdict(
        "rejected",
        "was_normal",
        "measurement",
        _capital(f"{doubt}{measured}.{claim}"),
        f"Normal: {number(normal)}{unit}.",
        f"Measured: {number(value)}{unit}.",
    )


def _felt(outcome: Outcome, base: Outcome) -> str:
    """What customers went through, in the measure that suits this incident."""
    if base.failed_pct >= 100 * UNHEALTHY_FAILURES:
        slow = outcome.recovery_s is None and outcome.final_failed_pct < 100 * UNHEALTHY_FAILURES
        also = ", but answers stay far too slow" if slow and outcome is not base else ""
        return f"{number(outcome.failed_pct)}% of requests fail{also}"
    return f"customers are kept waiting for {number(outcome.bad_s)} seconds"


def _capital(text: str) -> str:
    return text[0].upper() + text[1:]


def _listed(causes: Sequence[Cause]) -> str:
    return _names([noun(*key_of(cause)) for cause in causes], plain=True)


def _names(names: Sequence[str], plain: bool = False) -> str:
    said = list(names) if plain else [label(name) for name in names]
    return " and ".join([", ".join(said[:-1]), said[-1]] if len(said) > 1 else said)


def _mark(cause: Cause) -> tuple:
    # One fix can change the same part twice at the same moment.
    what = repr(sorted(cause.changes.items())) if isinstance(cause, ConfigChange) else ""
    return (*key_of(cause), start_of(cause), what)


def _undo(targets: Sequence[str]) -> list[SettingChange]:
    return [SettingChange(kind="rollback", target=target) for target in targets]


def _also(undone: Sequence[str], line: bool) -> str:
    """What else it takes, after 'it also takes'. Empty: nothing."""
    steps = [f"undoing {_undo_noun(undone, verb=False)}"] if undone else []
    return " and ".join([*steps, *(["emptying the full line"] if line else [])])


def _undo_name(targets: Sequence[str]) -> str:
    return "Undo " + _undo_noun(targets, verb=False)


def _undo_noun(targets: Sequence[str], verb: bool = True) -> str:
    where = " and ".join(place(target) for target in targets)
    return f"the changed settings of {where}" + (" are" if verb else "")
