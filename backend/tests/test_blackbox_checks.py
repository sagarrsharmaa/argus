import asyncio
from functools import cache

import pytest

from blackbox.case import Case
from blackbox.checks import find_needed, started_until
from blackbox.eval_blind import (
    DRIFT,
    NAMED,
    NOISE,
    Incident,
    deploy,
    fault,
    happen,
    random_incident,
    sequences,
)
from blackbox.investigator import investigate
from blackbox.lab import FOREVER_S

BY_NAME = {incident.name: incident for incident in NAMED}


@cache
def solved(name: str) -> Case:
    return solve(BY_NAME[name])


def solve(incident: Incident) -> Case:
    world = happen(incident)
    return asyncio.run(investigate(world.telemetry, lambda: world.lab, None))


def causes(case: Case, ids: list[str]) -> set[tuple[str, str]]:
    return {(h.kind, h.target) for h in case.hypotheses if h.id in ids}


def verdict(case: Case, kind: str, target: str, role: str):
    [h] = [h for h in case.hypotheses if (h.kind, h.target, h.role) == (kind, target, role)]
    return next(c for c in case.checks if c.hypothesis_id == h.id)


@pytest.mark.parametrize(
    ("enough", "all_", "either"),
    [
        ([{"a", "b", "c"}], "abc", ""),  # only together
        ([{"a"}], "a", ""),  # one alone, the others are bystanders
        ([{"a"}, {"b"}], "", "ab"),  # either one
        ([{"a", "b"}, {"a", "c"}], "a", "bc"),  # one, and either of the others
        ([{"a", "b"}, {"a", "c"}, {"b", "c"}], "", ""),  # cannot be told apart
        ([], "", ""),  # no damage at all
    ],
)
def test_needed_and_sufficient_causes_are_told_apart(enough, all_, either):
    def damage(kept):
        return 90.0 if any(one <= kept for one in enough) else 0.0

    found = find_needed(["a", "b", "c"], damage)
    assert (found.all, found.either) == (frozenset(all_), frozenset(either))
    assert found.complete == bool(all_ or either)


def test_a_needed_cause_that_is_not_enough_leaves_the_others_open():
    def damage(kept):
        return 90.0 if "a" in kept and len(kept) >= 3 else 0.0  # and any two of b, c and d

    found = find_needed(["a", "b", "c", "d"], damage)
    assert (found.all, found.either, found.complete) == ({"a"}, frozenset(), False)


def test_the_storm():
    case = solved("storm")
    assert case.replay.fits
    assert causes(case, case.triggers) == {
        ("traffic_surge", "users"),
        ("slow_component", "redis"),
        ("lost_calls", "orders->payments"),
    }
    assert causes(case, case.sustaining) == {("retry_loop", "gateway->orders")}
    shortage = verdict(case, "capacity_shortage", "orders", "sustaining")
    assert shortage.status == "rejected"  # although more machines would help as well
    larger = [e for e in case.experiments if e.name == "Run 6 instead of 4 machines at Orders"]
    assert larger[0].holds
    removed = [e for e in case.experiments if e.purpose == "remove_cause"]
    assert [e.prevented_pct for e in removed] == [100, 100, 100]


def test_the_picture_of_the_storm_has_a_proven_circle_and_no_guess():
    case = solved("storm")
    label = {n.id: n.label for n in case.nodes}
    proven = {(label[e.source], label[e.target]) for e in case.edges if e.proven}
    assert ("Orders", "Repeated calls") in proven and ("Repeated calls", "Orders") in proven
    assert ("Slow Cache", "Cache") in proven and ("Orders", "Front door") in proven
    # No test kept only the cache or only the front door well. So these are an order in time.
    order = {(label[e.source], label[e.target]) for e in case.edges if not e.proven}
    assert {("Cache", "Orders"), ("Front door", "Customers")} <= order
    assert sum(e.loop for e in case.edges) == 2


def test_an_arrow_between_services_is_proven_by_keeping_only_its_source_well():
    seen = 0
    for name in [name for name in BY_NAME if name != "traffic x1.3 only"]:
        case = solved(name)
        nodes = {n.id: n for n in case.nodes}
        base = next(e for e in case.experiments if e.basis == "replay" and e.purpose == "baseline")
        for edge in case.edges:
            source, target = nodes[edge.source], nodes[edge.target]
            if not edge.proven or edge.loop or source.kind != "service":
                continue
            seen += 1
            [kept] = [
                e
                for e in case.experiments
                if e.name == f"Three times the machines at {source.label} from the start"
            ]
            assert source.target in base.outcome.sick and source.target not in kept.outcome.sick
            if target.kind == "users":
                assert kept.outcome.onset_s is None
            else:
                assert target.target in base.outcome.sick
                assert target.target not in kept.outcome.sick
    assert seen


