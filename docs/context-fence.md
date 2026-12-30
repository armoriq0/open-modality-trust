# Durable whole-context fence for v2 composition

A fresh signature can still refer to an abandoned logical context. The trusted
application can now advance an audience-wide, monotonically increasing revision
in the verifier's SQLite database. This is a conservative whole-context
invalidation primitive, not the selective dependency planner.

```python
revision = gateway.context_revision()
old = gateway.challenge_set(action, expected_context_revision=revision)
# The trusted application learns the logical context is no longer applicable.
revision = gateway.advance_context(expected_revision=revision)
new = gateway.challenge_set(action, expected_context_revision=revision)
# Acquire both new proofs; separately verify the still-current owner grant.
```

Issuance stores a binding from the interaction to the current revision in the
same transaction as the challenge set. Supplying the expected revision is
optional for existing callers, but recommended for an application making a
decision from a previously read revision. An advance requires an exact expected
revision; stale requests fail rather than silently advancing again. Revision
zero initializes each audience, and revisions never wrap or reset.

The existing composition commit checks this binding before appraisal and again
inside its receipt write transaction. An advance that wins the write lock
invalidates every outstanding v2 composition for that audience, even if both
signatures and the owner grant remain current. Selective refresh cannot revive a
stale interaction. If commit wins first, the historical receipt remains valid.
A new interaction can use the same unconsumed and still-current exact-profile
grant, but needs both new proofs. Other audiences are unaffected.

There is no wire-format or receipt-format change. Context revision is verifier
state, not a new guarantee asserted by signers. Existing v1 operations and the
separate voice handoff path are outside this fence.

**Upgrade:** quiesce all writers and readers using the old composition gateway
before upgrading a shared database. Previously issued v2 interactions lacking a
revision binding fail closed; reacquire both proofs. Old binaries do not enforce
this fence, so mixed-version deployment and database rollback are unsupported.

The application, verifier, database and clock are trusted as before. This
mechanism does not authenticate context sources, discover dependencies, establish
physical freshness, provide cross-process atomicity with external reality, or
revoke owner permission. A context change that is never reported cannot be
detected. A caller must coordinate logical context updates with the trusted
advance operation; a revision read alone does not freeze external state.
The next section adds a bounded selective revision primitive.

Run from the umbrella root after `make install`:

```sh
python -m pytest -q core/tests/test_context_fence.py
make check
```

## Selective logical slot fences

For context updates affecting a known subset of the two modality slots, the
trusted application can advance just those slot revisions. This is the
transactional enforcement primitive for a future named-dependency planner,
not automatic dependency discovery. Slot revisions are audience-wide and
monotonic; whole-context advances still invalidate every outstanding set.

```python
snapshot = gateway.context_snapshot()
old = gateway.challenge_set(
    action,
    expected_context_revision=snapshot["revision"],
    expected_slot_revisions=snapshot["slots"],
)
# The application learns that the display context alone changed.
slots = gateway.advance_slot_context(
    expected_context_revision=snapshot["revision"],
    expected_revisions={"sight": snapshot["slots"]["sight"]},
)
new = gateway.refresh_challenge(
    action, old["interaction_id"], "sight",
    expected_nonce=old["challenges"]["sight"]["nonce"],
    expected_slot_revision=slots["sight"],
)
# Acquire the replacement sight proof; retain and independently verify the
# original tactile proof and independent current owner grant at commit.
```

Issuance stores both slot revisions with the interaction under the write lock.
An advance atomically compares the whole-context revision and all affected
slot revisions before incrementing them. If a shared dependency changes, advance
both slots in the same call. The verifier rejects any outstanding set with
a stale slot binding, including when the advance wins during appraisal.
Refreshing a slot retires its old nonce and updates only that binding in the
same transaction. When both slots are stale, refreshing one cannot enable a
receipt until the other has also been refreshed. Both proofs must still pass
all existing checks and the deadline cannot be extended. Neither operation
changes grants, profile, wire format or historical receipts.

A stale snapshot may optionally be rejected at issuance with
`expected_slot_revisions` and at refresh with `expected_slot_revision`.
The trusted application must report all affected slots atomically; if unsure,
advance the whole context. A complete named-dependency registry and its
integration with the advisory planner are not implemented here.
The batch refresh integration from PR #10 is reconciled here with the slot
fences: every selected slot binding is updated within the same refresh
transaction, retaining the whole-context fence and all nonce checks.

