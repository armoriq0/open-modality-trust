"""Synthetic pre-commit acquisition trajectories, not evidence or authorization."""

import json
from random import Random

from .crypto import integer
from .dependencies import DependencyPolicy

SLOTS = ("sight", "tactile")
KEYS = ("display", "contact", "station", "task")
EVENTS = ((), ("display",), ("contact",), ("station",), ("task",), ("display", "contact"))
STRATEGIES = ("full", "planner", "reference", "ttl_only")


def _projection(snapshot, slot):
    # Independent, equally expressive policy: compare what each cached proof depends on.
    key = "display" if slot == "sight" else "contact"
    return snapshot[key], snapshot["station"], snapshot["task"]


def run(events, *, ttl=8, costs=(1, 5)):
    """Count hypothetical acquisitions at readiness checkpoints, not commits.

    Each tick advances selected trusted revisions; task changes or the common
    interaction deadline require both proofs. Acquisitions are instantaneous and
    successful in this model. The deadline never extends on a slot refresh.
    """
    integer(ttl, 1, 120)
    if type(costs) is not tuple or len(costs) != 2:
        raise ValueError("two integer acquisition costs required")
    prices = dict(zip(SLOTS, (integer(c, 1, 1000000) for c in costs), strict=True))
    policy = DependencyPolicy(
        sight=("display", "station"), tactile=("contact", "station"), interaction=("task",)
    )
    current = dict.fromkeys(KEYS, 0)
    cache = {strategy: {} for strategy in STRATEGIES}
    stats = {
        strategy: {"sight": 0, "tactile": 0, "cost": 0, "stale_checkpoints": 0} for strategy in STRATEGIES
    }
    deadline = 0
    checkpoints = 0
    for tick, changes in enumerate(events):
        if type(changes) is not tuple or changes not in EVENTS:
            raise ValueError("unsupported synthetic event")
        before = dict(current)
        for key in changes:
            current[key] += 1
        plan = policy.plan(before, current)
        restart = tick >= deadline or before["task"] != current["task"]
        if restart:
            deadline = tick + ttl
        reference = tuple(
            slot for slot in SLOTS if cache["reference"].get(slot) != _projection(current, slot)
        )
        planned = SLOTS if restart or plan.cancel else plan.refresh
        reference = SLOTS if restart else reference
        if planned != reference:
            raise AssertionError("planner disagrees with projected-state reference")
        selected = {
            "full": SLOTS if restart or changes else (),
            "planner": planned,
            "reference": reference,
            "ttl_only": SLOTS if restart else (),
        }
        for strategy, slots in selected.items():
            for slot in slots:
                cache[strategy][slot] = _projection(current, slot)
                stats[strategy][slot] += 1
                stats[strategy]["cost"] += prices[slot]
            if any(cache[strategy].get(slot) != _projection(current, slot) for slot in SLOTS):
                stats[strategy]["stale_checkpoints"] += 1
        checkpoints += 1
    return {"checkpoints": checkpoints, "ttl_ticks": ttl, "costs": prices, "strategies": stats}


def workload(weights, *, seed=20261220, steps=1000):
    """Fixed synthetic categorical distribution; weights are not field estimates."""
    if (
        len(weights) != len(EVENTS)
        or any(type(w) is not int or w < 0 for w in weights)
        or sum(weights) != 100
    ):
        raise ValueError("six nonnegative integer percentages summing to 100 required")
    integer(steps, 1, 100000)
    rng = Random(seed)
    for _ in range(steps):
        draw = rng.random() * 100
        for event, weight in zip(EVENTS, weights, strict=True):
            draw -= weight
            if draw < 0:
                yield event
                break


def main():
    profiles = {
        "mostly_display": (65, 25, 3, 3, 2, 2),
        "mostly_contact": (65, 3, 25, 3, 2, 2),
        "shared_churn": (45, 5, 5, 30, 10, 5),
    }
    report = {
        "scope": "synthetic readiness checkpoints; no commit, physical timing or security certification",
        "seed": 20261220,
        "event_order": EVENTS,
        "profiles": {
            name: {"weights": weights, **run(workload(weights))} for name, weights in profiles.items()
        },
    }
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
