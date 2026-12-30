"""Compare full and selective reacquisition using the real local verifier.

Generated QR rasters and force traces, a logical clock, and ephemeral keys.
This is a finite acquisition-count experiment, not a physical latency study.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from modality_trust import Action, Denied, Signer, digest
from modality_trust.composition import CompositionGateway, grant

SLOTS = ("sight", "tactile")
SCENARIOS = ((), ("sight",), ("tactile",), SLOTS)


def run_trace(checkpoints: tuple[tuple[tuple[str, ...], ...], ...], strategy: str) -> dict:
    """Report changes immediately, but acquire only at explicit checkpoints.

    Each checkpoint contains zero or more ordered slot-change notifications.
    Both strategies use the same acquisition schedule and original deadline.
    """
    from openast.handoff import respond as sight_response
    from openast.visual import decode, encode
    from openatt.handoff import respond as tactile_response
    from openatt.trace import simulate

    if (
        strategy not in ("full", "selective")
        or sum(map(len, checkpoints)) > 29
        or any(event not in SCENARIOS[1:] for batch in checkpoints for event in batch)
    ):
        raise ValueError("unsupported experiment trace")
    affected = tuple(slot for slot in SLOTS if any(slot in event for batch in checkpoints for event in batch))
    display, controller, owner = (Signer.generate(name) for name in ("display", "controller", "owner"))
    statement = {"ready": True}
    action = Action("agent", "record", "order/42", "pickup", {"statement_digest": digest(statement)})
    counts = dict.fromkeys(SLOTS, 0)
    now = 1000

    def acquire(slot, challenge):
        if slot == "sight":
            proof = decode(encode(sight_response(display, challenge, action, statement, now=now)))
        else:
            proof = tactile_response(controller, challenge, action, simulate(challenge), now=now)
        counts[slot] += 1
        return proof

    def require_denial(gateway, proofs, permission, interaction, reason):
        try:
            gateway.commit_composition(proofs, permission, action, interaction)
        except Denied as error:
            if str(error) != reason:
                raise AssertionError(f"expected {reason}, got {error}") from error
        else:
            raise AssertionError("unexpected receipt")

    with TemporaryDirectory(prefix="modality-reacquisition-") as directory:
        config = dict(
            audience="local-experiment",
            attesters={
                "sight": {display.issuer: display.public_key},
                "tactile": {controller.issuer: controller.public_key},
            },
            delegators={owner.issuer: owner.public_key},
            clock=lambda: now,
        )
        database = str(Path(directory) / "state.sqlite3")
        gateway = CompositionGateway(database, **config)
        initial = gateway.challenge_set(action)
        interaction = initial["interaction_id"]
        permission = grant(owner, gateway.profile(action), now=now)
        gateway.register_grant(permission)
        proofs = {slot: acquire(slot, initial["challenges"][slot]) for slot in SLOTS}
        original = dict(proofs)
        deadline = initial["challenges"]["sight"]["expires_at"]
        revisions = dict.fromkeys(SLOTS, 0)
        stale_probes = 0
        checkpoint_counts = []
        for batch in checkpoints:
            before = dict(counts)
            previous = dict(proofs)
            for event in batch:
                now += 1
                revisions = gateway.advance_slot_context(
                    expected_context_revision=0,
                    expected_revisions={slot: revisions[slot] for slot in event},
                )
                # Every notification is persisted even if acquisition is deferred.
                gateway = CompositionGateway(database, **config)
                require_denial(gateway, proofs, permission, interaction, "interaction-slot-context-stale")
                stale_probes += 1
                if gateway.effects():
                    raise AssertionError("stale evidence produced a receipt")
            if batch:
                if strategy == "full":
                    gateway.cancel_interaction(interaction)
                    fresh = gateway.challenge_set(action, ttl=deadline - now)
                    interaction = fresh["interaction_id"]
                    proofs = {slot: acquire(slot, fresh["challenges"][slot]) for slot in SLOTS}
                else:
                    plan = gateway.reacquisition_plan(action, interaction)
                    if plan["expires_at"] != deadline:
                        raise AssertionError("deadline changed")
                    refresh = plan["refresh"]
                    fresh = gateway.refresh_challenges(
                        action,
                        interaction,
                        expected_nonces={slot: inputs["expected_nonce"] for slot, inputs in refresh.items()},
                        expected_slot_revisions={
                            slot: inputs["expected_slot_revision"] for slot, inputs in refresh.items()
                        },
                    )
                    for slot in refresh:
                        proofs[slot] = acquire(slot, fresh["challenges"][slot])
                if any(challenge["expires_at"] != deadline for challenge in fresh["challenges"].values()):
                    raise AssertionError("deadline changed")
                if gateway.reacquisition_plan(action, interaction)["refresh"]:
                    raise AssertionError("unresolved logical fences")
                require_denial(gateway, previous, permission, interaction, "challenge-set-mismatch")
                stale_probes += 1
            checkpoint_counts.append({slot: counts[slot] - before[slot] for slot in SLOTS})
        receipt = gateway.commit_composition(proofs, permission, action, interaction)
        require_denial(gateway, proofs, permission, interaction, "unknown-or-consumed-interaction")
        if gateway.effects() != [receipt]:
            raise AssertionError("expected exactly one local receipt")
        return {
            "affected": list(affected),
            "strategy": strategy,
            "acquisitions": counts,
            "reacquisitions": {slot: counts[slot] - 1 for slot in SLOTS},
            "retained": [slot for slot in SLOTS if proofs[slot] == original[slot]],
            "stale_pair_denied": bool(affected),
            "stale_probes": stale_probes,
            "checkpoint_reacquisitions": checkpoint_counts,
            "deadline": deadline,
            "replay_denied": True,
            "receipts": len(gateway.effects()),
        }


def run_case(affected: tuple[str, ...], strategy: str) -> dict:
    """Run the original single-checkpoint comparison."""
    if affected not in SCENARIOS:
        raise ValueError("unsupported experiment case")
    return run_trace(((affected,) if affected else (),), strategy)


TRACES = {
    "repeated-sight": ((("sight",), ("sight",), ("sight",)), (("tactile",),)),
    "alternating": ((("sight",),), (("tactile",),), (("sight",),)),
    "shared-before-checkpoint": ((("sight",), SLOTS), (), (("tactile",),)),
}


def main():
    rows = [run_case(affected, strategy) for affected in SCENARIOS for strategy in ("full", "selective")]
    traces = [
        {"trace": name, **run_trace(checkpoints, strategy)}
        for name, checkpoints in TRACES.items()
        for strategy in ("full", "selective")
    ]
    print(
        json.dumps(
            {
                "scope": "generated local channels; logical clock; counts only",
                "cases": rows,
                "traces": traces,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
