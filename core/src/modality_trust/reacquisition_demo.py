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


def run_case(affected: tuple[str, ...], strategy: str) -> dict:
    """Run one isolated, same-action composition through a local receipt."""
    from openast.handoff import respond as sight_response
    from openast.visual import decode, encode
    from openatt.handoff import respond as tactile_response
    from openatt.trace import simulate

    if affected not in SCENARIOS or strategy not in ("full", "selective"):
        raise ValueError("unsupported experiment case")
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
        if affected:
            now += 1
            gateway.advance_slot_context(
                expected_context_revision=0, expected_revisions=dict.fromkeys(affected, 0)
            )
            # Restart to exercise the durable state, rather than a caller-side cache.
            gateway = CompositionGateway(database, **config)
            require_denial(gateway, proofs, permission, interaction, "interaction-slot-context-stale")
            if gateway.effects():
                raise AssertionError("stale evidence produced a receipt")
            if strategy == "full":
                gateway.cancel_interaction(interaction)
                fresh = gateway.challenge_set(
                    action, ttl=initial["challenges"]["sight"]["expires_at"] - now
                )
                interaction = fresh["interaction_id"]
                proofs = {slot: acquire(slot, fresh["challenges"][slot]) for slot in SLOTS}
            else:
                plan = gateway.reacquisition_plan(action, interaction)
                for slot, inputs in plan["refresh"].items():
                    fresh = gateway.refresh_challenge(action, interaction, slot, **inputs)
                    proofs[slot] = acquire(slot, fresh["challenges"][slot])
                if gateway.reacquisition_plan(action, interaction)["refresh"]:
                    raise AssertionError("unresolved logical fences")
            # Even after successful refresh the old complete proof pair cannot commit.
            require_denial(gateway, original, permission, interaction, "challenge-set-mismatch")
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
            "replay_denied": True,
            "receipts": len(gateway.effects()),
        }


def main():
    rows = [run_case(affected, strategy) for affected in SCENARIOS for strategy in ("full", "selective")]
    print(json.dumps({"scope": "generated local channels; logical clock; counts only", "cases": rows}, indent=2))


if __name__ == "__main__":
    main()
