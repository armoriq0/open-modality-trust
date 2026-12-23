# RFC: Context-bound multimodal evidence composition

Status: initial sight/tactile conjunction implemented and tested; voice is a
separate adapter increment. 2026-12-08. See the
[implemented v2 profile](../spec/composition-profile.md). This is a bounded local
experiment, not a general composition proof or physical deployment.

## Research question

Can an agent compose independently authenticated observations without laundering authority or replaying evidence collected for a different interaction? The current single-modality local receipt is a useful baseline. A first incremental experiment should require sight AND tactile observations under one exact action, then map voice evidence to the same design without claiming physical association.

## Proposed contract

- Define a versioned composition profile with a canonical digest covering the audience, action (including arguments and purpose), required modality set, permitted assumptions and policy version. The trusted verifier, not the agent, selects this profile.
- Mint one unpredictable interaction identifier, distinct challenge nonces per required modality, and a bounded validity window. Persist the exact challenge set and profile digest. Evidence binds its own challenge; the verifier checks the complete stored set, not just equal session strings.
- Use distinct modality trust roots and independent appraisal. Return modality-indexed guarantees, not a union that would imply a new physical guarantee. The initial predicate is conjunction of signed statement and reported contact/pattern; no co-location, toucher identity or human consent follows.
- Issue owner authorization separately, cryptographically bound to the composition profile and exact action. A grant for conjunction must not be accepted through the ordinary single-modality path. Use a new version/domain and reject unsupported versions rather than silently dropping the requirement.
- In the local receipt transaction, recheck time, issuer and grant revocation, one-use state, exact challenge set and policy version; consume all challenges and the grant atomically with the receipt. Failure consumes nothing. Do not generalize SQLite atomicity to external effects.

## Evaluation

Compare a single-modality baseline, a naive aggregation control (isolated simulation only), and the context-bound conjunction. Pre-register a matrix of benign completions, missing evidence, cross-interaction splicing, changed action/purpose/audience/arguments, wrong modality or issuer, profile downgrade, expiry, revocation between appraisal and commit, rollback and concurrent attempts. Record acceptance/rejection and reasons, latency, evidence acquisition count and receipt count. Compare against an equivalently strict typed authorization baseline to distinguish composition benefits from stronger policy.

Acceptance criteria: valid fresh conjunctive evidence plus a valid grant produces exactly one local receipt; all negative fixtures fail closed; no partial consumption on failure; concurrent successful requests cannot duplicate receipt; old single-modality behavior remains unchanged for its own grants. Preserve prior measured artifacts and record new results separately.

## Integration sequence

1. Establish profile and transaction semantics here.
2. OpenAST and OpenATT supply modality-specific conformance cases using their existing sign/appraise boundaries; do not extend what their observations prove.
3. OpenAVT maps protected authenticated voice request context to the profile using an explicit adapter and independent authorization, with replay/relay limits documented. Voice remains outside the initial two-modality predicate.
4. Update umbrella pins and run cross-repository conformance only after compatible child changes land.

Related workspaces: https://github.com/armoriq0/openast, https://github.com/armoriq0/openatt, https://github.com/armoriq0/openavt.

Open questions: policy versioning and migration, whether evidence can be selectively reacquired without weakening the complete binding, and how to account for transport/channel assumptions in cross-modality inference. No novelty or experimental outcome is asserted yet.