def test_a_harmless_deployment_at_the_wrong_time_is_not_blamed():
    case = solved("storm + harmless deploy")
    check = verdict(case, "config_change", "notifications", "trigger")
    assert (check.status, check.reason) == ("rejected", "not_needed")
    assert len(case.triggers) == 3


def test_a_bad_deployment_starts_it_and_rolling_back_alone_is_not_enough():
    case = solved("bad deploy: pool 1")
    assert causes(case, case.triggers) == {("config_change", "orders->postgres")}
    assert causes(case, case.sustaining) == {
        ("config_change", "orders->postgres"),
        ("retry_loop", "gateway->orders"),
    }
    [alone] = [
        e
        for e in case.experiments
        if e.purpose == "fix" and [c.kind for c in e.changes] == ["rollback"]
    ]
    assert not alone.holds
    kinds = [c.kind for c in case.proposal.changes]
    assert kinds[0] == "rollback" and len(kinds) == 2


def test_two_causes_of_which_each_is_enough():
    case = solved("two causes, each enough")
    assert causes(case, case.triggers) == {
        ("traffic_surge", "users"),
        ("capacity_loss", "payments"),
    }
    assert {c.reason for c in case.checks if c.hypothesis_id in case.triggers} == {
        "either_is_enough"
    }


def test_an_incident_that_the_measurements_do_not_explain_blames_nobody():
    case = solved("storm, cache not measured")
    assert not case.replay.fits
    assert case.replay.text == (
        "Not explained: a replay of what was measured does not behave like the real incident. "
        "Something is missing, or was not measured exactly enough."
    )
    assert case.triggers == []
    reasons = {c.reason for c in case.checks if c.status == "unverified"}
    assert reasons == {"not_explained"}
    assert "not explained" in case.summary
    # What keeps it down and what helps is tested on the live copy, which needs no explanation.
    assert causes(case, case.sustaining) == {("retry_loop", "gateway->orders")}
    assert case.proposal is not None


def test_a_loop_cannot_be_proven_while_the_cause_goes_on():
    case = solved("payments crash ongoing")
    loop = verdict(case, "retry_loop", "gateway->orders", "sustaining")
    assert (loop.status, loop.reason) == ("unverified", "cannot_separate_yet")
    crash = verdict(case, "capacity_loss", "payments", "sustaining")
    assert (crash.status, crash.reason, crash.method) == ("verified", "still_present", "replay")
    assert not any(e.proven for e in case.edges if e.loop)
    assert case.status == "no_fix" and case.proposal is None
    assert any(e.purpose == "fix" for e in case.experiments)


def test_too_few_machines_for_what_arrives():
    case = solved("traffic x2.5 ongoing")
    check = verdict(case, "capacity_shortage", "orders", "sustaining")
    assert check.status == "verified" and check.method == "live_copy"


def test_a_change_and_an_outside_condition_that_both_keep_it_down():
    both = (deploy("orders->postgres", 30, pool=1), fault("crash", "payments", 1, 32, FOREVER_S))
    case = solve(Incident("both", both))
    assert causes(case, case.sustaining) == {
        ("config_change", "orders->postgres"),
        ("capacity_loss", "payments"),
    }


def test_three_of_four_changes_that_must_all_go_are_found():
    changes = (
        deploy("orders->postgres", 30, pool=1),
        deploy("orders->redis", 31, timeout_ms=3000),
        deploy("payments", 32, latency_ms=2000),
        deploy("auth", 33, latency_ms=700),
    )
    case = solve(Incident("four changes", changes))
    assert causes(case, case.sustaining) == {
        ("config_change", "orders->postgres"),
        ("config_change", "payments"),
        ("config_change", "auth"),
        ("retry_loop", "gateway->orders"),
    }
    harmless = verdict(case, "config_change", "orders->redis", "sustaining")
    assert (harmless.status, harmless.method) == ("rejected", "live_copy")
    other_loop = verdict(case, "retry_loop", "gateway->auth", "sustaining")
    assert (other_loop.status, other_loop.reason) == ("rejected", "not_what_keeps_it_down")
    assert other_loop.statement == (
        "Stopping only these repeats does not bring the shop back, so they alone are not what "
        "keeps it down."
    )


