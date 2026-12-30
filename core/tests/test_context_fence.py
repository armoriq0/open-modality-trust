"""Durable whole-context fences for the existing v2 composition SDK."""

import concurrent.futures
import sqlite3
import threading

import pytest
from openast.handoff import respond as sight_response
from openatt import simulate
from openatt.handoff import respond as tactile_response

from modality_trust import Action, Denied, Signer, digest
from modality_trust.composition import CompositionGateway, grant, verify


@pytest.fixture
def setup(tmp_path):
    display, controller, owner = (Signer.generate(name) for name in ("display", "controller", "owner"))
    action = Action("agent", "record", "order/42", "pickup", {"statement_digest": digest({"ready": True})})
    config = dict(
        audience="backend",
        attesters={
            "sight": {display.issuer: display.public_key},
            "tactile": {controller.issuer: controller.public_key},
        },
        delegators={owner.issuer: owner.public_key},
        clock=lambda: 1000,
    )
    gateway = CompositionGateway(str(tmp_path / "state.sqlite3"), **config)
    token = grant(owner, gateway.profile(action), now=1000)
    gateway.register_grant(token)

    def acquire(challenges):
        sight, tactile = (challenges["challenges"][m] for m in ("sight", "tactile"))
        return {
            "sight": sight_response(display, sight, action, {"ready": True}, now=1000),
            "tactile": tactile_response(controller, tactile, action, simulate(tactile), now=1000),
        }

    return gateway, action, token, acquire, config


def test_fence_invalidates_old_proofs_and_preserves_grant(setup):
    gateway, action, token, acquire, config = setup
    old = gateway.challenge_set(action, expected_context_revision=0)
    evidence = acquire(old)
    assert gateway.advance_context(expected_revision=0) == 1
    restarted = CompositionGateway(gateway.database, **config)
    assert restarted.context_revision() == 1
    with pytest.raises(Denied, match="interaction-context-stale"):
        restarted.commit_composition(evidence, token, action, old["interaction_id"])
    with pytest.raises(Denied, match="interaction-context-stale"):
        restarted.refresh_challenge(
            action, old["interaction_id"], "sight", expected_nonce=old["challenges"]["sight"]["nonce"]
        )
    assert not restarted.effects()
    new = restarted.challenge_set(action, expected_context_revision=1)
    with pytest.raises(Denied, match="challenge-set-mismatch"):
        restarted.commit_composition(evidence, token, action, new["interaction_id"])
    receipt = restarted.commit_composition(acquire(new), token, action, new["interaction_id"])
    assert receipt["authorization"] == "delegated-permission"
    assert len(restarted.effects()) == 1


def test_fence_during_appraisal_is_rechecked_at_commit(setup, monkeypatch):
    import openast.protocol

    gateway, action, token, acquire, _ = setup
    challenges = gateway.challenge_set(action)
    evidence = acquire(challenges)
    original = openast.protocol.appraise

    def appraise(*args):
        result = original(*args)
        gateway.advance_context(expected_revision=0)
        return result

    monkeypatch.setattr(openast.protocol, "appraise", appraise)
    with pytest.raises(Denied, match="interaction-context-stale"):
        gateway.commit_composition(evidence, token, action, challenges["interaction_id"])
    assert not gateway.effects()
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT consumed FROM grants").fetchall() == [(0,)]
        assert connection.execute("SELECT consumed FROM challenges").fetchall() == [(0,), (0,)]


def test_stale_issuance_and_advance_do_not_change_state(setup):
    gateway, action, _, _, _ = setup
    gateway.advance_context(expected_revision=0)
    with pytest.raises(Denied, match="context-revision-mismatch"):
        gateway.challenge_set(action, expected_context_revision=0)
    with pytest.raises(Denied, match="context-revision-mismatch"):
        gateway.advance_context(expected_revision=0)
    assert gateway.context_revision() == 1
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT count(*) FROM interactions").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM challenges").fetchone() == (0,)


