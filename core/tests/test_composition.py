"""The preregistered conjunction failures and its local transaction boundary."""

import concurrent.futures
import sqlite3
import threading

import pytest
from openast.protocol import respond as sight_v1
from openatt import simulate

from modality_trust import Action, Contract, Denied, Signer, canonical, digest, unpack
from modality_trust import grant as grant_v1
from modality_trust.composition import (
    CompositionGateway,
    CompositionProfile,
    grant,
    sign,
    validate_challenge,
    verify,
)


def responses(display, controller, action, challenges):
    return {
        "sight": sign(
            display,
            "sight-evidence",
            {
                "challenge": challenges["sight"],
                "observation": {
                    "profile": "signed-qr-v1",
                    "resource": action.document["resource"],
                    "statement_digest": action.document["arguments"]["statement_digest"],
                },
            },
        ),
        "tactile": sign(
            controller,
            "tactile-evidence",
            {
                "challenge": challenges["tactile"],
                "observation": {
                    "profile": "contact-pattern-v1",
                    "resource": action.document["resource"],
                    "samples": simulate(challenges["tactile"]),
                },
            },
        ),
    }


@pytest.fixture
def case(tmp_path):
    display, controller, owner = (Signer.generate(name) for name in ("display", "controller", "owner"))
    now = [1000]
    action = Action("agent", "record", "order/42", "pickup", {"statement_digest": digest({"ready": True})})
    gateway = CompositionGateway(
        str(tmp_path / "state.sqlite3"),
        audience="backend",
        attesters={
            "sight": {display.issuer: display.public_key},
            "tactile": {controller.issuer: controller.public_key},
        },
        delegators={owner.issuer: owner.public_key},
        clock=lambda: now[0],
    )
    challenge_set = gateway.challenge_set(action)
    token = grant(owner, gateway.profile(action), now=now[0])
    gateway.register_grant(token)
    evidence = responses(display, controller, action, challenge_set["challenges"])
    return gateway, action, challenge_set, token, evidence, now, display, controller, owner


def commit(case, **changes):
    gateway, action, challenges, token, evidence, *_ = case
    return gateway.commit_composition(
        changes.get("evidence", evidence),
        changes.get("token", token),
        changes.get("action", action),
        challenges["interaction_id"],
    )


def state(gateway):
    with sqlite3.connect(gateway.database) as connection:
        return {
            table: connection.execute(f"SELECT consumed FROM {table} ORDER BY rowid").fetchall()
            for table in ("interactions", "challenges", "grants")
        }


def test_valid_conjunction_receipt_and_restart(case):
    gateway, action, challenges, token, evidence, *_ = case
    assert len({c["nonce"] for c in challenges["challenges"].values()} | {challenges["interaction_id"]}) == 3
    receipt = commit(case)
    assert receipt["guarantees"]["sight"] == sorted(
        {"issuer-key-control", "message-integrity", "fresh-response", "request-binding", "signed-statement"}
    )
    assert "reported-contact" in receipt["guarantees"]["tactile"]
    assert "reported-contact" not in receipt["guarantees"]["sight"]
    assert receipt["authorization"] == "delegated-permission"
    for values in receipt["guarantees"].values():
        assert not {"physical-proximity", "human-consent", "resource-association"} & set(values)
    assert state(gateway) == {"interactions": [(1,)], "challenges": [(1,), (1,)], "grants": [(1,)]}
    restarted = CompositionGateway(
        gateway.database,
        audience=gateway.audience,
        attesters=gateway.attesters,
        delegators=gateway.delegators,
        clock=gateway.clock,
    )
    with pytest.raises(Denied):
        restarted.commit_composition(evidence, token, action, challenges["interaction_id"])
    assert len(restarted.effects()) == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("principal", "other"),
        ("action", "delete"),
        ("resource", "order/99"),
        ("purpose", "resale"),
        ("arguments", {"statement_digest": "0" * 64}),
    ],
)
def test_every_action_field_is_bound(case, field, value):
    before = state(case[0])
    with pytest.raises(Denied, match="profile-or-action"):
        commit(case, action=Action(**{**case[1].document, field: value}))
    assert state(case[0]) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("interaction_id", "another"),
        ("audience", "elsewhere"),
        ("profile_digest", "0" * 64),
        ("nonce", "new-nonce"),
        ("modality", "tactile"),
        ("v", 1),
    ],
)
def test_full_challenge_binding_even_when_resigned(case, field, value):
    evidence = dict(case[4])
    body = unpack(evidence["sight"])["protected"]["body"]
    body["challenge"][field] = value
    evidence["sight"] = sign(case[6], "sight-evidence", body)
    with pytest.raises(Denied):
        commit(case, evidence=evidence)
    assert not case[0].effects()
    commit(case)


