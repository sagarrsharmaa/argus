"""What an investigation leaves behind: a case file that can be shown, spoken and checked.

Every type says who writes it. The AI may name suspects, cite evidence, give reasons in words and
suggest changes to try. Every number, verdict, test and proposal is written by code.

This module imports nothing from blackbox, so the API contract can include it.
"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

HypothesisKind = Literal[
    "traffic_surge",
    "slow_component",
    "lost_calls",
    "capacity_loss",
    "pool_limit",
    "component_errors",
    "cache_misses",
    "config_change",
    "retry_loop",
    "capacity_shortage",
    "other",
]
Role = Literal["trigger", "sustaining"]
ProposedBy = Literal["ai", "rules", "log"]
CheckStatus = Literal["verified", "rejected", "unverified"]
# Why a check ended the way it did. The screen can group by it; `statement` says it in words.
Reason = Literal[
    "proven",
    "either_is_enough",
    "still_present",
    "was_normal",
    "began_too_late",
    "not_needed",
    "not_what_keeps_it_down",
    "log_only",
    "not_cited",
    "not_explained",
    "cannot_separate_yet",
    "no_test",
]
ChangeKind = Literal[
    "retry_policy", "circuit_breaker", "pool_size", "scale_out", "load_shedding", "rollback"
]
CaseStatus = Literal[
    "investigating",
    "awaiting_approval",  # a tested fix waits for a person
    "no_fix",  # nothing that was tried holds
    "recovering",  # it gets well without a change
    "watching",  # a fix was applied, the live shop is being watched
    "recovered",
    "not_recovered",
    "closed",  # recovered or reset before anything was applied
    "failed",  # the investigation itself broke
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AiUsed(_Model):
    """Written by code. `ai` is False when no model answer was used, whatever the reason."""

    ai: bool
    model: str | None
    label: str


class Step(_Model):
    """Written by code: one line of progress for the screen."""

    id: int
    text: str
    detail: str = ""


class Evidence(_Model):
    """Written by code from measurements. The AI can only cite it.

    A log line is quoted, never believed: trusted is False.
    """

    id: str
    source: Literal["metric", "trace", "config", "log"]
    trusted: bool
    target: str = Field(description="'users', a service, or 'caller->callee'")
    text: str
    detail: str = ""
    from_s: float
    to_s: float | None = Field(description="None: still so when the measurements were taken")
    value: float | None = None
    normal: float | None = None
    unit: str = ""


class Hypothesis(_Model):
    """A suspect. The AI writes kind, target, role, evidence_ids and why.

    Code writes id, proposed_by and text. It adds the measurement of the suspect to evidence_ids if
    the AI did not cite it, and suspects the AI missed.
    """

    id: str
    kind: HypothesisKind
    target: str
    role: Role
    evidence_ids: list[str]
    why: str = Field(description="the AI's reason in its own words; empty for rules")
    proposed_by: ProposedBy
    text: str = Field(description="the suspect in plain words")


class Check(_Model):
    """Written by code: what the test of one suspect showed. The AI cannot change it."""

    id: str
    hypothesis_id: str
    status: CheckStatus
    reason: Reason
    method: Literal["measurement", "replay", "live_copy", "none"]
    statement: str = Field(description="the verdict in plain words")
    control: str = Field(description="what it was compared with")
    result: str = Field(description="what was measured")
    detail: str = Field("", description="the same for engineers")
    experiment_ids: list[str] = []


class CausalNode(_Model):
    """Written by code."""

    id: str
    kind: Literal["trigger", "service", "loop", "users"]
    target: str
    label: str
    onset_s: float | None


class CausalEdge(_Model):
    """Written by code. `proven` needs all three: dependency, onset_order and intervention.

    Otherwise it is only an order in time and must be drawn dashed.
    """

    source: str
    target: str
    dependency: bool = Field(description="the settings say that one uses the other")
    onset_order: bool = Field(description="the source was sick no later than the target")
    intervention: bool = Field(description="with the source kept well, the target stayed well")
    loop: bool = Field(False, description="part of the circle that feeds itself")
    proven: bool
    text: str

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.proven != (self.dependency and self.onset_order and self.intervention):
            raise ValueError("proven must follow from the three tests")
        return self


class SettingChange(_Model):
    """One change an operator could make. Written by code; the AI may suggest one to be tried."""

    kind: ChangeKind
    target: str
    changes: dict[str, Any] = {}
    text: str = ""


class Outcome(_Model):
    """Written by code: what users and services went through in one experiment."""

    failed_pct: float = Field(description="failed user requests in the whole window")
    final_failed_pct: float = Field(description="the same in its last 10 seconds")
    recovery_s: float | None = Field(description="None: not well for good within the window")
    slowdown: float = Field(description="slowest 10-second mean wait / normal wait")
    bad_s: float = Field(description="seconds in which users were failed or kept waiting")
    onset_s: float | None = Field(description="first of 5 bad seconds in a row; None: never")
    sick: dict[str, float] = Field(description="services that got sick, and when")


class Experiment(_Model):
    """Written by code. `basis` says what kind of claim it can support.

    replay: a fresh shop, fed only with what was measured. It shows what started the trouble.
    live_copy: a copy of the shop as it is now. It shows what keeps it down and what helps, as
    long as outside conditions stay as they are.
    """

    id: str
    basis: Literal["replay", "live_copy"]
    purpose: Literal["baseline", "remove_cause", "only_cause", "diagnostic", "fix"]
    name: str
    changes: list[SettingChange] = []
    window_s: float
    outcome: Outcome
    prevented_pct: float | None = Field(None, description="of the damage in the baseline")
    cost: int | None = Field(None, description="settings changed + 2 per added machine")
    holds: bool = Field(description="users were well again and stayed so to the end")
    suggested_by: Literal["ai", "rules"] = "rules"


class ReplayFit(_Model):
    """Written by code: does the replay behave like the real incident? If not, no trigger counts."""

    fits: bool
    observed_failed_pct: float
    replay_failed_pct: float
    observed_onset_s: float
    replay_onset_s: float | None
    text: str


class Proposal(_Model):
    """Written by code from the fix tests. Only a person can approve it."""

    id: str
    run_id: str
    revision: int
    experiment_id: str
    changes: list[SettingChange]
    text: str
    why: str
    risk: str
    predicted_recovery_s: float
    expires_at_s: float
    status: Literal["pending", "applied", "declined", "stale", "expired"] = "pending"


class Recovery(_Model):
    """Written by code from the live shop after a fix, never from a copy."""

    status: Literal["watching", "recovered", "not_recovered"]
    applied_at_s: float
    max_failed_pct: float
    max_slowdown: float
    needed_s: float = Field(description="well for this long in a row counts as recovered")
    deadline_s: float = Field(description="seconds after the change")
    healthy_for_s: float
    predicted_s: float
    actual_s: float | None
    failed_pct: float = Field(description="failed user requests in the last second")
    text: str


class Case(_Model):
    """The whole investigation. Code writes everything except the parts of Hypothesis named there
    and what follows the colon in `strategy`.

    `explanation` consists of proven statements. If explanation_by is 'ai', the AI chose which ones
    are shown and in what order; the words are not its own.
    """

    id: str
    run_id: str
    revision: int
    status: CaseStatus
    onset_s: float
    measured_until_s: float
    ai: AiUsed
    strategy: str = Field(
        description="what the AI wants to look at first, marked as an idea before any test"
    )
    summary: str = Field(description="the finding in two or three plain sentences")
    explanation: str
    explanation_by: Literal["ai", "rules"]
    steps: list[Step]
    evidence: list[Evidence]
    hypotheses: list[Hypothesis]
    checks: list[Check]
    replay: ReplayFit | None
    triggers: list[str] = Field(description="verified hypotheses with role trigger")
    sustaining: list[str] = Field(description="verified hypotheses with role sustaining")
    nodes: list[CausalNode]
    edges: list[CausalEdge]
    experiments: list[Experiment]
    tested: int = Field(description="suspects that got a verdict")
    rejected: int
    proposal: Proposal | None
    recovery: Recovery | None
    ai_named: list[str] = Field(
        [],
        description="hypotheses that the AI named in its second opinion, in its order. Those with "
        "proposed_by 'ai' were new, and the others were tested before the AI answered",
    )
    conditions: list[str] = Field(
        description="inputs that were off normal, and settings changed. If they differ from now, "
        "the fixes must be tested again"
    )
    limits: list[str] = Field(description="what this investigation cannot know")

    @model_validator(mode="after")
    def _check(self) -> Self:
        evidence = {item.id for item in self.evidence}
        suspects = {item.id for item in self.hypotheses}
        experiments = {item.id for item in self.experiments}
        nodes = {item.id for item in self.nodes}
        verified = {c.hypothesis_id for c in self.checks if c.status == "verified"}
        known = (
            all(set(h.evidence_ids) <= evidence for h in self.hypotheses)
            and set(self.ai_named) <= suspects
            and all(c.hypothesis_id in suspects for c in self.checks)
            and all(set(c.experiment_ids) <= experiments for c in self.checks)
            and all({e.source, e.target} <= nodes for e in self.edges)
            and (self.proposal is None or self.proposal.experiment_id in experiments)
        )
        if not known:
            raise ValueError("the case refers to something it does not contain")
        if not {*self.triggers, *self.sustaining} <= verified:
            raise ValueError("only a verified suspect can be named as a cause")
        return self