@pytest.mark.parametrize("revision", [True, -1, 1.0, "0", 2**53])
def test_invalid_revisions_rejected(setup, revision):
    gateway, action, _, _, _ = setup
    with pytest.raises(ValueError):
        gateway.advance_context(expected_revision=revision)
    with pytest.raises(ValueError):
        gateway.challenge_set(action, expected_context_revision=revision)
    assert gateway.context_revision() == 0


def test_concurrent_advances_use_compare_and_swap(setup):
    gateway, _, _, _, _ = setup
    barrier = threading.Barrier(2)

    def advance(_):
        barrier.wait(timeout=10)
        try:
            return gateway.advance_context(expected_revision=0)
        except Denied:
            return 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(advance, range(2))) == [0, 1]
    assert gateway.context_revision() == 1


def test_commit_winner_is_not_reversed_by_fence(setup):
    gateway, action, token, acquire, _ = setup
    challenges = gateway.challenge_set(action)
    receipt = gateway.commit_composition(acquire(challenges), token, action, challenges["interaction_id"])
    gateway.advance_context(expected_revision=0)
    assert gateway.effects() == [receipt]


def test_audience_isolation(setup):
    gateway, action, token, acquire, config = setup
    challenges = gateway.challenge_set(action)
    other = CompositionGateway(gateway.database, **dict(config, audience="other"))
    other.advance_context(expected_revision=0)
    assert gateway.context_revision() == 0
    gateway.commit_composition(acquire(challenges), token, action, challenges["interaction_id"])


def test_preupgrade_interaction_without_binding_fails_closed(setup):
    gateway, action, token, acquire, config = setup
    challenges = gateway.challenge_set(action)
    evidence = acquire(challenges)
    # Simulate a persisted interaction issued by the pre-fence implementation.
    with sqlite3.connect(gateway.database) as connection:
        connection.execute("DELETE FROM composition_context_bindings")
    restarted = CompositionGateway(gateway.database, **config)
    with pytest.raises(Denied, match="interaction-context-stale"):
        restarted.commit_composition(evidence, token, action, challenges["interaction_id"])
    assert not restarted.effects()


def test_issue_binding_failure_rolls_back_whole_set(setup):
    gateway, action, _, _, _ = setup
    with sqlite3.connect(gateway.database) as connection:
        connection.execute(
            "CREATE TRIGGER fail_binding BEFORE INSERT ON composition_context_bindings "
            "BEGIN SELECT RAISE(ABORT, 'fail'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError):
        gateway.challenge_set(action)
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT count(*) FROM interactions").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM challenges").fetchone() == (0,)


@pytest.mark.parametrize("slot,retained", [("sight", "tactile"), ("tactile", "sight")])
def test_slot_fence_requires_only_affected_proof(setup, slot, retained):
    gateway, action, token, acquire, config = setup
    snapshot = gateway.context_snapshot()
    old = gateway.challenge_set(
        action, expected_context_revision=snapshot["revision"], expected_slot_revisions=snapshot["slots"]
    )
    evidence = acquire(old)
    assert gateway.advance_slot_context(expected_context_revision=0, expected_revisions={slot: 0}) == {
        slot: 1,
        retained: 0,
    }
    restarted = CompositionGateway(gateway.database, **config)
    assert restarted.context_snapshot() == {"revision": 0, "slots": {slot: 1, retained: 0}}
    with pytest.raises(Denied, match="interaction-slot-context-stale"):
        restarted.commit_composition(evidence, token, action, old["interaction_id"])
    updated = restarted.refresh_challenge(
        action,
        old["interaction_id"],
        slot,
        expected_nonce=old["challenges"][slot]["nonce"],
        expected_slot_revision=1,
    )
    assert updated["challenges"][retained] == old["challenges"][retained]
    assert updated["challenges"][slot]["expires_at"] == old["challenges"][slot]["expires_at"]
    with pytest.raises(Denied, match="challenge-set-mismatch"):
        restarted.commit_composition(evidence, token, action, old["interaction_id"])
    evidence[slot] = acquire(updated)[slot]
    receipt = restarted.commit_composition(evidence, token, action, old["interaction_id"])
    assert receipt["authorization"] == "delegated-permission"
    assert len(restarted.effects()) == 1


