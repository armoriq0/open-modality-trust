# Threat model and assumptions

An adversary may supply neighboring speech or text, replay recordings, relocate
markers, relay live responses, splice modalities and induce handoffs. Individually
valid signatures may accompany an invalid inference about location or authority.

The intended research model trusts a configured verifier, trust roots and
participating enforcement backends. It does not assume an arbitrary camera view,
voice or contact event is authenticated. Compromise of a signer or sensor changes
what can be claimed and must be represented in the assumptions.

OpenAVT authenticates cryptographic endpoints and protected structured messages;
ordinary speech is outside its inner secure channel. Visual challenge-response
alone does not prove proximity. A signed tactile report authenticates a reporting
controller, not necessarily the toucher or their intent. Robot collision safety
and general sensor truth are outside the project's claims.

Strict revocation requires a cooperating effect boundary. A pre-handler check is
not automatically atomic with a later remote or physical effect. Unsupported
commit semantics must be reported explicitly, not hidden behind a successful
transport handshake.

The opt-in [v2 conjunction](../spec/composition-profile.md) trusts disjoint display,
controller and owner keys and a verifier-selected durable policy. It compares the
full stored challenge set, rather than trusting shared interaction labels. Both
evidence legs and the separate grant are consumed with one local receipt. The
guarantees remain modality-indexed: conjunction establishes no proximity, scene
truth, toucher identity, human consent or fresh physical capture. Trusted policy
migration invalidates outstanding profiles and forbids reuse of earlier versions.
It does not retract committed history or make an external effect atomic.

A trusted application may explicitly cancel an abandoned v2 interaction before
commit. Cancellation and receipt insertion are serialized by the same database
write lock. A cancellation tombstone survives restart and rejects both old
evidence legs even while their signatures and grant remain current. It does not
revoke owner permission, invalidate other interactions, detect physical context
changes, or reverse an already committed receipt.

The advisory dependency planner trusts a complete fixed dependency declaration and
monotonic context revisions from the application. Missing or inconsistent revision
snapshots require cancellation. The planner cannot detect omitted dependencies or
unreported changes and does not make context updates atomic with receipt commit.