def test_nothing_is_ruled_out_if_nothing_that_was_tried_helps():
    """Payments stay slow, which nobody measures. So the change may matter as well or not."""
    faults = (
        deploy("notifications", 20, latency_ms=30),
        fault("latency", "payments", 5000, 30, FOREVER_S),
    )
    case = solve(Incident("unseen", faults, hidden=("payments",)))
    assert case.sustaining == [] and case.proposal is None
    of_now = [
        c
        for c in case.checks
        if next(h.role for h in case.hypotheses if h.id == c.hypothesis_id) == "sustaining"
    ]
    assert of_now and all(c.status == "unverified" for c in of_now)
    assert all("this is not ruled out" in c.statement for c in of_now)


def test_a_replay_that_goes_on_differently_from_the_real_shop_proves_nothing():
    """Found by the review. Near a limit, the replay recovers from an emptied line and the copy of
    the real shop does not. Both looked the same up to now."""
    case = solve(random_incident(5550176, NOISE, DRIFT))
    replay = case.replay
    assert abs(replay.observed_failed_pct - replay.replay_failed_pct) < 5
    assert not replay.fits and "from now on it behaves differently" in replay.text
    assert case.triggers == []
    for kind, target in (("capacity_loss", "payments"), ("slow_component", "gateway")):
        assert verdict(case, kind, target, "trigger").status == "unverified"
    assert verdict(case, "capacity_loss", "payments", "sustaining").status == "unverified"


def test_a_change_that_is_not_needed_is_not_called_harmless():
    """There can be two ways out, and undoing the change may be the other one."""
    faults = (
        deploy("notifications", 20, latency_ms=30),
        fault("crash", "payments", 1, 30, FOREVER_S),
    )
    check = verdict(
        solve(Incident("two ways", faults)), "config_change", "notifications", "sustaining"
    )
    assert (check.status, check.reason) == ("rejected", "not_needed")
    assert check.statement == (
        "Not needed to explain it: once this is over, the shop comes back with the change still "
        "in place: the loss of workers at Payments. In that replay it also took emptying the full "
        "line. Undoing the change might help as well."
    )


def test_a_change_that_is_not_needed_names_all_that_its_replay_did():
    faults = (
        deploy("notifications", 20, latency_ms=30),
        fault("traffic", "users", 3, 30, FOREVER_S),
    )
    case = solve(Incident("line", faults, until_s=70))
    check = verdict(case, "config_change", "notifications", "sustaining")
    assert (check.status, check.reason) == ("rejected", "not_needed")
    [replay] = [e for e in case.experiments if e.id in check.experiment_ids and "End" in e.name]
    assert "Empty the line" in replay.name
    assert "In that replay it also took emptying the full line." in check.statement


def again(name: str) -> Case:
    return solve(next(i for i in sequences() if i.name == name))


@pytest.mark.parametrize("first", ["rush x3", "rush x4"])
@pytest.mark.parametrize(
    ("second", "cause"),
    [
        ("payments crash", ("capacity_loss", "payments")),
        ("slow database", ("slow_component", "postgres")),
    ],
)
def test_what_an_earlier_fix_had_solved_is_not_blamed_for_the_next_incident(first, second, cause):
    """Found by the review: without the fix, the rush of before was enough as well."""
    case = again(f"{first}, fixed, 12 s later {second}")
    assert case.replay.fits and causes(case, case.triggers) == {cause}
    fix = verdict(case, "config_change", "orders", "trigger")
    assert (fix.status, fix.reason) == ("rejected", "not_needed")


def test_whether_an_earlier_fix_made_the_next_incident_worse_is_not_settled():
    """Found by the review. Without the fix fewer requests fail, but customers wait as long."""
    case = again("storm, fixed, 12 s later rush x2.3")
    assert causes(case, case.triggers) == {("traffic_surge", "users")}
    fix = verdict(case, "config_change", "orders", "trigger")
    assert (fix.status, fix.reason) == ("unverified", "cannot_separate_yet")
    assert fix.statement.startswith("Customers were fine with it in place")
    assert "Something else was needed" not in case.summary
    assert "Not settled is what part this had: changed settings of Orders." in case.summary


@pytest.mark.parametrize("gap", [3, 12])
@pytest.mark.parametrize("first", ["login crash", "slow front door"])
def test_trouble_that_healed_is_not_blamed_for_the_next_incident(first, gap):
    case = again(f"{first}, healed, {gap} s later storm")
    assert case.onset_s > 51 and case.replay.fits
    assert causes(case, case.triggers) == {
        ("traffic_surge", "users"),
        ("slow_component", "redis"),
        ("lost_calls", "orders->payments"),
    }