def test_shared_change_blocks_commit_between_slot_refreshes(setup):
    gateway, action, token, acquire, _ = setup
    old = gateway.challenge_set(action)
    evidence = acquire(old)
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0, "tactile": 0})
    current = old
    for slot in ("sight", "tactile"):
        current = gateway.refresh_challenge(
            action, old["interaction_id"], slot, expected_nonce=current["challenges"][slot]["nonce"]
        )
        evidence[slot] = acquire(current)[slot]
        if slot == "sight":
            with pytest.raises(Denied, match="interaction-slot-context-stale"):
                gateway.commit_composition(evidence, token, action, old["interaction_id"])
            assert not gateway.effects()
    gateway.commit_composition(evidence, token, action, old["interaction_id"])
    assert len(gateway.effects()) == 1


def test_slot_change_during_appraisal_is_rechecked_at_commit(setup, monkeypatch):
    import openast.protocol

    gateway, action, token, acquire, _ = setup
    challenges = gateway.challenge_set(action)
    evidence = acquire(challenges)
    original = openast.protocol.appraise

    def appraise(*args):
        result = original(*args)
        gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0})
        return result

    monkeypatch.setattr(openast.protocol, "appraise", appraise)
    with pytest.raises(Denied, match="interaction-slot-context-stale"):
        gateway.commit_composition(evidence, token, action, challenges["interaction_id"])
    assert not gateway.effects()
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT consumed FROM grants").fetchall() == [(0,)]
        assert connection.execute("SELECT consumed FROM challenges").fetchall() == [(0,), (0,)]


def test_slot_cas_is_atomic_and_stale_issuance_and_refresh_are_denied(setup):
    gateway, action, _, _, _ = setup
    old = gateway.challenge_set(action)
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0})
    with pytest.raises(Denied, match="slot-context-revision-mismatch"):
        gateway.advance_slot_context(
            expected_context_revision=0, expected_revisions={"sight": 0, "tactile": 0}
        )
    assert gateway.context_snapshot()["slots"] == {"sight": 1, "tactile": 0}
    with pytest.raises(Denied, match="slot-context-revision-mismatch"):
        gateway.challenge_set(action, expected_slot_revisions={"sight": 0, "tactile": 0})
    with pytest.raises(Denied, match="slot-context-revision-mismatch"):
        gateway.refresh_challenge(
            action,
            old["interaction_id"],
            "sight",
            expected_nonce=old["challenges"]["sight"]["nonce"],
            expected_slot_revision=0,
        )
    gateway.advance_context(expected_revision=0)
    with pytest.raises(Denied, match="context-revision-mismatch"):
        gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"tactile": 0})
    with pytest.raises(Denied, match="interaction-context-stale"):
        gateway.refresh_challenge(
            action, old["interaction_id"], "sight", expected_nonce=old["challenges"]["sight"]["nonce"]
        )


@pytest.mark.parametrize("expected", [{}, {"voice": 0}, {"sight": True}, {"sight": -1}, {"sight": 2**53}])
def test_invalid_slot_updates_do_not_change_revisions(setup, expected):
    gateway, _, _, _, _ = setup
    with pytest.raises(ValueError):
        gateway.advance_slot_context(expected_context_revision=0, expected_revisions=expected)
    assert gateway.context_snapshot() == {"revision": 0, "slots": {"sight": 0, "tactile": 0}}


