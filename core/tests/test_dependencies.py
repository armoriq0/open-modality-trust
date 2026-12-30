"""Direct dependencies, conservative fallback and a finite reference comparison."""

from itertools import product

import pytest

from modality_trust.dependencies import DependencyPolicy, ReacquisitionPlan


@pytest.fixture
def policy():
    return DependencyPolicy(
        sight=("display", "station"),
        tactile=("contact", "station"),
        interaction=("task",),
    )


@pytest.mark.parametrize("bits", list(product((0, 1), repeat=4)))
def test_matches_independent_reference(policy, bits):
    before = dict.fromkeys(("display", "contact", "station", "task"), 0)
    after = dict(zip(before, bits, strict=True))
    # Reference compares each complete projected context, not the planner's set intersection.
    if after["task"] != before["task"]:
        expected = ReacquisitionPlan(True, (), "interaction-context-changed")
    else:
        refresh = tuple(
            slot
            for slot, keys in (("sight", ("display", "station")), ("tactile", ("contact", "station")))
            if tuple(before[k] for k in keys) != tuple(after[k] for k in keys)
        )
        expected = ReacquisitionPlan(False, refresh, "dependencies-changed" if refresh else "unchanged")
    assert policy.plan(before, after) == expected


@pytest.mark.parametrize("bad", [{}, {"extra": 1}, {"display": True}, {"display": -1}, {"display": 1.5}])
def test_unknown_or_malformed_snapshot_cancels(policy, bad):
    before = dict.fromkeys(policy.keys, 1)
    after = {**before, **bad} if bad else {}
    assert policy.plan(before, after) == ReacquisitionPlan(True, (), "unknown-context")
    assert policy.plan(after, before).cancel


def test_missing_key_with_unknown_replacement_cancels(policy):
    before = dict.fromkeys(policy.keys, 1)
    after = dict(before)
    del after["display"]
    after["unknown"] = 1
    assert policy.plan(before, after).cancel


def test_revision_regression_cancels_even_if_another_key_advances(policy):
    before = dict.fromkeys(policy.keys, 1)
    after = dict(before, display=0, contact=2)
    assert policy.plan(before, after) == ReacquisitionPlan(True, (), "revision-regressed")


def test_policy_copies_inputs_and_global_dependency_takes_precedence():
    sight = ["display", "task"]
    policy = DependencyPolicy(sight=sight, tactile=["contact"], interaction=["task"])
    sight.clear()
    before = dict.fromkeys(policy.keys, 0)
    assert policy.plan(before, dict(before, task=1)).cancel
    assert policy.plan(before, dict(before, display=1)).refresh == ("sight",)


@pytest.mark.parametrize("keys", [[], ["x", "x"], "display", [True], ["bad key"]])
def test_invalid_configuration_is_rejected(keys):
    with pytest.raises(ValueError):
        DependencyPolicy(sight=keys, tactile=["contact"], interaction=["task"])
