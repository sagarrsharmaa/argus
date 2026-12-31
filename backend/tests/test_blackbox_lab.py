import copy
import pickle
import traceback

import pytest

from blackbox.case import SettingChange
from blackbox.config import Fault, Mitigation, Scenario
from blackbox.engine import Simulation
from blackbox.flagship import retry_storm, shop
from blackbox.lab import Lab, LabError
from blackbox.live import LiveShop, storm_faults
from blackbox.recorder import ConfigChange, Disturbance
from blackbox.score import score

LINE = SettingChange(kind="load_shedding", target="orders", changes={"queue": 100})
MEASURED = [
    Disturbance("traffic_surge", "users", 1.3, 30, 90),
    Disturbance("slow_component", "redis", 100, 30, 90),
    Disturbance("lost_calls", "orders->payments", 0.05, 30, 90),
]


STORM = retry_storm().faults


def at(time_s: float, faults=STORM, mitigations=()) -> Simulation:
    scenario = Scenario(config=shop(), faults=faults, mitigations=mitigations, duration_s=1000)
    return Simulation(scenario).run(time_s)


def until(end_s: float) -> tuple[Fault, ...]:
    return tuple(f.model_copy(update={"end_s": end_s}) for f in retry_storm().faults)


def test_a_copy_never_changes_the_shop():
    sim = at(100)
    before = sim.snapshot()
    lab = Lab(before)
    first = lab.try_now([LINE])
    lab.try_now(empty_line="orders")
    assert sim.snapshot() == before
    assert lab.try_now([LINE]) == first


def test_a_copy_tells_nothing_about_when_a_hidden_fault_ends():
    tries = [((), None), ([LINE], None), ((), "orders")]
    soon, late = Lab(at(60, until(60.1)).snapshot()), Lab(at(60, until(900)).snapshot())
    assert [soon.try_now(*t) for t in tries] == [late.try_now(*t) for t in tries]
    assert soon.try_now().final_failed_pct == 100


def test_a_copy_tells_nothing_about_faults_that_have_not_begun():
    planned = Fault(kind="crash", target="orders", start_s=31, end_s=90)
    assert Lab(at(30, (planned,)).snapshot()).try_now() == Lab(at(30, ()).snapshot()).try_now()


def test_nothing_leads_from_a_lab_to_the_faults_by_accident():
    lab = Lab(at(60).snapshot())
    assert repr(lab) == "Lab()"
    assert [name for name in dir(lab) if not name.startswith("_")] == ["replay", "try_now"]
    for duplicate in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises((TypeError, pickle.PicklingError)):
            duplicate(lab)
    with pytest.raises(LabError) as caught:
        lab.try_now([SettingChange(kind="pool_size", target="nowhere", changes={"pool": 3})])
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    [*_, last] = traceback.walk_tb(caught.value.__traceback__)
    assert set(last[0].f_locals) == {"self", "changes", "empty_line"}
    assert str(caught.value) == "This change cannot be tried on a copy."


@pytest.mark.parametrize(
    "change",
    [
        SettingChange(kind="scale_out", target="orders", changes={"replicas": 0}),
        SettingChange(kind="scale_out", target="orders", changes={"latency_ms": 1}),
        SettingChange(kind="retry_policy", target="orders", changes={}),
    ],
)
def test_only_changes_an_operator_could_make_are_possible(change):
    with pytest.raises(LabError):
        Lab(at(100).snapshot()).try_now([change])


def test_emptying_the_line_brings_the_collapsed_shop_back():
    lab = Lab(at(100).snapshot())
    assert lab.try_now().recovery_s is None
    emptied = lab.try_now(empty_line="orders")
    assert emptied.recovery_s < 3 and emptied.failed_pct < 1
    assert lab.try_now(empty_line=["orders", "payments"]).recovery_s < 3
    with pytest.raises(LabError):
        lab.try_now(empty_line="nowhere")


def test_a_rollback_undoes_a_deployment_and_an_earlier_fix_in_the_right_order():
    deploy = Fault(
        kind="deploy", target="orders->postgres", start_s=30, end_s=900, changes={"pool": 1}
    )
    earlier = Mitigation(kind="pool_size", target="orders->postgres", at_s=20, changes={"pool": 30})
    lab = Lab(at(80, (deploy,), (earlier,)).snapshot())
    rollback = SettingChange(kind="rollback", target="orders->postgres")
    assert lab.try_now([LINE]).recovery_s is None  # the deployment came last and is in force
    assert lab.try_now([rollback]).recovery_s is None
    assert lab.try_now([rollback, LINE]).recovery_s < 3


def test_a_copy_of_the_live_shop_goes_on_like_the_live_shop():
    live = LiveShop()
    live.advance(300)
    live.inject(storm_faults())
    live.advance(700)
    predicted = Lab(live._sim.snapshot()).try_now()
    rows = [tick.users for tick in live.advance(1200)]
    failed = sum(row.failed_rps for row in rows)
    total = failed + sum(row.success_rps for row in rows)
    assert predicted.failed_pct == pytest.approx(100 * failed / total, abs=0.01)


def test_a_replay_of_the_measured_inputs_behaves_like_the_storm():
    real = score(simulate_until(100))
    lab = Lab(at(100).snapshot())
    replayed = lab.replay(MEASURED, shop(), since_s=30, until_s=100)
    assert replayed.failed_pct == pytest.approx(real.failed_pct, abs=1)
    assert replayed.onset_s == pytest.approx(30.6, abs=0.2)
    without = lab.replay(MEASURED[1:], shop(), since_s=30, until_s=100)
    assert without.failed_pct == 0 and without.onset_s is None


def simulate_until(time_s: float):
    return at(time_s).result()


def test_a_replay_never_reads_the_hidden_faults():
    sick, well = Lab(at(100).snapshot()), Lab(at(100, ()).snapshot())
    changes = [ConfigChange(40, "deploy", "orders", {"queue": 100})]
    for disturbances in ((), MEASURED):
        assert sick.replay(disturbances, shop(), changes, since_s=30, until_s=100) == well.replay(
            disturbances, shop(), changes, since_s=30, until_s=100
        )


def test_a_replay_can_go_on_with_a_condition_ended_and_a_line_emptied():
    lab = Lab(at(60, ()).snapshot())
    ended = [Disturbance(d.kind, d.target, d.magnitude, d.start_s, 60) for d in MEASURED]
    more = dict(since_s=30, until_s=120, judge_from_s=60)
    assert lab.replay(ended, shop(), **more).recovery_s is None
    assert lab.replay(ended, shop(), empty_line="orders", **more).recovery_s < 3


def test_impossible_replays_are_an_error_and_not_a_crash():
    lab = Lab(at(10, ()).snapshot())
    with pytest.raises(LabError):
        lab.replay(
            [Disturbance("slow_component", "nowhere", 5, 1, 2)], shop(), since_s=0, until_s=9
        )