def test_preupgrade_slot_binding_cannot_be_recreated_by_refresh(setup):
    gateway, action, token, acquire, config = setup
    challenges = gateway.challenge_set(action)
    with sqlite3.connect(gateway.database) as connection:
        connection.execute("DELETE FROM composition_slot_bindings")
    restarted = CompositionGateway(gateway.database, **config)
    with pytest.raises(Denied, match="interaction-slot-context-stale"):
        restarted.commit_composition(acquire(challenges), token, action, challenges["interaction_id"])
    with pytest.raises(Denied, match="interaction-slot-context-stale"):
        restarted.refresh_challenge(
            action,
            challenges["interaction_id"],
            "sight",
            expected_nonce=challenges["challenges"]["sight"]["nonce"],
        )
    assert not restarted.effects()


def test_slot_refresh_binding_failure_rolls_back_challenge_replacement(setup):
    gateway, action, token, acquire, _ = setup
    old = gateway.challenge_set(action)
    evidence = acquire(old)
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0})
    with sqlite3.connect(gateway.database) as connection:
        connection.execute(
            "CREATE TRIGGER fail_slot_binding BEFORE UPDATE ON composition_slot_bindings "
            "BEGIN SELECT RAISE(ABORT, 'fail'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError):
        gateway.refresh_challenge(
            action, old["interaction_id"], "sight", expected_nonce=old["challenges"]["sight"]["nonce"]
        )
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT consumed FROM challenges").fetchall() == [(0,), (0,)]
        connection.execute("DROP TRIGGER fail_slot_binding")
    with pytest.raises(Denied, match="interaction-slot-context-stale"):
        gateway.commit_composition(evidence, token, action, old["interaction_id"])
    updated = gateway.refresh_challenge(
        action, old["interaction_id"], "sight", expected_nonce=old["challenges"]["sight"]["nonce"]
    )
    evidence["sight"] = acquire(updated)["sight"]
    gateway.commit_composition(evidence, token, action, old["interaction_id"])


def test_slot_changes_are_audience_local_and_do_not_reverse_receipts(setup):
    gateway, action, token, acquire, config = setup
    old = gateway.challenge_set(action)
    other = CompositionGateway(gateway.database, **dict(config, audience="other"))
    other.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0})
    assert gateway.context_snapshot()["slots"] == {"sight": 0, "tactile": 0}
    receipt = gateway.commit_composition(acquire(old), token, action, old["interaction_id"])
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0})
    assert gateway.effects() == [receipt]


@pytest.mark.parametrize("affected", [(), ("sight",), ("tactile",), ("sight", "tactile")])
def test_reacquisition_plan_matches_persisted_fences(setup, affected):
    gateway, action, token, acquire, config = setup
    old = gateway.challenge_set(action)
    evidence = acquire(old)
    if affected:
        gateway.advance_slot_context(
            expected_context_revision=0, expected_revisions=dict.fromkeys(affected, 0)
        )
    restarted = CompositionGateway(gateway.database, **config)
    plan = restarted.reacquisition_plan(action, old["interaction_id"])
    assert plan == {
        "interaction_id": old["interaction_id"],
        "context_revision": 0,
        "expires_at": 1030,
        "refresh": {
            slot: {"expected_nonce": old["challenges"][slot]["nonce"], "expected_slot_revision": 1}
            for slot in affected
        },
    }
    assert restarted.reacquisition_plan(action, old["interaction_id"]) == plan
    assert not restarted.effects()
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT consumed FROM grants").fetchall() == [(0,)]
        assert connection.execute("SELECT consumed FROM challenges").fetchall() == [(0,), (0,)]
    for slot, inputs in plan["refresh"].items():
        current = restarted.refresh_challenge(action, old["interaction_id"], slot, **inputs)
        evidence[slot] = acquire(current)[slot]
    assert restarted.reacquisition_plan(action, old["interaction_id"])["refresh"] == {}
    restarted.commit_composition(evidence, token, action, old["interaction_id"])
    assert len(restarted.effects()) == 1
    with pytest.raises(Denied, match="unknown-or-consumed-interaction"):
        restarted.reacquisition_plan(action, old["interaction_id"])


