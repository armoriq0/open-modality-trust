"""Exhaustive synthetic revision-change count comparison (not a latency benchmark)."""

import json
from itertools import product

from modality_trust.dependencies import DependencyPolicy


def run():
    policy = DependencyPolicy(
        sight=("display", "station"),
        tactile=("contact", "station"),
        interaction=("task",),
    )
    before = dict.fromkeys(("display", "contact", "station", "task"), 0)
    counts = {
        "scenarios": 0,
        "full_reacquisition": 0,
        "dependency_planner": 0,
        "reference": 0,
    }
    for bits in product((0, 1), repeat=4):
        after = dict(zip(before, bits, strict=True))
        plan = policy.plan(before, after)
        planned = 2 if plan.cancel else len(plan.refresh)
        reference = (
            2
            if after["task"]
            else int(bool(after["display"] or after["station"]))
            + int(bool(after["contact"] or after["station"]))
        )
        if planned != reference:
            raise AssertionError("planner and independent reference disagree")
        counts["scenarios"] += 1
        counts["full_reacquisition"] += 2 if any(bits) else 0
        counts["dependency_planner"] += planned
        counts["reference"] += reference
    return counts


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