def test_cross_interaction_splice_and_equal_id_strings_fail(case):
    gateway, action, challenges, _, _, _, display, controller, _ = case
    other = gateway.challenge_set(action)
    spliced = dict(case[4])
    spliced["tactile"] = responses(display, controller, action, other["challenges"])["tactile"]
    with pytest.raises(Denied, match="challenge-set"):
        commit(case, evidence=spliced)
    body = unpack(spliced["tactile"])["protected"]["body"]
    body["challenge"]["interaction_id"] = challenges["interaction_id"]
    body["observation"]["samples"] = simulate(body["challenge"])
    spliced["tactile"] = sign(controller, "tactile-evidence", body)
    with pytest.raises(Denied, match="challenge-set"):
        commit(case, evidence=spliced)
    commit(case)


@pytest.mark.parametrize("slots", [(), ("sight",), ("tactile",), ("sight", "tactile", "voice")])
def test_exact_required_evidence_set(case, slots):
    before = state(case[0])
    with pytest.raises(Denied, match="incomplete-evidence-set"):
        commit(case, evidence={m: case[4].get(m, b"{}") for m in slots})
    assert state(case[0]) == before


@pytest.mark.parametrize("modality", ["sight", "tactile"])
def test_wrong_modality_issuer_and_observation(case, modality):
    evidence = dict(case[4])
    body = unpack(evidence[modality])["protected"]["body"]
    evidence[modality] = sign(case[8], modality + "-evidence", body)
    with pytest.raises(Denied):
        commit(case, evidence=evidence)
    body["observation"]["resource"] = "different-resource"
    evidence[modality] = sign(case[6 if modality == "sight" else 7], modality + "-evidence", body)
    with pytest.raises(Denied):
        commit(case, evidence=evidence)
    commit(case)


def test_grants_are_not_interchangeable_with_single_modality(case):
    gateway, action, _, token, _, now, display, _, owner = case
    v1_challenge = gateway.challenge(action, "sight")
    v1_evidence = sight_v1(display, v1_challenge, action, {"ready": True}, now=now[0])
    with pytest.raises(Denied, match="invalid-grant"):
        gateway.commit(v1_evidence, token, action, Contract("sight"))
    ordinary = grant_v1(owner, action, gateway.audience, now=now[0])
    gateway.register_grant(ordinary)
    with pytest.raises(Denied, match="invalid-composition-grant"):
        commit(case, token=ordinary)
    gateway.commit(v1_evidence, ordinary, action, Contract("sight"))
    commit(case)
    assert len(gateway.effects()) == 2


def test_profile_digest_immutable_and_covers_trusted_policy(case):
    gateway, action, *_ = case
    profile = gateway.profile(action)
    document = profile.document
    document["required_modalities"].clear()
    assert profile.document["required_modalities"] == ["sight", "tactile"]
    with pytest.raises(AttributeError):
        profile._encoded = b"{}"
    assert profile.digest != CompositionProfile(action, "other").digest
    assert profile.digest != CompositionProfile(action, "backend", policy_version="new-policy").digest
    gateway.configure_policy(policy_version="new-policy")
    with pytest.raises(Denied, match="profile-or-action"):
        commit(case)
    assert not gateway.effects()


@pytest.mark.parametrize("change", ["clock", "policy", "owner", "display", "controller", "grant"])
def test_changes_after_appraisal_are_checked_under_write_lock(case, monkeypatch, change):
    gateway, _, _, token, _, now, *_ = case
    from openatt import protocol

    original = protocol.appraise

    def after_appraisal(*args):
        result = original(*args)
        if change == "clock":
            now[0] += 31
        elif change == "policy":
            gateway.configure_policy(policy_version="new-policy")
        elif change == "grant":
            gateway.revoke_grant(unpack(token)["protected"]["body"]["id"])
        else:
            gateway.revoke_issuer(change)
        return result

    monkeypatch.setattr(protocol, "appraise", after_appraisal)
    before = state(gateway)
    with pytest.raises(Denied):
        commit(case)
    assert state(gateway) == before
    assert not gateway.effects()


