# Implemented conjunction profile v2

This opt-in profile is implemented in `modality_trust.composition`. The original
[local profile v1](local-profile.md), signing domain, grants and single-modality
gateway remain unchanged. The initial v2 predicate requires **sight AND tactile**.

The trusted `CompositionGateway` selects an immutable `CompositionProfile` for
an `Action`. Its digest covers version 2, audience, the complete action
(principal, operation, resource, purpose and arguments), exact request digest,
both required modalities, modality-indexed required guarantees, permitted
assumptions and policy version. Agents cannot choose a weaker profile at commit.

`challenge_set(action)` persists one unpredictable interaction identifier and two
distinct unpredictable nonces. Each challenge has exactly `v`, `audience`,
`modality`, `nonce`, `interaction_id`, `request_digest`, `profile_digest`,
`issued_at` and `expires_at`. The lifetime is 1–120 seconds. The complete set and
profile are stored, together with each exact challenge. Equal interaction strings
alone are insufficient. Every signed response covers its full challenge plus its
existing modality-specific observation; the observation's meaning is unchanged.

The envelope has exactly `protected` and `signature`; protected fields are exactly
`v=2`, `kind`, `issuer`, `body`. Ed25519 signs
`OpenModalityTrust/composition/2` followed by a zero byte and the restricted
canonical protected JSON bytes. The codec and bounds are the v1 codec,
not RFC 8785. Evidence kinds are `sight-evidence` and `tactile-evidence`;
authorization uses `composition-grant`. Unsupported versions fail closed.
v1 and v2 credentials cannot be substituted for one another.

`grant(owner, gateway.profile(action), now=...)` supplies independent owner
authorization. Its body contains `id`, `principal`, `audience`, `request_digest`,
`profile_digest`, `required_modalities`, `policy_version`, `issued_at` and
`expires_at`. Registration records its complete token digest; revocation tombstones
apply even before registration. The lifetime is 1–3600 seconds. Owner keys and
both modality key sets must be disjoint. Enrollment, the verifier process, clock
and SQLite administrator remain trusted.

`commit_composition(evidence, token, action, interaction_id)` accepts exactly two
slots, independently verifies each issuer and appraises its observation, then
compares each full challenge with the stored set. Under one SQLite write
transaction it rechecks current policy/profile, exact interaction and challenge
rows, expiry, issuer/grant revocation, token digest and consumption state.
Both challenges, interaction, grant and one receipt commit together; failure
rolls them all back. Concurrent duplicates yield at most one receipt.

The receipt indexes guarantees and assumptions by modality. Sight establishes a
signed statement; tactile establishes reported contact and public pattern match
under the trusted controller/sensor-path assumption. Permission is a separate
`authorization` field. No union or additional co-location, physical resource
association, toucher identity or human consent guarantee is derived. Raw evidence,
grants and nonces are omitted. This transaction covers only the local ledger,
never a remote operation or actuator.

Policy is durable. Constructor settings initialize a new database; restart reads
its persisted policy. Only trusted administration calls `configure_policy`.
Changing assumptions requires a new policy version. Previously used versions
cannot be restored, so migrations cannot resurrect an old interaction.

The trusted application can explicitly abandon an outstanding interaction with
`gateway.cancel_interaction(interaction_id)`. The call returns `True` for a new or
previous cancellation, `False` if a receipt already committed, and denies unknown
or foreign-audience IDs. A durable cancellation record is written under the same
SQLite write lock as commit; a cancellation that wins the race prevents any
receipt even when it occurs during appraisal. If commit wins, cancellation
cannot undo the receipt. Cancellation preserves the grant and does not consume
the challenges or change the policy. A fresh interaction may use a still-current
grant for the same exact profile, but must obtain both fresh proofs. To withdraw
permission itself, the owner must separately revoke the grant. Only trusted
application code may call cancellation; it is not exposed to untrusted agents.
Cancellation does not detect a context change automatically.

For a change known by the trusted application to affect exactly one modality,
`gateway.refresh_challenge(action, interaction_id, modality, expected_nonce=old_nonce)`
retires that challenge and returns the current complete set with a replacement
nonce. The other challenge, action, profile, interaction identifier and original
deadline are unchanged. A stale expected nonce is denied. The operation requires
both challenges to remain current, the interaction to be active and the profile
to match current policy. It atomically retires the old challenge, inserts the
replacement and updates the stored set under the same write lock as commit.
Any commit appraising the earlier set loses if refresh wins; rollback preserves
the previous set. A replacement does not extend the evidence lifetime or
authorize execution. Both proofs and the original independent grant are fully
verified again at commit, including current revocation and expiry.

For a context change affecting multiple slots within the same exact profile,
`gateway.refresh_challenges(action, interaction_id, expected_nonces={...})`
accepts a nonempty map of affected modalities to their current nonces. It
compares every selected nonce before changing any state, retires all selected
challenges and inserts their replacements in one transaction. A stale slot or
failure during any insert rolls back the entire batch. The single-leg method
uses this same path. No intermediate state with only one affected leg retired
is visible to a concurrent commit. The original deadline, profile and grant
are unchanged; all proofs are still checked at commit.

This is explicit selective reacquisition, not automatic dependency inference.
Only a trusted application that knows the other observation remains relevant
may refresh one leg. If the action, policy or interaction identity must change, cancel the whole
interaction. Refresh all affected slots together only when the trusted
application knows that the same exact interaction/profile remains applicable;
otherwise cancel rather than guess.
In a same-profile two-leg case this can reduce reacquisition from two new proofs
to one; this is a structural count, not a measured physical-channel performance
gain. Arbitrary modality predicates remain unsupported. Voice can use
a separately trusted `voice-handoff` assertion in the v2 domain, but is outside
this predicate and supplies no downstream permission.

See [conformance](../conformance/README.md) for the executable matrix and
[the RFC](../docs/rfc-context-bound-handoff.md) for the original proposal.

The advisory [trusted context revision planner](../docs/dependency-planner.md)
can select slots to invalidate from explicit application-supplied dependencies.
It does not alter the verifier or grant semantics.

The opt-in logical whole-context and selective slot revision fences are
specified in [context fencing](../docs/context-fence.md). They are verifier
state, not signed claims or new permission. A stale slot must be refreshed
before either proof can authorize the conjunction, and a whole-context advance
requires a new interaction.