On upgrade from the whole-context-only implementation, interactions missing
slot bindings fail closed at commit and refresh; reacquire a new set. Mixed
versions, database rollback, omitted context changes and external effects
remain outside the guarantee.

## Inspect the outstanding slot refresh plan

A trusted SDK caller can read the exact persisted interaction and current
logical slot revisions in one SQLite read snapshot:

```python
plan = gateway.reacquisition_plan(action, old["interaction_id"])
refresh = plan["refresh"]
if refresh:
    current = gateway.refresh_challenges(
        action, old["interaction_id"],
        expected_nonces={slot: inputs["expected_nonce"] for slot, inputs in refresh.items()},
        expected_slot_revisions={
            slot: inputs["expected_slot_revision"] for slot, inputs in refresh.items()
        },
    )
    # Acquire replacement proofs only for the selected slots.
```

The plan identifies only stale logical slot bindings and returns the nonce
and slot revision needed for the existing compare-and-swap refresh API.
It does not rotate challenges, extend the deadline, inspect evidence or check
the owner grant. An empty plan means no reported slot change requires refresh,
not that any proof or permission is currently valid. Cancelled, consumed,
expired, foreign-audience, whole-context-stale and policy-mismatched sets are
denied; a new interaction may be necessary. A plan is not a lease: a concurrent
advance or refresh can invalidate its inputs. Obtain a new plan on a stale
compare-and-swap result. The batch requires a nonempty nonce map and, when
provided, a revision map covering exactly those slots. All comparisons precede
mutation; nonce retirement, replacement insertion, interaction and slot-binding
updates commit together. A failed comparison or storage error changes nothing.
The single-slot SDK delegates to the batch implementation. A subset refresh
leaves unselected bindings unchanged; stale unselected slots still block commit.
The final commit still checks every proof, revision, revocation, grant and
deadline under the existing write lock.

This is the persisted-state counterpart to the advisory named-dependency
planner; it does not infer dependencies, observe physical changes or provide
external-effect atomicity.

## Executable comparison with full reacquisition

After `make install`, run from the umbrella root:

```sh
python -m modality_trust.reacquisition_demo
python -m pytest -q core/tests/test_reacquisition_demo.py
```

The demo executes eight isolated local interactions: no reported change, sight
only, tactile only and both slots, each under full or selective reacquisition.
Both strategies use the same exact action, permission profile, logical time and
original deadline. Full reacquisition cancels the old set and obtains both
proofs; selective reacquisition consumes the persisted refresh plan and obtains
only affected proofs. Both use real QR raster encoding/decoding and generated
force traces. After a reported change, a restart and a stale-pair submission
precede recovery; the stale pair must also fail against the refreshed set.
Both strategies must produce exactly one receipt and reject replay.

The output counts actual successful adapter invocations, including the initial
two acquisitions, and records which original proofs were retained. It does not
measure physical acquisition latency, sensor truth or real-world workloads.
The keys and SQLite databases are temporary; no recorded benchmark is modified.
This complements PR #9's synthetic longitudinal dependency experiment, rather
than repeating its cost model. Selective checkpoints now rotate all affected
challenges and their durable bindings in one transaction, before acquiring
replacement proofs. This changes transaction boundaries, not acquisition counts.


## Longitudinal checkpoint comparison

The same command now also emits a separate `traces` array. Each trace reports
every trusted context notification durably, restarts the verifier, and attempts
the stale pair before acquiring at a checkpoint. Multiple changes to one slot
between checkpoints coalesce into one replacement acquisition. Both the full
and selective strategies receive the same notifications and acquire at the same
checkpoints, including empty checkpoints. The original deadline is fixed; each
trace ends in one receipt and rejects replay.

The three deterministic traces cover repeated sight updates before a checkpoint,
alternating updates across checkpoints, and a shared update followed by a
tactile update. The output includes per-checkpoint acquisition counts, totals
and stale-probe counts. This evaluates actual adapter invocation counts under
reported logical changes, not the cost model in PR #9. It does not claim that
a deferred acquisition is appropriate when an action must be committed earlier,
nor that context notifications are authenticated or complete. The sample clock
advances one tick per notification, and the trace is bounded by the original
30-tick challenge lifetime. No new physical-channel or production measurements
are claimed. Run the focused tests above to reproduce the comparison.
