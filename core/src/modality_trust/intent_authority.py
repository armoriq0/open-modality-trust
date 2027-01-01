"""Opt-in authority boundary, not an ArmorIQ token verifier or an evidence adapter."""

from __future__ import annotations

import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from typing import Mapping, Protocol

from .crypto import Signer, canonical, digest, exact, identifier, integer, unpack, verify
from .gateway import Action, Denied

LOCAL_KIND = "local-reference-intent-authority"
LOCAL_PROVIDER = "local-reference-v1"
MAX_TTL = 3600


@dataclass(frozen=True)
class VerifiedIntent:
    """A snapshot of a decision, never a credential or proof of physical effect."""

    provider: str
    issuer: str
    intent_id: str
    audience: str
    action: Action
    authority_digest: str
    issued_at: int
    expires_at: int


class IntentProvider(Protocol):
    """Configured trusted provider; callers must recheck at their effect boundary."""

    def verify_authority(self, token: bytes, action: Action) -> VerifiedIntent: ...


def collect_order_action(principal: str, order_id: str) -> Action:
    """Trusted application mapping of pickup-only intent to an exact action."""
    return Action(
        principal,
        "collect",
        "order/" + identifier(order_id),
        "pickup",
        {"changes": [], "extra_payment_cents": 0},
    )


def issue_local_intent(
    signer: Signer, action: Action, audience: str, *, now: int, ttl: int = 60
) -> bytes:
    """Synthetic issuer helper; never expose this to an agent or observation signer."""
    start = integer(now)
    end = integer(start + integer(ttl, 1, MAX_TTL))
    return signer.sign(
        LOCAL_KIND,
        {
            "id": secrets.token_hex(16),
            "audience": identifier(audience),
            "action": action.document,
            "issued_at": start,
            "expires_at": end,
        },
    )


class LocalReferenceProvider:
    """Local Ed25519 authority with durable revocation, isolated from v1/v2 grants."""

    def __init__(
        self,
        database: str,
        *,
        audience: str,
        issuers: Mapping[str, bytes],
        clock=None,
    ):
        self._database = str(database)
        if not self._database or self._database == ":memory:":
            raise ValueError("use a file database")
        self._audience = identifier(audience)
        self._issuers = {identifier(key): bytes(value) for key, value in issuers.items()}
        self._clock = clock or (lambda: int(time.time()))
        with closing(sqlite3.connect(self._database)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS local_intent_revoked (
                    issuer TEXT NOT NULL, intent_id TEXT NOT NULL,
                    PRIMARY KEY (issuer, intent_id));
                CREATE TABLE IF NOT EXISTS local_intent_revoked_issuers (
                    issuer TEXT PRIMARY KEY);
            """)

    def revoke_intent(self, issuer: str, intent_id: str) -> None:
        with closing(sqlite3.connect(self._database)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO local_intent_revoked VALUES (?, ?)",
                (identifier(issuer), identifier(intent_id)),
            )

    def revoke_issuer(self, issuer: str) -> None:
        with closing(sqlite3.connect(self._database)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO local_intent_revoked_issuers VALUES (?)",
                (identifier(issuer),),
            )

    def verify_authority(self, token: bytes, action: Action) -> VerifiedIntent:
        try:
            if type(token) is not bytes or type(action) is not Action:
                raise ValueError("invalid authority or action type")
            protected = verify(token, self._issuers, LOCAL_KIND)
            issuer, body = protected["issuer"], protected["body"]
            exact(body, ("id", "audience", "action", "issued_at", "expires_at"))
            intent_id = identifier(body["id"])
            if identifier(body["audience"]) != self._audience:
                raise Denied("intent-audience")
            # Canonical bytes (not Python equality) distinguish true from 1.
            if canonical(body["action"]) != canonical(action.document):
                raise Denied("intent-action-scope")
            start, end = integer(body["issued_at"]), integer(body["expires_at"])
            if not 1 <= end - start <= MAX_TTL:
                raise Denied("intent-lifetime")
            with closing(sqlite3.connect(self._database)) as db:
                revoked = db.execute(
                    """SELECT EXISTS(SELECT 1 FROM local_intent_revoked
                       WHERE issuer=? AND intent_id=?) OR
                       EXISTS(SELECT 1 FROM local_intent_revoked_issuers WHERE issuer=?)""",
                    (issuer, intent_id, issuer),
                ).fetchone()[0]
                now = integer(self._clock())
                if not start <= now < end:
                    raise Denied("intent-not-current")
                if revoked:
                    raise Denied("intent-revoked")
            return VerifiedIntent(
                LOCAL_PROVIDER,
                issuer,
                intent_id,
                self._audience,
                action,
                digest(unpack(token)),
                start,
                end,
            )
        except Denied:
            raise
        except (ValueError, TypeError, KeyError, sqlite3.Error) as error:
            raise Denied("invalid-intent-authority") from error
