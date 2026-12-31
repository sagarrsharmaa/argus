"""The evaluation itself: its truth, its marks and that it can say something unpleasant."""

import json
from functools import cache

import pytest

from blackbox import eval_blind as module
from blackbox.case import Case, SettingChange
from blackbox.eval_blind import (
    ARMS,
    CONCLUDE,
    DRIFT,
    NAMED,
    NOISE,
    Findings,
    Incident,
    Marks,
    Row,
    Truth,
    World,
    ai_alone,
    conclusion_prompt,
    drifted,
    fault,
    find_truth,
    happen,
    judge,
    mark,
    random_incident,
    sequences,
    table,
)
from blackbox.evidence import examine
from blackbox.flagship import shop
from blackbox.investigator import build_prompt

LOOP = ("retry_loop", "gateway->orders")
STORM = {
    ("traffic_surge", "users"),
    ("slow_component", "redis"),
    ("lost_calls", "orders->payments"),
}
LINE = [SettingChange(kind="load_shedding", target="orders", changes={"queue": 100})]


@cache
def world(name: str = "storm") -> World:
    return happen(next(i for i in NAMED if i.name == name))


@cache
def truth(name: str = "storm") -> Truth:
    return find_truth(world(name))


def test_the_truth_comes_from_removing_the_real_faults():
    assert truth().triggers == STORM
    assert truth().sustaining == [{LOOP}] and not truth().recovers_alone
    assert truth("storm + harmless deploy").triggers == STORM
    assert truth("bad deploy: pool 1").sustaining == [{("config_change", "orders->postgres"), LOOP}]
    assert not truth("storm, cache not measured").knowable


@pytest.mark.parametrize("name", ["storm", "bad deploy: pool 1", "payments crash ongoing"])
def test_the_product_without_ai_solves_designed_incidents(name):
    row = judge(next(i for i in NAMED if i.name == name))
    assert row.marks["rules + checks"].total == 3, row.marks["rules + checks"].notes


def test_harmless_traffic_opens_no_incident():
    assert not judge(Incident("rush", (fault("traffic", "users", 1.3),))).opened


def test_wrong_claims_cost_points():
    right = Findings(frozenset(STORM), frozenset({LOOP}), LINE)
    assert mark(right, truth(), world(), True).total == 3
    wrong = Findings(
        frozenset({("slow_component", "postgres")}), frozenset({("pool_limit", "x")}), []
    )
    marks = mark(wrong, truth(), world(), True)
    assert (marks.trigger, marks.sustaining, marks.fix, marks.false, marks.total) == (
        0,
        0,
        0,
        2,
        -2,
    )
    more = Findings(frozenset(STORM), frozenset({LOOP, ("other", "orders")}), None)
    marks = mark(more, truth(), world(), True)
    assert (marks.named, marks.sustaining, marks.fix, marks.false) == (1, 0, 0, 1)
    assert marks.proposed == 0


def claim(kind: str, target: str) -> dict:
    return {"kind": kind, "target": target}


def test_the_ai_alone_is_judged_by_its_conclusion_and_not_by_its_suspects():
    suspect = claim("slow_component", "postgres") | {
        "role": "trigger",
        "evidence_ids": ["E1"],
        "why": "",
    }
    right = {
        # Named as people would: the calls to Payments, and the line at Orders.
        "started_it": [claim(k, t.split("->")[-1]) for k, t in sorted(STORM)],
        "keeps_it_down": [claim("retry_loop", "orders")],
        "fix": [{"target": "orders", "setting": "queue", "value": 100}],
    }
    answers = {
        "suspects": {"strategy": "", "hypotheses": [suspect], "fix_ideas": []},
        "conclusion": right,
    }
    row = judge(NAMED[0], answers)
    assert set(row.marks) == set(ARMS)
    assert row.marks["AI alone"].total == 3, row.marks["AI alone"].notes
    assert row.marks["rules + second opinion"].total == row.marks["rules + checks"].total == 3

    wrong = right | {"started_it": [claim("slow_component", "postgres")], "fix": []}
    marks = mark(ai_alone(world(), wrong), truth(), world(), True)
    assert (marks.trigger, marks.sustaining, marks.fix, marks.false) == (0, 1, 0, 1)
    assert mark(ai_alone(world(), None), truth(), world(), True).total == 0


def test_the_ai_alone_gets_the_same_facts_and_is_told_how_it_is_judged():
    prompt, schema = conclusion_prompt(world().telemetry)
    assert prompt == build_prompt(world().telemetry, examine(world().telemetry))[0]
    assert list(schema["properties"]) == ["started_it", "keeps_it_down", "fix"]
    assert "wrong claim costs" in CONCLUDE and "tested by experiment" not in CONCLUDE


def test_random_incidents_are_fixed_by_their_seed_and_differ():
    first = [random_incident(n, NOISE, DRIFT) for n in range(30)]
    assert first == [random_incident(n, NOISE, DRIFT) for n in range(30)]
    assert len({str(i.faults) for i in first}) == 30
    kinds = {f.kind for i in first for f in i.faults}
    assert {"traffic", "latency", "crash", "deploy"} <= kinds


def test_noise_and_drift_really_change_what_is_measured():
    assert drifted(shop(), 0, 1) == shop()
    other = drifted(shop(), DRIFT, 1)
    ratios = [
        b.latency_ms / a.latency_ms for a, b in zip(shop().services, other.services, strict=True)
    ]
    assert all(0.9 <= ratio <= 1.1 for ratio in ratios) and len(set(ratios)) > 3
    calm = happen(Incident("calm", (), until_s=5, noise=NOISE)).recorded.samples
    assert len({round(s.users.offered_rps, 3) for s in calm}) == 5


def test_the_truth_of_a_sequence_is_about_the_second_trouble():
    named = {i.name: i for i in sequences()}
    assert len(named) == len(sequences()) == 60
    crash = {("capacity_loss", "payments")}
    # Without the fix the rush would be enough by itself, but the fix was there.
    assert find_truth(happen(named["rush x4, fixed, 12 s later payments crash"])).triggers == crash
    assert find_truth(happen(named["login crash, healed, 3 s later payments crash"])).triggers == (
        crash
    )


def test_the_table_compares_all_arms_on_the_same_incidents(capsys):
    marks, none = Marks(1, 1, 1, 0, 1, proposed=1), Marks(1, 1, 1, 0, 1, proposed=0)
    both = dict.fromkeys(ARMS, marks)
    rows = [Row("a", True, both), Row("b", True, {"rules + checks": none}), Row("c", False, {})]
    table(rows)
    shown = capsys.readouterr().out
    assert "AI alone" not in shown
    # Two right decisions about a fix, but only one fix that was proposed and works.
    assert "| rules + checks | 2/2 | 2/2 | 2/2 | 2/2 | 1/1 | 0 | 6/6 |" in shown
    table(rows, ["a"])
    shown = capsys.readouterr().out
    assert "1 incidents" in shown and all(arm in shown for arm in ARMS)


def test_the_example_for_the_screen_is_a_real_and_valid_case(tmp_path, monkeypatch):
    path = tmp_path / "case.json"
    monkeypatch.setattr("sys.argv", ["eval_blind", "example", str(path)])
    module.main()
    case = Case.model_validate(json.loads(path.read_text()))
    assert case.status == "awaiting_approval" and case.replay.fits
    assert len(case.triggers) == 3 and len(case.sustaining) == 1
    assert {c.status for c in case.checks} >= {"verified", "rejected"}
    assert any(h.proposed_by == "log" for h in case.hypotheses)
    assert any(not e.holds for e in case.experiments if e.purpose == "fix")
