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
Selective revision tracking is a separate research step.

Run from the umbrella root after `make install`:

```sh
python -m pytest -q core/tests/test_context_fence.py
make check
```
