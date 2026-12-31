from functools import cache

import pytest

from blackbox import fixes
from blackbox.case import Experiment, Outcome, SettingChange
from blackbox.eval_blind import NAMED, happen
from blackbox.evidence import Picture, examine
from blackbox.flagship import shop
from blackbox.lab import Lab


@cache
def world(name: str):
    return happen(next(i for i in NAMED if i.name == name))


def picture(name: str = "storm") -> Picture:
    return examine(world(name).telemetry)


def tried(id_: str, failed: float, cost: int, holds: bool = True) -> Experiment:
    outcome = Outcome(
        failed_pct=failed,
        final_failed_pct=0 if holds else 100,
        recovery_s=1 if holds else None,
        slowdown=1,
        bad_s=1,
        onset_s=None,
        sick={},
    )
    return Experiment(
        id=id_,
        basis="live_copy",
        purpose="fix",
        name=id_,
        window_s=120,
        outcome=outcome,
        cost=cost,
        holds=holds,
    )


@pytest.mark.parametrize(
    ("experiments", "chosen"),
    [
        ([tried("cheap", 3, 1), tried("best", 0.5, 5)], "best"),  # more than 2 points apart
        ([tried("cheap", 2.4, 1), tried("best", 0.5, 5)], "cheap"),  # close enough
        ([tried("a", 1.5, 1), tried("b", 1.2, 1)], "b"),  # the same price
        ([tried("fails", 0, 0, holds=False), tried("holds", 40, 9)], "holds"),
        ([tried("fails", 0, 0, holds=False)], None),
        ([], None),
    ],
)
def test_the_ranking_is_the_one_sentence_rule(experiments, chosen):
    found = fixes.best(experiments)
    assert (found and found.id) == chosen


def test_the_list_holds_known_failures_and_is_not_made_for_one_cause():
    listed = [tuple((c.kind, *c.changes) for c in fix) for fix in fixes.catalogue(picture())]
    singles = {fix[0] for fix in listed if len(fix) == 1}
    assert {
        ("retry_policy", "retry_budget"),
        ("retry_policy", "attempts"),
        ("retry_policy", "backoff_ms"),
        ("circuit_breaker", "breaker"),
        ("load_shedding", "queue"),
        ("scale_out", "replicas"),
        ("pool_size", "pool"),
    } == singles
    assert len(listed) == len({str(fix) for fix in fixes.catalogue(picture())})
    lab = Lab(world("storm").simulation.snapshot())
    held = [lab.try_now(fix).recovery_s is not None for fix in fixes.catalogue(picture())]
    assert True in held and held.count(False) >= 3


def test_a_rollback_can_be_combined_with_another_change():
    listed = fixes.catalogue(picture("bad deploy: pool 1"))
    kinds = [[c.kind for c in fix] for fix in listed]
    assert ["rollback"] in kinds
    assert ["rollback", "load_shedding"] in kinds and ["rollback", "retry_policy"] in kinds


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ([("load_shedding", "orders", {"queue": 100})], 1),
        ([("scale_out", "orders", {"replicas": 6})], 5),
        ([("scale_out", "orders", {"replicas": 2})], 1),
        ([("rollback", "orders->postgres", {})], 1),
        ([("rollback", "orders->postgres", {}), ("load_shedding", "orders", {"queue": 1})], 2),
    ],
)
def test_the_price_counts_settings_and_machines(steps, expected):
    now = shop().changed("orders->postgres", {"pool": 1})
    fix = [SettingChange(kind=k, target=t, changes=c) for k, t, c in steps]
    assert fixes.cost(fix, now, shop()) == expected


def test_only_possible_ideas_of_the_ai_are_tried():
    def idea(target, setting, value):
        return {"target": target, "setting": setting, "value": value}

    good = fixes.from_ideas(
        [
            idea("orders", "replicas", 7.0),
            idea("gateway->orders", "attempts", 2.0),
            idea("orders->redis", "rollback", 0),
        ],
        picture(),
    )
    assert [(c.kind, c.target, c.changes) for [c] in good] == [
        ("scale_out", "orders", {"replicas": 7}),
        ("retry_policy", "gateway->orders", {"attempts": 2}),
        ("rollback", "orders->redis", {}),
    ]
    for bad in (
        idea("nowhere", "replicas", 5),
        idea("orders", "attempts", 2),  # a service has no attempts
        idea("orders", "replicas", 10_000),
        idea("orders", "replicas", 4),  # already so
        idea("orders->redis", "pool", 0),
        idea("orders", "latency_ms", 1),  # no operator can set this
    ):
        assert fixes.from_ideas([bad], picture()) == []
    assert len(fixes.from_ideas([idea("orders", "queue", n) for n in range(9)], picture())) == 3


def test_every_change_has_a_plain_sentence_and_a_risk():
    for name in ("storm", "bad deploy: pool 1"):
        for fix in fixes.catalogue(picture(name)):
            steps = fixes.describe(fix, picture(name).settings)
            assert all(step.text and "_" not in step.text for step in steps)
            assert fixes.title(steps) and fixes.risk(steps).endswith(".")
    line = SettingChange(kind="load_shedding", target="orders", changes={"queue": 100})
    [step] = fixes.describe([line], shop())
    assert step.text == "Shorten the line at Orders from 1,000 to 100 per machine"
