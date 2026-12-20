from itertools import product

import pytest

from modality_trust.dependency_experiment import EVENTS, run, workload


def test_hand_calculated_trajectory():
    result = run([(), ("display",), (), ("contact",), (), ("task",)], ttl=4)["strategies"]
    assert result["planner"] == {"sight": 4, "tactile": 4, "cost": 24, "stale_checkpoints": 0}
    assert result["full"] == {"sight": 5, "tactile": 5, "cost": 30, "stale_checkpoints": 0}
    assert result["ttl_only"] == {"sight": 3, "tactile": 3, "cost": 18, "stale_checkpoints": 3}
    assert result["reference"] == result["planner"]


def test_refresh_does_not_extend_common_deadline():
    result = run([(), ("display",), ()], ttl=2)["strategies"]
    assert result["planner"]["sight"] == 3
    assert result["planner"]["tactile"] == 2
    assert result["ttl_only"]["stale_checkpoints"] == 1


def test_weighted_cost_distinguishes_same_acquisition_counts():
    sight = run([(), ("display",)])["strategies"]["planner"]
    tactile = run([(), ("contact",)])["strategies"]["planner"]
    assert sight["sight"] + sight["tactile"] == tactile["sight"] + tactile["tactile"]
    assert sight["cost"] == 7 and tactile["cost"] == 11


@pytest.mark.parametrize("ttl", [1, 2, 4])
def test_exhaustive_short_trajectories(ttl):
    for events in product(EVENTS, repeat=3):
        stats = run(events, ttl=ttl)["strategies"]
        assert stats["planner"] == stats["reference"]
        assert stats["planner"]["stale_checkpoints"] == stats["full"]["stale_checkpoints"] == 0
        assert stats["planner"]["cost"] <= stats["full"]["cost"]


def test_workload_is_repeatable():
    weights = (65, 25, 3, 3, 2, 2)
    assert list(workload(weights, steps=20)) == list(workload(weights, steps=20))
    assert list(workload((0, 100, 0, 0, 0, 0), steps=5)) == [("display",)] * 5


@pytest.mark.parametrize("ttl", [0, True, 121])
def test_bad_ttl(ttl):
    with pytest.raises(ValueError):
        run([()], ttl=ttl)


def test_unknown_event_rejected():
    with pytest.raises(ValueError):
        run([("unknown",)])
