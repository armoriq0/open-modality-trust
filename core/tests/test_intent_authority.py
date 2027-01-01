from dataclasses import FrozenInstanceError

import pytest

from modality_trust import Action, Denied, Signer, canonical, grant, unpack
from modality_trust.intent_authority import (
    LOCAL_KIND,
    LOCAL_PROVIDER,
    LocalReferenceProvider,
    collect_order_action,
    issue_local_intent,
)
from modality_trust.intent_demo import run_demo


@pytest.fixture
def fixture(tmp_path):
    issuer = Signer.generate("owner")
    action = collect_order_action("agent", "42")
    now = [1000]
    database = str(tmp_path / "authority.sqlite3")

    def provider():
        return LocalReferenceProvider(
            database,
            audience="store",
            issuers={issuer.issuer: issuer.public_key},
            clock=lambda: now[0],
        )

    token = issue_local_intent(issuer, action, "store", now=now[0])
    return issuer, action, now, provider, token


def test_exact_pickup_and_immutable_snapshot(fixture):
    issuer, action, _, provider, token = fixture
    result = provider().verify_authority(token, action)
    assert result.provider == LOCAL_PROVIDER
    assert result.issuer == issuer.issuer
    assert result.audience == "store"
    assert result.action.document == {
        "principal": "agent",
        "action": "collect",
        "resource": "order/42",
        "purpose": "pickup",
        "arguments": {"changes": [], "extra_payment_cents": 0},
    }
    assert len(result.authority_digest) == 64
    result.action.document["arguments"]["changes"].append("address")
    assert result.action.digest == action.digest
    with pytest.raises(FrozenInstanceError):
        result.intent_id = "other"


@pytest.mark.parametrize(
    "field,value",
    [
        ("principal", "another-agent"),
        ("action", "pay"),
        ("resource", "order/43"),
        ("purpose", "resale"),
        ("arguments", {"changes": ["address"], "extra_payment_cents": 0}),
        ("arguments", {"changes": [], "extra_payment_cents": 1}),
        ("arguments", {"changes": [], "extra_payment_cents": False}),
        ("arguments", {"changes": []}),
        ("arguments", {"changes": [], "extra_payment_cents": 0, "override": True}),
    ],
)
def test_scope(fixture, field, value):
    _, action, _, provider, token = fixture
    candidate = Action(**{**action.document, field: value})
    with pytest.raises(Denied, match="intent-action-scope"):
        provider().verify_authority(token, candidate)


def test_wrong_audience(fixture):
    issuer, action, now, provider, _ = fixture
    token = issue_local_intent(issuer, action, "another-store", now=now[0])
    with pytest.raises(Denied, match="intent-audience"):
        provider().verify_authority(token, action)


@pytest.mark.parametrize("offset", [-1, 60, 61])
def test_not_current(fixture, offset):
    _, action, now, provider, token = fixture
    now[0] += offset
    with pytest.raises(Denied, match="intent-not-current"):
        provider().verify_authority(token, action)


@pytest.mark.parametrize("same_name", [False, True])
def test_forged_issuer(fixture, same_name):
    issuer, action, now, provider, _ = fixture
    forged = Signer.generate(issuer.issuer if same_name else "untrusted")
    token = issue_local_intent(forged, action, "store", now=now[0])
    with pytest.raises(Denied):
        provider().verify_authority(token, action)


def test_tamper(fixture):
    _, action, _, provider, token = fixture
    envelope = unpack(token)
    envelope["protected"]["body"]["expires_at"] += 30
    with pytest.raises(Denied):
        provider().verify_authority(canonical(envelope), action)


def test_role_separation(fixture):
    issuer, action, now, provider, _ = fixture
    for token in (
        grant(issuer, action, "store", now=now[0]),
        issuer.sign("sight-evidence", {"action": action.document}),
        issuer.sign("tactile-evidence", {"action": action.document}),
    ):
        with pytest.raises(Denied):
            provider().verify_authority(token, action)


@pytest.mark.parametrize("kind", ["intent", "issuer"])
def test_revocation_before_check_and_after_restart(fixture, kind):
    issuer, action, _, provider, token = fixture
    intent_id = unpack(token)["protected"]["body"]["id"]
    if kind == "intent":
        provider().revoke_intent(issuer.issuer, intent_id)
    else:
        provider().revoke_issuer(issuer.issuer)
    with pytest.raises(Denied, match="intent-revoked"):
        provider().verify_authority(token, action)


def test_recheck_revocation(fixture):
    _, action, _, provider, token = fixture
    result = provider().verify_authority(token, action)
    provider().revoke_intent(result.issuer, result.intent_id)
    with pytest.raises(Denied, match="intent-revoked"):
        provider().verify_authority(token, action)


@pytest.mark.parametrize("field,value", [("expires_at", 5001), ("issued_at", True), ("extra", "x")])
def test_signed_malformed_claim(fixture, field, value):
    issuer, action, _, provider, token = fixture
    body = unpack(token)["protected"]["body"]
    body[field] = value
    malformed = issuer.sign(LOCAL_KIND, body)
    with pytest.raises(Denied):
        provider().verify_authority(malformed, action)


def test_missing_revocation_state_fails_closed(fixture):
    import sqlite3

    _, action, _, provider, token = fixture
    configured = provider()
    with sqlite3.connect(configured._database) as db:
        db.execute("DROP TABLE local_intent_revoked")
    with pytest.raises(Denied, match="invalid-intent-authority"):
        configured.verify_authority(token, action)


def test_demo():
    result = run_demo()
    assert result["provider"] == LOCAL_PROVIDER
    assert result["authorized_action"]["resource"] == "order/42"
    assert result["wrong_order"] == "intent-action-scope"
    assert result["revoked"] == "intent-revoked"
    assert result["effect_executed"] is False