def test_snapshot_caller_evidence_before_appraisal(case, monkeypatch):
    from openatt import protocol

    original = protocol.appraise
    expected = digest({m: digest(unpack(e)) for m, e in case[4].items()})

    def after_appraisal(*args):
        result = original(*args)
        case[4]["sight"] = b"{}"
        return result

    monkeypatch.setattr(protocol, "appraise", after_appraisal)
    assert commit(case)["evidence_digest"] == expected


@pytest.mark.parametrize(
    "table,event",
    [("effects", "INSERT"), ("challenges", "UPDATE"), ("grants", "UPDATE"), ("interactions", "UPDATE")],
)
def test_all_writes_rollback_together(case, table, event):
    gateway = case[0]
    before = state(gateway)
    with sqlite3.connect(gateway.database) as connection:
        connection.executescript(
            f"CREATE TRIGGER fail BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT, 'fail'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError):
        commit(case)
    assert state(gateway) == before
    assert not gateway.effects()
    with sqlite3.connect(gateway.database) as connection:
        connection.execute("DROP TRIGGER fail")
    commit(case)


def test_concurrent_attempts_produce_one_complete_receipt(case):
    barrier = threading.Barrier(8)

    def attempt(_):
        barrier.wait(timeout=10)
        try:
            commit(case)
            return True
        except Denied:
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
    assert len(case[0].effects()) == 1
    assert state(case[0]) == {"interactions": [(1,)], "challenges": [(1,), (1,)], "grants": [(1,)]}


def test_revocation_before_late_registration_survives_restart(case):
    gateway, action, _, _, _, now, *_, owner = case
    token = grant(owner, gateway.profile(action), now=now[0])
    gateway.revoke_grant(unpack(token)["protected"]["body"]["id"])
    restarted = CompositionGateway(
        gateway.database,
        audience=gateway.audience,
        attesters=gateway.attesters,
        delegators=gateway.delegators,
        clock=gateway.clock,
    )
    restarted.register_grant(token)
    with pytest.raises(Denied, match="grant-inactive"):
        restarted.commit_composition(case[4], token, action, case[2]["interaction_id"])
    commit(case)


def test_assumptions_cannot_add_guarantees(case):
    gateway, action, _, _, _, now, display, controller, owner = case
    gateway.configure_policy(policy_version="restricted", permitted_assumptions={"sight": [], "tactile": []})
    challenges = gateway.challenge_set(action)
    token = grant(owner, gateway.profile(action), now=now[0])
    gateway.register_grant(token)
    evidence = responses(display, controller, action, challenges["challenges"])
    with pytest.raises(Denied, match="unaccepted-assumption"):
        gateway.commit_composition(evidence, token, action, challenges["interaction_id"])


@pytest.mark.parametrize("version", [1, 3, True])
def test_unsupported_version_and_signing_domain(case, version):
    envelope = unpack(case[4]["sight"])
    envelope["protected"]["v"] = version
    with pytest.raises(ValueError):
        verify(canonical(envelope), case[0].attesters["sight"], "sight-evidence")
    body = unpack(case[4]["sight"])["protected"]["body"]
    with pytest.raises(ValueError):
        verify(case[6].sign("sight-evidence", body), case[0].attesters["sight"], "sight-evidence")


def test_policy_versions_cannot_resurrect_old_profiles(case):
    gateway = case[0]
    gateway.configure_policy(policy_version="new-policy")
    with pytest.raises(ValueError, match="cannot be reused"):
        gateway.configure_policy(policy_version="conjunction-v1")
    with pytest.raises(ValueError, match="new version"):
        gateway.configure_policy(
            policy_version="new-policy", permitted_assumptions={"sight": [], "tactile": []}
        )
    gateway.configure_policy(policy_version="new-policy")
    with pytest.raises(Denied):
        commit(case)


@pytest.mark.parametrize(
    "field,value",
    [
        ("principal", "other"),
        ("audience", "other"),
        ("request_digest", "0" * 64),
        ("profile_digest", "0" * 64),
        ("required_modalities", ["sight"]),
        ("policy_version", "other"),
        ("expires_at", 1000),
    ],
)
def test_owner_signature_cannot_override_composition_scope(case, field, value):
    body = unpack(case[3])["protected"]["body"]
    body[field] = value
    token = sign(case[8], "composition-grant", body)
    with pytest.raises(Denied):
        commit(case, token=token)
    assert not case[0].effects()
    commit(case)


def test_bounded_challenge_lifetime_and_distinct_roots(case, tmp_path):
    challenge = dict(case[2]["challenges"]["sight"], expires_at=999999)
    with pytest.raises(ValueError):
        validate_challenge(challenge, now=1000, modality="sight")
    with pytest.raises(ValueError, match="separate"):
        CompositionGateway(
            str(tmp_path / "overlap.sqlite3"),
            audience="backend",
            attesters={
                "sight": {"display": case[6].public_key},
                "tactile": {"controller": case[6].public_key},
            },
            delegators={"owner": case[8].public_key},
        )


def test_cancelled_interaction_is_durable_and_does_not_consume_grant(case):
    gateway, action, challenges, token, evidence, _, display, controller, _ = case
    interaction = challenges["interaction_id"]
    before = state(gateway)
    assert gateway.cancel_interaction(interaction) is True
    assert gateway.cancel_interaction(interaction) is True
    assert state(gateway) == before
    restarted = CompositionGateway(
        gateway.database,
        audience=gateway.audience,
        attesters=gateway.attesters,
        delegators=gateway.delegators,
        clock=gateway.clock,
    )
    with pytest.raises(Denied, match="interaction-cancelled"):
        restarted.commit_composition(evidence, token, action, interaction)
    assert not restarted.effects()
    assert state(restarted) == before

    # A new exact-profile interaction still needs fresh evidence on both legs.
    fresh = restarted.challenge_set(action)
    with pytest.raises(Denied, match="challenge-set-mismatch"):
        restarted.commit_composition(evidence, token, action, fresh["interaction_id"])
    new_evidence = responses(display, controller, action, fresh["challenges"])
    restarted.commit_composition(new_evidence, token, action, fresh["interaction_id"])
    assert len(restarted.effects()) == 1
    with pytest.raises(Denied, match="interaction-cancelled"):
        restarted.commit_composition(evidence, token, action, interaction)


def test_cancel_after_commit_does_not_retract_receipt(case):
    gateway, _, challenges, *_ = case
    receipt = commit(case)
    before = state(gateway)
    assert gateway.cancel_interaction(challenges["interaction_id"]) is False
    assert gateway.cancel_interaction(challenges["interaction_id"]) is False
    assert gateway.effects() == [receipt]
    assert state(gateway) == before


def test_cancel_unknown_or_foreign_interaction_is_denied(case):
    gateway, _, challenges, *_ = case
    with pytest.raises(Denied, match="unknown-interaction"):
        gateway.cancel_interaction("not-issued")
    foreign = CompositionGateway(
        gateway.database,
        audience="different-audience",
        attesters=gateway.attesters,
        delegators=gateway.delegators,
        clock=gateway.clock,
    )
    with pytest.raises(Denied, match="unknown-interaction"):
        foreign.cancel_interaction(challenges["interaction_id"])
    commit(case)


def test_cancel_during_appraisal_is_rechecked_under_write_lock(case, monkeypatch):
    from openatt import protocol

    gateway, _, challenges, *_ = case
    original = protocol.appraise

    def after_appraisal(*args):
        result = original(*args)
        assert gateway.cancel_interaction(challenges["interaction_id"])
        return result

    monkeypatch.setattr(protocol, "appraise", after_appraisal)
    before = state(gateway)
    with pytest.raises(Denied, match="interaction-cancelled"):
        commit(case)
    assert state(gateway) == before
    assert not gateway.effects()


def test_cancel_and_commit_are_serialized(case):
    gateway, _, challenges, *_ = case
    barrier = threading.Barrier(2)

    def cancel():
        barrier.wait(timeout=10)
        return gateway.cancel_interaction(challenges["interaction_id"])

    def attempt():
        barrier.wait(timeout=10)
        try:
            commit(case)
            return True
        except Denied as error:
            assert str(error) == "interaction-cancelled"
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        cancellation, commitment = pool.submit(cancel), pool.submit(attempt)
        cancelled, committed = cancellation.result(), commitment.result()
    assert cancelled != committed
    assert len(gateway.effects()) == int(committed)
    expected = int(committed)
    assert state(gateway) == {
        "interactions": [(expected,)],
        "challenges": [(expected,), (expected,)],
        "grants": [(expected,)],
    }


def test_failed_cancellation_does_not_change_interaction(case):
    gateway, _, challenges, *_ = case
    before = state(gateway)
    with sqlite3.connect(gateway.database) as connection:
        connection.executescript(
            "CREATE TRIGGER fail_cancel BEFORE INSERT ON cancelled_interactions "
            "BEGIN SELECT RAISE(ABORT, 'fail'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError):
        gateway.cancel_interaction(challenges["interaction_id"])
    assert state(gateway) == before
    commit(case)


@pytest.mark.parametrize("modality", ["sight", "tactile"])
def test_refresh_reacquires_only_selected_leg(case, modality):
    gateway, action, original, _, evidence, now, display, controller, _ = case
    before = state(gateway)
    other = "tactile" if modality == "sight" else "sight"
    now[0] += 5
    replacement = gateway.refresh_challenge(
        action, original["interaction_id"], modality, expected_nonce=original["challenges"][modality]["nonce"]
    )
    assert replacement["interaction_id"] == original["interaction_id"]
    assert replacement["profile_digest"] == original["profile_digest"]
    assert replacement["challenges"][other] == original["challenges"][other]
    new = replacement["challenges"][modality]
    assert new["nonce"] != original["challenges"][modality]["nonce"]
    assert new["issued_at"] == now[0]
    assert new["expires_at"] == original["challenges"][modality]["expires_at"]
    assert state(gateway)["grants"] == before["grants"]
    assert not gateway.effects()
    with pytest.raises(Denied, match="challenge-set-mismatch"):
        commit(case)
    with pytest.raises(Denied, match="challenge-replaced"):
        gateway.refresh_challenge(
            action,
            original["interaction_id"],
            modality,
            expected_nonce=original["challenges"][modality]["nonce"],
        )
    # Only the selected modality's signed response is replaced.
    if modality == "sight":
        from openast.handoff import respond

        changed = respond(display, new, action, {"ready": True}, now=now[0])
    else:
        from openatt.handoff import respond

        changed = respond(controller, new, action, simulate(new), now=now[0])
    updated = {**evidence, modality: changed}
    restarted = CompositionGateway(
        gateway.database,
        audience=gateway.audience,
        attesters=gateway.attesters,
        delegators=gateway.delegators,
        clock=gateway.clock,
    )
    receipt = restarted.commit_composition(updated, case[3], action, original["interaction_id"])
    assert receipt["evidence_digest"] == digest({m: digest(unpack(e)) for m, e in updated.items()})
    assert len(restarted.effects()) == 1
    with pytest.raises(Denied, match="unknown-or-consumed-interaction"):
        restarted.refresh_challenge(action, original["interaction_id"], modality, expected_nonce=new["nonce"])


@pytest.mark.parametrize(
    "change,reason",
    [
        ("cancel", "interaction-cancelled"),
        ("expiry", "expired-at-refresh"),
        ("policy", "profile-or-action-mismatch"),
        ("action", "profile-or-action-mismatch"),
    ],
)
def test_refresh_cannot_resurrect_invalid_interaction(case, change, reason):
    gateway, action, original, _, _, now, *_ = case
    if change == "cancel":
        gateway.cancel_interaction(original["interaction_id"])
    elif change == "expiry":
        now[0] += 30
    elif change == "policy":
        gateway.configure_policy(policy_version="new-policy")
    else:
        action = Action(**{**action.document, "purpose": "different-purpose"})
    before = state(gateway)
    with pytest.raises(Denied, match=reason):
        gateway.refresh_challenge(
            action,
            original["interaction_id"],
            "sight",
            expected_nonce=original["challenges"]["sight"]["nonce"],
        )
    assert state(gateway) == before
    assert not gateway.effects()


def test_refresh_during_appraisal_invalidates_commit(case, monkeypatch):
    from openatt import protocol

    gateway, action, original, *_ = case
    appraise = protocol.appraise

    def refresh(*args):
        result = appraise(*args)
        gateway.refresh_challenge(
            action,
            original["interaction_id"],
            "sight",
            expected_nonce=original["challenges"]["sight"]["nonce"],
        )
        return result

    monkeypatch.setattr(protocol, "appraise", refresh)
    with pytest.raises(Denied, match="unknown-or-consumed-interaction"):
        commit(case)
    assert state(gateway)["grants"] == [(0,)]
    assert not gateway.effects()


def test_refresh_rollback_preserves_original_evidence(case):
    gateway, action, original, *_ = case
    before = state(gateway)
    with sqlite3.connect(gateway.database) as connection:
        connection.execute(
            "CREATE TRIGGER fail_refresh BEFORE UPDATE ON interactions BEGIN SELECT RAISE(ABORT, 'fail'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        gateway.refresh_challenge(
            action,
            original["interaction_id"],
            "sight",
            expected_nonce=original["challenges"]["sight"]["nonce"],
        )
    assert state(gateway) == before
    with sqlite3.connect(gateway.database) as connection:
        connection.execute("DROP TRIGGER fail_refresh")
    commit(case)


def test_retained_leg_is_rechecked_for_revocation(case):
    gateway, action, original, _, evidence, _, display, controller, _ = case
    updated = gateway.refresh_challenge(
        action, original["interaction_id"], "sight", expected_nonce=original["challenges"]["sight"]["nonce"]
    )
    fresh_sight = responses(display, controller, action, updated["challenges"])["sight"]
    gateway.revoke_issuer(controller.issuer)
    with pytest.raises(Denied, match="issuer-revoked"):
        commit(case, evidence={**evidence, "sight": fresh_sight})
    assert state(gateway)["grants"] == [(0,)]
    assert not gateway.effects()


def test_concurrent_refresh_and_commit_are_serialized(case):
    gateway, action, original, *_ = case
    barrier = threading.Barrier(2)

    def refresh():
        barrier.wait(timeout=10)
        try:
            gateway.refresh_challenge(
                action,
                original["interaction_id"],
                "sight",
                expected_nonce=original["challenges"]["sight"]["nonce"],
            )
            return True
        except Denied as error:
            assert str(error) == "unknown-or-consumed-interaction"
            return False

    def attempt():
        barrier.wait(timeout=10)
        try:
            commit(case)
            return True
        except Denied as error:
            assert str(error) in {"challenge-set-mismatch", "unknown-or-consumed-interaction"}
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        refresh_result, commit_result = pool.submit(refresh), pool.submit(attempt)
        refreshed, committed = refresh_result.result(), commit_result.result()
    assert refreshed != committed
    assert len(gateway.effects()) == int(committed)
    assert state(gateway)["grants"] == [(int(committed),)]


def batch_nonces(challenge_set):
    return {m: c["nonce"] for m, c in challenge_set["challenges"].items()}


def test_batch_refresh_retires_both_legs(case):
    gateway, action, original, _, evidence, now, display, controller, _ = case
    now[0] += 5
    new = gateway.refresh_challenges(
        action, original["interaction_id"], expected_nonces=batch_nonces(original)
    )
    assert new["interaction_id"] == original["interaction_id"]
    assert new["profile_digest"] == original["profile_digest"]
    for modality, challenge in new["challenges"].items():
        old = original["challenges"][modality]
        assert challenge["nonce"] != old["nonce"]
        assert challenge["issued_at"] == now[0]
        assert challenge["expires_at"] == old["expires_at"]
    assert len(set(batch_nonces(new).values())) == 2
    assert state(gateway) == {
        "interactions": [(0,)],
        "challenges": [(1,), (1,), (0,), (0,)],
        "grants": [(0,)],
    }
    fresh = responses(display, controller, action, new["challenges"])
    for modality in new["challenges"]:
        with pytest.raises(Denied, match="challenge-set-mismatch"):
            commit(case, evidence={**fresh, modality: evidence[modality]})
    restarted = CompositionGateway(
        gateway.database,
        audience=gateway.audience,
        attesters=gateway.attesters,
        delegators=gateway.delegators,
        clock=gateway.clock,
    )
    restarted.commit_composition(fresh, case[3], action, original["interaction_id"])
    assert len(restarted.effects()) == 1


@pytest.mark.parametrize("stale", ["sight", "tactile"])
def test_batch_refresh_stale_slot_rejects_entire_batch(case, stale):
    gateway, action, original, *_ = case
    current = gateway.refresh_challenge(
        action, original["interaction_id"], stale, expected_nonce=batch_nonces(original)[stale]
    )
    before = state(gateway)
    with pytest.raises(Denied, match="challenge-replaced"):
        gateway.refresh_challenges(action, original["interaction_id"], expected_nonces=batch_nonces(original))
    assert state(gateway) == before
    # Neither current slot was retired by the failed batch.
    gateway.refresh_challenges(action, original["interaction_id"], expected_nonces=batch_nonces(current))


@pytest.mark.parametrize("invalid", [{}, {"voice": "nonce"}, {"sight": ""}, ["sight"]])
def test_batch_refresh_rejects_invalid_selection(case, invalid):
    gateway, action, original, *_ = case
    before = state(gateway)
    with pytest.raises(ValueError):
        gateway.refresh_challenges(action, original["interaction_id"], expected_nonces=invalid)
    assert state(gateway) == before
    commit(case)


def test_batch_refresh_second_insert_failure_rolls_back_both(case):
    gateway, action, original, *_ = case
    before = state(gateway)
    with sqlite3.connect(gateway.database) as connection:
        connection.execute(
            "CREATE TRIGGER fail_second_refresh BEFORE INSERT ON challenges "
            "WHEN (SELECT count(*) FROM challenges WHERE consumed=1) = 2 "
            "BEGIN SELECT RAISE(ABORT, 'fail second insert'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="fail second insert"):
        gateway.refresh_challenges(action, original["interaction_id"], expected_nonces=batch_nonces(original))
    assert state(gateway) == before
    commit(case)


def test_batch_refresh_and_commit_are_serialized(case):
    gateway, action, original, *_ = case
    barrier = threading.Barrier(2)

    def refresh():
        barrier.wait(timeout=10)
        try:
            gateway.refresh_challenges(
                action, original["interaction_id"], expected_nonces=batch_nonces(original)
            )
            return True
        except Denied as error:
            assert str(error) == "unknown-or-consumed-interaction"
            return False

    def attempt():
        barrier.wait(timeout=10)
        try:
            commit(case)
            return True
        except Denied as error:
            assert str(error) in {"challenge-set-mismatch", "unknown-or-consumed-interaction"}
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        refresh_result, commit_result = pool.submit(refresh), pool.submit(attempt)
        refreshed, committed = refresh_result.result(), commit_result.result()
    assert refreshed != committed
    assert len(gateway.effects()) == int(committed)
    assert state(gateway)["grants"] == [(int(committed),)]
    assert state(gateway)["challenges"] == ([(1,), (1,), (0,), (0,)] if refreshed else [(1,), (1,)])


@pytest.mark.parametrize("changed,slot", [("display", "sight"), ("contact", "tactile")])
def test_dependency_plan_drives_single_refresh(case, changed, slot):
    from modality_trust.dependencies import DependencyPolicy

    gateway, action, challenge_set, token, evidence, _, display, controller, _ = case
    policy = DependencyPolicy(sight=("display",), tactile=("contact",), interaction=("task",))
    previous = dict.fromkeys(policy.keys, 1)
    plan = policy.plan(previous, dict(previous, **{changed: 2}))
    assert not plan.cancel and plan.refresh == (slot,)
    interaction = challenge_set["interaction_id"]
    updated = gateway.refresh_challenge(
        action, interaction, slot, expected_nonce=challenge_set["challenges"][slot]["nonce"]
    )
    with pytest.raises(Denied):
        gateway.commit_composition(evidence, token, action, interaction)
    new_evidence = responses(display, controller, action, updated["challenges"])
    replacement = dict(evidence, **{slot: new_evidence[slot]})
    assert gateway.commit_composition(replacement, token, action, interaction)["result"] == "committed"


def test_dependency_plan_drives_whole_interaction_cancel(case):
    from modality_trust.dependencies import DependencyPolicy

    gateway, _, challenge_set, _, _, _, *_ = case
    policy = DependencyPolicy(sight=("display",), tactile=("contact",), interaction=("task",))
    previous = dict.fromkeys(policy.keys, 1)
    plan = policy.plan(previous, dict(previous, task=2))
    assert plan.cancel
    assert gateway.cancel_interaction(challenge_set["interaction_id"])
    with pytest.raises(Denied, match="interaction-cancelled"):
        commit(case)
