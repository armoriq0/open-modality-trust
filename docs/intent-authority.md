# Opt-in intent authority boundary (local reference)

The first increment of the physical-interface intent assurance sprint is an
independent authority precheck, not a change to v1/v2 evidence or grants.
The application maps a trusted pickup request to an immutable core Action:
principal, collect, order/42, pickup, and exactly
{"changes":[],"extra_payment_cents":0}. It supplies this expected action and
an opaque authority token to a configured IntentProvider. The provider returns
a VerifiedIntent snapshot or raises Denied. The snapshot is not a transferable
credential. Recheck the original authority at the participating effect boundary;
the snapshot alone cannot authorize a step.

The LocalReferenceProvider uses a distinct signed kind and configured issuer
keys, audience, trusted clock, exact canonical action comparison, bounded
validity and a local SQLite revocation store scoped by issuer and intent ID.
Revocations survive restart and predate verification; missing database tables
fail closed. Revocation checks are point-in-time, not atomic with an external
effect. Trusted applications must configure independent authority and observation
keys. Synthetic issuance is a fixture-only helper, not an API for an agent.
There is no replay consumption or effect in this increment; repeated checks
are intentional and later profiles must separately prevent duplicate effects.
No new v1/v2 grant is minted. No changes to existing signing or receipt formats.

## ArmorIQ boundary and missing contract

The public [SDK session documentation](https://docs.armoriq.ai/sdk/sessions)
describes start_plan, check(name, args), report and complete_plan. SDK 1.0
[enforcement documentation](https://docs.armoriq.ai/sdk/reference/enforcement-modes)
places checks at the remote service and fails closed on connectivity failure.
The [December 23 release note](https://armoriq.ai/blogs/weekly-updates-12-14-12-20)
describes 1.0.2 and removal of local token verification. An allow result is
not itself a portable independently verifiable authority credential with the
fields of this local profile. No production token format, issuer key, session
or revocation endpoint is assumed here. The SDK package and live service have
not been exercised. No SDK dependency, credentials or internal specification
is included. A real provider needs a documented authenticated mapping of
principal, audience, purpose, exact operation/resource/arguments and current
authorization/revocation, plus a defined effect boundary and contract tests.
Do not label local tokens ArmorIQ tokens.

## Reproduce

After installing the core (or running make install in a recursive workspace):

    python -m modality_trust.intent_demo
    python -m pytest -q core/tests/test_intent_authority.py

The CLI creates only a temporary database and ephemeral synthetic key; it
checks an exact pickup, rejects another order, and rejects the original
authorization after revocation. It deliberately executes no effect. Tests
exercise forged/tampered tokens, wrong audience/principal/purpose/action,
exact arguments (including bool vs int), expiry, role separation and durable
revocation. Voice, visual and tactile evidence remain independent of authority.
No claim of physical association, consent, real order collection, or
production interoperability is made.