def test_reacquisition_plan_is_not_a_lease(setup):
    gateway, action, _, _, _ = setup
    old = gateway.challenge_set(action)
    interaction = old["interaction_id"]
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0})
    plan = gateway.reacquisition_plan(action, interaction)["refresh"]["sight"]
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 1})
    with pytest.raises(Denied, match="slot-context-revision-mismatch"):
        gateway.refresh_challenge(action, interaction, "sight", **plan)
    fresh_plan = gateway.reacquisition_plan(action, interaction)["refresh"]["sight"]
    gateway.refresh_challenge(action, interaction, "sight", **fresh_plan)
    with pytest.raises(Denied, match="challenge-replaced"):
        gateway.refresh_challenge(action, interaction, "sight", **fresh_plan)


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("cancelled", "interaction-cancelled"),
        ("whole-context", "interaction-context-stale"),
        ("expired", "expired-at-refresh"),
        ("policy", "profile-or-action-mismatch"),
        ("missing-binding", "interaction-slot-context-stale"),
        ("foreign-audience", "unknown-interaction"),
        ("consumed-challenge", "unknown-or-consumed-challenge"),
    ],
)
def test_reacquisition_plan_denies_inactive_or_invalid_set(setup, condition, reason):
    gateway, action, _, _, config = setup
    old = gateway.challenge_set(action)
    interaction = old["interaction_id"]
    if condition == "cancelled":
        gateway.cancel_interaction(interaction)
    elif condition == "whole-context":
        gateway.advance_context(expected_revision=0)
    elif condition == "expired":
        gateway.clock = lambda: 1030
    elif condition == "policy":
        gateway.configure_policy(policy_version="next")
    elif condition == "missing-binding":
        with sqlite3.connect(gateway.database) as connection:
            connection.execute("DELETE FROM composition_slot_bindings")
    elif condition == "foreign-audience":
        gateway = CompositionGateway(gateway.database, **dict(config, audience="other"))
    elif condition == "consumed-challenge":
        with sqlite3.connect(gateway.database) as connection:
            connection.execute("UPDATE challenges SET consumed=1")
    with pytest.raises(Denied, match=reason):
        gateway.reacquisition_plan(action, interaction)
    assert not gateway.effects()


def test_empty_plan_does_not_authorize_revoked_grant(setup):
    gateway, action, token, acquire, _ = setup
    old = gateway.challenge_set(action)
    evidence = acquire(old)
    grant_body = verify(token, gateway.delegators, "composition-grant")["body"]
    gateway.revoke_grant(grant_body["id"])
    assert gateway.reacquisition_plan(action, old["interaction_id"])["refresh"] == {}
    with pytest.raises(Denied):
        gateway.commit_composition(evidence, token, action, old["interaction_id"])
    assert not gateway.effects()


def batch_inputs(plan):
    return {
        "expected_nonces": {slot: inputs["expected_nonce"] for slot, inputs in plan["refresh"].items()},
        "expected_slot_revisions": {
            slot: inputs["expected_slot_revision"] for slot, inputs in plan["refresh"].items()
        },
    }


