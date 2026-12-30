# Trusted context revision planner (experimental)

The SDK in `modality_trust.dependencies` maps explicitly declared context
dependencies to the sight and tactile slots, or to cancellation of the whole
interaction. It compares complete monotonic integer revision snapshots. The
policy is copied into immutable sets; a shared dependency can affect both slots.
Missing, unknown, malformed or regressed revisions require cancellation. A
whole-interaction dependency always takes precedence.

```python
from modality_trust.dependencies import DependencyPolicy

policy = DependencyPolicy(
    sight=("display", "station"),
    tactile=("contact", "station"),
    interaction=("task",),
)
previous = {"display": 1, "contact": 1, "station": 1, "task": 1}
current = dict(previous, display=2)
plan = policy.plan(previous, current)
assert not plan.cancel and plan.refresh == ("sight",)
```

A trusted application should serialize context updates with its own decision
loop, immediately invalidate affected challenges using their current nonces, and
obtain replacement evidence before submitting a receipt. On cancellation, call
`cancel_interaction`; for a singleton plan, call `refresh_challenge`. For a
two-slot plan use the atomic batch primitive once available on the same checkout,
or cancel the interaction and obtain both fresh proofs. Never perform two
independent refreshes as a substitute for an atomic update. An unchanged plan is
not permission to act. All evidence, scope, expiry, revocation and one-use state
must still be checked by the existing composition gateway.

This planner is advisory: it is not persisted in the verifier, does not observe
the world, authenticate revisions, infer dependencies, detect missing declarations,
or guarantee atomicity between a real context update and a receipt. Snapshots must
be from a complete trusted source with monotonic revisions for every relevant
change (including a change away and back), and the same fixed dependency policy.
If policy, action, authority, identity or capture assumptions change, cancel
rather than reuse. The application must handle races and denied refreshes without
blind retries. No wire-format, proof semantics or owner permission changes.
Physical association and human consent remain unsupported.

## Reproduce the finite comparison

After `make install` in the recursive workspace:

```sh
python -m pytest -q core/tests/test_dependencies.py
python scripts/benchmark_dependencies.py
```

The script enumerates all 16 binary change masks over display, contact, station
(shared), and task (whole-interaction). It compares counts of newly needed proofs
against full reacquisition on every nonempty change and an equally expressive
independent direct policy reference. All masks have equal weight by construction;
this is a synthetic acquisition-count experiment, not a workload frequency,
latency, physical acquisition or security superiority claim. Unknown context
cancels and is covered separately by tests. No historical measurements are changed.


## Longitudinal acquisition-cost experiment

Run the seeded synthetic readiness experiment after installing the core:

```sh
python -m modality_trust.dependency_experiment
python -m pytest -q core/tests/test_dependency_experiment.py
```

Each of three illustrative workload distributions has 1,000 logical readiness
checkpoints, an eight-tick common deadline, and acquisition costs of one unit
for sight and five for tactile. The JSON report records the seed, ordered event
categories, distribution weights, per-slot counts, total costs and stale
checkpoints for four strategies. Full reacquisition reacts to every context
change; the dependency planner refreshes affected slots; an equally expressive
reference compares cached per-slot context projections; a TTL-only negative
control responds to task changes and expiry but ignores other revisions. Every
strategy starts with two acquisitions. Task changes and expiry restart the
interaction; other refreshes do not extend its original deadline.

This is a hypothetical pre-commit acquisition model, not repeated use of one-use
grants. It assumes complete trusted revision reporting, instantaneous successful
acquisition, equal deadlines, and known costs. A stale checkpoint means that a
cached projection does not match current logical context; it is NOT a successful
verifier commit. The TTL-only strategy is an intentionally weaker negative
control and not an authorization policy. No proof signing, physical capture,
gateway transaction, grant reuse, wall-clock latency or external effect is
simulated. The reference has the same dependencies, so agreement is expected;
the experiment does not establish superiority to an equally expressive policy.
The synthetic workload weights and costs are not field measurements. Existing
recorded evidence is unchanged; use a fresh ignored output path if saving JSON.