def test_it_does_not_say_that_customers_were_in_trouble_when_they_were_fine():
    faults = (fault("crash", "auth", 1, 30, 50), fault("crash", "payments", 1, 55, FOREVER_S))
    case = solve(Incident("just now", faults, until_s=59))
    assert case.onset_s < 31  # too early for a second incident
    check = verdict(case, "capacity_loss", "payments", "trigger")
    assert (check.status, check.reason) == ("unverified", "cannot_separate_yet")
    assert check.statement.startswith("Customers were fine again for a moment before it began")


def test_a_cause_is_only_enough_if_its_trouble_begins_in_time():
    def damage(kept):
        return 90.0 if kept else 0.0

    found = find_needed(["old", "new"], damage, lambda kept: "new" in kept)
    assert (found.all, found.either) == (frozenset(), frozenset({"new"}))


def test_customers_who_still_wait_are_not_called_fine():
    """A shorter line turns waiting into failing. Without it nobody fails, but all wait."""
    faults = (deploy("orders", 20, queue=100), fault("traffic", "users", 2.3, 30, FOREVER_S))
    case = solve(Incident("short line", faults, until_s=48))
    change = verdict(case, "config_change", "orders", "trigger")
    assert change.status == "verified"
    assert change.statement.endswith("but customers are still kept waiting too long.")
    rush = verdict(case, "traffic_surge", "users", "trigger")
    assert rush.statement == (
        "In a replay without the extra customer requests, none of this happens."
    )


def test_what_started_it_is_judged_until_the_next_cause_began():
    """A second storm does damage of its own, with or without the causes of the first one."""
    again = tuple(
        f.model_copy(update={"start_s": f.start_s + 65, "end_s": f.end_s + 65})
        for f in BY_NAME["storm"].faults
    )
    case = solve(Incident("twice", (*BY_NAME["storm"].faults, *again), until_s=115))
    assert case.replay.fits and causes(case, case.triggers) == {
        ("traffic_surge", "users"),
        ("slow_component", "redis"),
        ("lost_calls", "orders->payments"),
    }
    whole, trimmed = (
        e for e in case.experiments if e.basis == "replay" and e.purpose == "baseline"
    )
    assert whole.name == "Everything that was measured"
    assert trimmed.name == "Everything that was measured, up to second 95"
    assert trimmed.window_s < whole.window_s


@pytest.mark.parametrize(
    ("later", "until_s"), [([], 100), ([95], 95), ([33], 40.6), ([95, 60], 60), ([120], 100)]
)
def test_the_first_seconds_always_count(later, until_s):
    assert started_until(30.6, later, 100) == until_s


def test_what_began_after_the_trouble_did_not_start_it():
    late = fault("latency", "auth", 50, 40, 60)
    case = solve(Incident("late", (fault("crash", "payments", 1, 30, 50), late)))
    check = verdict(case, "slow_component", "auth", "trigger")
    assert (check.status, check.reason) == ("rejected", "began_too_late")


@pytest.mark.parametrize(
    ("kind", "target", "size", "blamed"),
    [
        ("crash", "auth", 1, ("capacity_loss", "auth")),
        ("latency", "gateway", 400, ("slow_component", "gateway")),  # slow, but nothing fails
    ],
)
def test_a_shop_that_recovers_by_itself_gets_no_fix(kind, target, size, blamed):
    case = solve(Incident("passing", (fault(kind, target, size, 30, 60),), until_s=61))
    assert case.status == "recovering"
    assert case.proposal is None and case.sustaining == []
    assert causes(case, case.triggers) == {blamed}
    assert not any(e.purpose == "fix" for e in case.experiments)


@pytest.mark.parametrize("name", [name for name in BY_NAME if name != "traffic x1.3 only"])
def test_every_verdict_says_what_it_rests_on(name):
    case = solved(name)
    experiments = {e.id: e for e in case.experiments}
    assert len(case.checks) == len(case.hypotheses)
    for check in case.checks:
        assert check.statement.endswith(".")
        if check.status == "verified":
            assert check.control and check.result
            used = [experiments[i] for i in check.experiment_ids]
            assert len(used) >= 2 and all(e.basis == check.method for e in used)
        assert "None" not in check.statement + check.control + check.result