@pytest.mark.parametrize("failure", ["nonce", "revision", "second-insert", "binding"])
def test_batch_refresh_failure_is_atomic(setup, failure):
    gateway, action, token, acquire, config = setup
    old = gateway.challenge_set(action)
    interaction = old["interaction_id"]
    evidence = acquire(old)
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0, "tactile": 0})
    plan = gateway.reacquisition_plan(action, interaction)
    inputs = batch_inputs(plan)
    error, reason = Denied, ""
    if failure == "nonce":
        inputs["expected_nonces"]["tactile"] = inputs["expected_nonces"]["sight"]
        reason = "challenge-replaced"
    elif failure == "revision":
        inputs["expected_slot_revisions"]["tactile"] = 0
        reason = "slot-context-revision-mismatch"
    else:
        error, reason = sqlite3.IntegrityError, "fail"
        with sqlite3.connect(gateway.database) as connection:
            if failure == "second-insert":
                connection.execute(
                    "CREATE TRIGGER fail_batch BEFORE INSERT ON challenges "
                    "WHEN (SELECT count(*) FROM challenges)=3 "
                    "BEGIN SELECT RAISE(ABORT, 'fail'); END;"
                )
            else:
                connection.execute(
                    "CREATE TRIGGER fail_batch BEFORE UPDATE ON composition_slot_bindings "
                    "BEGIN SELECT RAISE(ABORT, 'fail'); END;"
                )
    with pytest.raises(error, match=reason):
        gateway.refresh_challenges(action, interaction, **inputs)
    restarted = CompositionGateway(gateway.database, **config)
    assert restarted.reacquisition_plan(action, interaction) == plan
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT consumed FROM challenges").fetchall() == [(0,), (0,)]
        assert connection.execute("SELECT consumed FROM grants").fetchall() == [(0,)]
        connection.execute("DROP TRIGGER IF EXISTS fail_batch")
    with pytest.raises(Denied, match="interaction-slot-context-stale"):
        restarted.commit_composition(evidence, token, action, interaction)
    fresh = restarted.refresh_challenges(action, interaction, **batch_inputs(plan))
    assert fresh["interaction_id"] == interaction
    assert all(
        fresh["challenges"][slot]["expires_at"] == old["challenges"][slot]["expires_at"]
        and fresh["challenges"][slot]["nonce"] != old["challenges"][slot]["nonce"]
        for slot in ("sight", "tactile")
    )
    restarted = CompositionGateway(gateway.database, **config)
    assert restarted.reacquisition_plan(action, interaction)["refresh"] == {}
    with pytest.raises(Denied, match="challenge-set-mismatch"):
        restarted.commit_composition(evidence, token, action, interaction)
    receipt = restarted.commit_composition(acquire(fresh), token, action, interaction)
    assert restarted.effects() == [receipt]
    with pytest.raises(Denied):
        restarted.commit_composition(acquire(fresh), token, action, interaction)


@pytest.mark.parametrize("revisions", [{}, {"sight": 1}, {"sight": 1, "tactile": True}])
def test_batch_refresh_requires_matching_revision_map(setup, revisions):
    gateway, action, _, _, _ = setup
    old = gateway.challenge_set(action)
    interaction = old["interaction_id"]
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0, "tactile": 0})
    plan = gateway.reacquisition_plan(action, interaction)
    with pytest.raises(ValueError):
        gateway.refresh_challenges(
            action,
            interaction,
            expected_nonces=batch_inputs(plan)["expected_nonces"],
            expected_slot_revisions=revisions,
        )
    assert gateway.reacquisition_plan(action, interaction) == plan


def test_concurrent_batch_refresh_has_one_winner(setup):
    gateway, action, token, acquire, _ = setup
    old = gateway.challenge_set(action)
    interaction = old["interaction_id"]
    gateway.advance_slot_context(expected_context_revision=0, expected_revisions={"sight": 0, "tactile": 0})
    inputs = batch_inputs(gateway.reacquisition_plan(action, interaction))
    barrier = threading.Barrier(2)

    def refresh(_):
        barrier.wait(timeout=10)
        try:
            return gateway.refresh_challenges(action, interaction, **inputs)
        except Denied as error:
            assert str(error) == "challenge-replaced"
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        winners = [result for result in pool.map(refresh, range(2)) if result is not None]
    assert len(winners) == 1
    with sqlite3.connect(gateway.database) as connection:
        assert connection.execute("SELECT count(*) FROM challenges").fetchone() == (4,)
    assert gateway.reacquisition_plan(action, interaction)["refresh"] == {}
    receipt = gateway.commit_composition(acquire(winners[0]), token, action, interaction)
    assert gateway.effects() == [receipt]
