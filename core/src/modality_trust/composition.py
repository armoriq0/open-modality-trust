"""Opt-in v2 sight AND tactile authorization for one atomic local receipt.

The v1 codec and gateway remain unchanged. A conjunction has a separate signature
domain, a verifier-selected policy, and an exact persisted set of challenges.
Voice assertions may use this codec but are never accepted as a conjunctive leg.
"""

from __future__ import annotations

import base64
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .crypto import Signer, canonical, digest, exact, identifier, integer, unpack
from .gateway import ASSUMPTIONS, BASE, MODALITIES, Action, Denied, Gateway

DOMAIN = b"OpenModalityTrust/composition/2\x00"
CHALLENGE_KEYS = (
    "v",
    "audience",
    "modality",
    "nonce",
    "interaction_id",
    "request_digest",
    "profile_digest",
    "issued_at",
    "expires_at",
)
REQUIRED = {
    "sight": BASE | {"signed-statement"},
    "tactile": BASE | {"reported-contact", "reported-pattern-match"},
}


def _slot_snapshot(revisions, *, complete=True):
    if type(revisions) is not dict or not revisions:
        raise ValueError("a nonempty slot revision map is required")
    result = dict(revisions)
    if not set(result) <= MODALITIES or (complete and set(result) != MODALITIES):
        raise ValueError("invalid slot revision map")
    for revision in result.values():
        integer(revision)
    return result


def _hash(value):
    identifier(value)
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("invalid digest")
    return value


def sign(signer: Signer, kind: str, body: dict) -> bytes:
    """Sign in the explicitly separate composition v2 domain."""
    if type(body) is not dict:
        raise ValueError("body must be an object")
    protected = {"v": 2, "kind": identifier(kind), "issuer": identifier(signer.issuer), "body": body}
    signature = signer.key.sign(DOMAIN + canonical(protected))
    return canonical({"protected": protected, "signature": base64.b64encode(signature).decode("ascii")})


def verify(token: bytes | str, keys: dict[str, bytes], kind: str) -> dict:
    envelope = unpack(token)
    exact(envelope, ("protected", "signature"))
    protected = envelope["protected"]
    exact(protected, ("v", "kind", "issuer", "body"))
    if type(protected["v"]) is not int or protected["v"] != 2 or protected["kind"] != kind:
        raise ValueError("wrong composition version or role")
    issuer = identifier(protected["issuer"])
    if issuer not in keys or type(protected["body"]) is not dict:
        raise ValueError("unconfigured issuer")
    try:
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError("signature length")
        Ed25519PublicKey.from_public_bytes(keys[issuer]).verify(signature, DOMAIN + canonical(protected))
    except (InvalidSignature, ValueError, TypeError) as error:
        raise ValueError("signature rejected") from error
    return protected


def validate_challenge(challenge: dict, *, now: int, modality: str):
    exact(challenge, CHALLENGE_KEYS)
    if (
        type(challenge["v"]) is not int
        or challenge["v"] != 2
        or modality not in MODALITIES
        or challenge["modality"] != modality
    ):
        raise ValueError("wrong composition challenge profile")
    for key in ("audience", "nonce", "interaction_id"):
        identifier(challenge[key])
    for key in ("request_digest", "profile_digest"):
        _hash(challenge[key])
    start, end = integer(challenge["issued_at"]), integer(challenge["expires_at"])
    if not start <= integer(now) < end or not 1 <= end - start <= 120:
        raise ValueError("challenge expired or not yet valid")


def _policy(policy_version, permitted_assumptions=None):
    identifier(policy_version)
    allowed = permitted_assumptions
    if allowed is None:
        allowed = {m: [ASSUMPTIONS[m]] for m in sorted(MODALITIES)}
    if type(allowed) is not dict or set(allowed) != MODALITIES:
        raise ValueError("assumptions must be indexed by both modalities")
    result = {}
    for modality, assumptions in allowed.items():
        if isinstance(assumptions, str) or not isinstance(assumptions, (list, tuple, set, frozenset)):
            raise ValueError("invalid assumptions")
        for assumption in assumptions:
            identifier(assumption)
        if len(set(assumptions)) != len(assumptions):
            raise ValueError("duplicate assumption")
        result[modality] = sorted(assumptions)
    return {"v": 2, "policy_version": policy_version, "permitted_assumptions": result}


class CompositionProfile:
    """Immutable canonical snapshot selected by the trusted gateway, never a model."""

    __slots__ = ("_encoded",)

    def __init__(
        self, action: Action, audience: str, *, policy_version="conjunction-v1", permitted_assumptions=None
    ):
        policy = _policy(policy_version, permitted_assumptions)
        object.__setattr__(
            self,
            "_encoded",
            canonical(
                {
                    "v": 2,
                    "audience": identifier(audience),
                    "action": action.document,
                    "request_digest": action.digest,
                    "required_modalities": sorted(MODALITIES),
                    "required_guarantees": {m: sorted(REQUIRED[m]) for m in sorted(MODALITIES)},
                    "permitted_assumptions": policy["permitted_assumptions"],
                    "policy_version": policy_version,
                }
            ),
        )

    def __setattr__(self, name, value):
        raise AttributeError("immutable profile")

    @property
    def document(self):
        return unpack(self._encoded)

    @property
    def digest(self):
        return digest(self.document)


def grant(signer: Signer, profile: CompositionProfile, *, now: int, ttl: int = 60) -> bytes:
    integer(now)
    integer(ttl, 1, 3600)
    document = profile.document
    return sign(
        signer,
        "composition-grant",
        {
            "id": secrets.token_hex(16),
            "principal": document["action"]["principal"],
            "audience": document["audience"],
            "request_digest": document["request_digest"],
            "profile_digest": profile.digest,
            "required_modalities": document["required_modalities"],
            "policy_version": document["policy_version"],
            "issued_at": now,
            "expires_at": now + ttl,
        },
    )


class CompositionGateway(Gateway):
    """A trusted conjunction policy with durable policy updates and one-use state.

    Constructor policy initializes a new database only; the database's current
    policy survives restart. configure_policy is the trusted migration boundary.
    The inherited v1 commit accepts only v1 grants and v1 challenges as before.
    """

    def __init__(self, *args, policy_version="conjunction-v1", permitted_assumptions=None, **kwargs):
        initial = _policy(policy_version, permitted_assumptions)
        super().__init__(*args, **kwargs)
        roots = [set(self.attesters.get(m, {}).values()) for m in sorted(MODALITIES)]
        owners = set(self.delegators.values())
        if roots[0] & roots[1] or any(keys & owners for keys in roots):
            raise ValueError("composition requires separate modality and owner keys")
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS composition_policy (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), document BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS composition_policy_history (version TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS interactions (
                    id TEXT PRIMARY KEY, document BLOB NOT NULL, profile BLOB NOT NULL,
                    consumed INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS cancelled_interactions (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS composition_context (
                    audience TEXT PRIMARY KEY, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS composition_context_bindings (
                    interaction_id TEXT PRIMARY KEY, audience TEXT NOT NULL, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS composition_slot_context (
                    audience TEXT PRIMARY KEY, document BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS composition_slot_bindings (
                    interaction_id TEXT PRIMARY KEY, audience TEXT NOT NULL, document BLOB NOT NULL);
            """)
            connection.execute(
                "INSERT OR IGNORE INTO composition_policy VALUES (1, ?)", (canonical(initial),)
            )
            current = unpack(
                connection.execute("SELECT document FROM composition_policy WHERE singleton=1").fetchone()[0]
            )
            connection.execute(
                "INSERT OR IGNORE INTO composition_policy_history VALUES (?)", (current["policy_version"],)
            )

            connection.execute("INSERT OR IGNORE INTO composition_context VALUES (?, 0)", (self.audience,))
            connection.execute(
                "INSERT OR IGNORE INTO composition_slot_context VALUES (?, ?)",
                (self.audience, canonical(dict.fromkeys(MODALITIES, 0))),
            )

    def _context_revision(self, connection) -> int:
        row = connection.execute(
            "SELECT revision FROM composition_context WHERE audience=?", (self.audience,)
        ).fetchone()
        if row is None:
            raise Denied("context-unavailable")
        return integer(row[0])

    def context_revision(self) -> int:
        """Read the current durable, audience-wide logical context revision."""
        with self._connect() as connection:
            return self._context_revision(connection)

    def advance_context(self, *, expected_revision: int) -> int:
        """Trusted application fence for a whole-context change.

        Compare and advance under the receipt write lock. All outstanding
        compositions for this audience become stale; grants are not revoked.
        This does not observe or synchronize physical context.
        """
        integer(expected_revision)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._context_revision(connection) != expected_revision:
                raise Denied("context-revision-mismatch")
            revision = integer(expected_revision + 1)
            connection.execute(
                "UPDATE composition_context SET revision=? WHERE audience=?", (revision, self.audience)
            )
            connection.commit()
            return revision

    def _require_current_context(self, connection, interaction_id):
        row = connection.execute(
            "SELECT revision FROM composition_context_bindings WHERE interaction_id=? AND audience=?",
            (interaction_id, self.audience),
        ).fetchone()
        if row is None or row[0] != self._context_revision(connection):
            raise Denied("interaction-context-stale")

    def _slot_revisions(self, connection):
        row = connection.execute(
            "SELECT document FROM composition_slot_context WHERE audience=?", (self.audience,)
        ).fetchone()
        if row is None:
            raise Denied("slot-context-unavailable")
        return _slot_snapshot(unpack(row[0]))

    def _bound_slots(self, connection, interaction_id):
        row = connection.execute(
            "SELECT document FROM composition_slot_bindings WHERE interaction_id=? AND audience=?",
            (interaction_id, self.audience),
        ).fetchone()
        if row is None:
            raise Denied("interaction-slot-context-stale")
        return _slot_snapshot(unpack(row[0]))

    def _require_current_slots(self, connection, interaction_id):
        if self._bound_slots(connection, interaction_id) != self._slot_revisions(connection):
            raise Denied("interaction-slot-context-stale")

    def context_snapshot(self) -> dict:
        """Read whole-context and slot revisions in one SQLite read snapshot."""
        with self._connect() as connection:
            connection.execute("BEGIN")
            return {
                "revision": self._context_revision(connection),
                "slots": self._slot_revisions(connection),
            }

    def reacquisition_plan(self, action: Action, interaction_id: str) -> dict:
        """Read which slot fences require refresh, without authorizing a receipt.

        The returned nonce and slot revision are compare-and-swap inputs for
        refresh_challenge. They may become stale immediately after this read.
        A slot absent from the plan is not necessarily valid evidence.
        """
        identifier(interaction_id)
        with self._connect() as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT document, profile, consumed FROM interactions WHERE id=?", (interaction_id,)
            ).fetchone()
            if row is None or unpack(row[1])["audience"] != self.audience:
                raise Denied("unknown-interaction")
            if row[2]:
                raise Denied("unknown-or-consumed-interaction")
            if connection.execute(
                "SELECT 1 FROM cancelled_interactions WHERE id=?", (interaction_id,)
            ).fetchone():
                raise Denied("interaction-cancelled")
            if row[1] != canonical(self._profile(connection, action).document):
                raise Denied("profile-or-action-mismatch")
            self._require_current_context(connection, interaction_id)
            bound = self._bound_slots(connection, interaction_id)
            slots = self._slot_revisions(connection)
            challenges = unpack(row[0])["challenges"]
            now = integer(self.clock())
            for challenge in challenges.values():
                if not challenge["issued_at"] <= now < challenge["expires_at"]:
                    raise Denied("expired-at-refresh")
                stored = connection.execute(
                    "SELECT document, consumed FROM challenges WHERE nonce=?", (challenge["nonce"],)
                ).fetchone()
                if stored is None or stored[0] != canonical(challenge) or stored[1]:
                    raise Denied("unknown-or-consumed-challenge")
            return {
                "interaction_id": interaction_id,
                "context_revision": self._context_revision(connection),
                "expires_at": min(challenge["expires_at"] for challenge in challenges.values()),
                "refresh": {
                    slot: {
                        "expected_nonce": challenges[slot]["nonce"],
                        "expected_slot_revision": slots[slot],
                    }
                    for slot in sorted(MODALITIES)
                    if bound[slot] != slots[slot]
                },
            }

    def advance_slot_context(self, *, expected_context_revision: int, expected_revisions: dict[str, int]):
        """Atomically advance the affected slots, without changing owner permission.

        Only trusted application code can identify the affected slots. An update
        to both slots is all-or-nothing. The whole-context revision must also
        match, so an update based on an abandoned context is not applied.
        """
        integer(expected_context_revision)
        expected = _slot_snapshot(expected_revisions, complete=False)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._context_revision(connection) != expected_context_revision:
                raise Denied("context-revision-mismatch")
            current = self._slot_revisions(connection)
            if any(current[slot] != revision for slot, revision in expected.items()):
                raise Denied("slot-context-revision-mismatch")
            for slot in expected:
                current[slot] = integer(current[slot] + 1)
            connection.execute(
                "UPDATE composition_slot_context SET document=? WHERE audience=?",
                (canonical(current), self.audience),
            )
            connection.commit()
            return current

    def _profile(self, connection, action):
        policy = unpack(
            connection.execute("SELECT document FROM composition_policy WHERE singleton=1").fetchone()[0]
        )
        return CompositionProfile(
            action,
            self.audience,
            policy_version=policy["policy_version"],
            permitted_assumptions=policy["permitted_assumptions"],
        )

    def profile(self, action: Action) -> CompositionProfile:
        with self._connect() as connection:
            return self._profile(connection, action)

    def configure_policy(self, *, policy_version: str, permitted_assumptions=None):
        """Invalidate outstanding interactions when the trusted policy migrates."""
        new = _policy(policy_version, permitted_assumptions)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            old = unpack(
                connection.execute("SELECT document FROM composition_policy WHERE singleton=1").fetchone()[0]
            )
            if old["policy_version"] == policy_version and old != new:
                raise ValueError("changed policy requires a new version")
            if old == new:
                connection.commit()
                return
            if connection.execute(
                "SELECT 1 FROM composition_policy_history WHERE version=?", (policy_version,)
            ).fetchone():
                raise ValueError("policy version cannot be reused")
            connection.execute("INSERT INTO composition_policy_history VALUES (?)", (policy_version,))
            connection.execute(
                "UPDATE composition_policy SET document=? WHERE singleton=1", (canonical(new),)
            )
            connection.commit()

    def challenge_set(
        self,
        action: Action,
        *,
        ttl=30,
        expected_context_revision: int | None = None,
        expected_slot_revisions: dict[str, int] | None = None,
    ) -> dict:
        """Issue a set bound to the current whole-context and slot revisions."""
        integer(ttl, 1, 120)
        if expected_context_revision is not None:
            integer(expected_context_revision)
        if expected_slot_revisions is not None:
            expected_slot_revisions = _slot_snapshot(expected_slot_revisions)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            revision = self._context_revision(connection)
            slots = self._slot_revisions(connection)
            if expected_context_revision is not None and revision != expected_context_revision:
                raise Denied("context-revision-mismatch")
            if expected_slot_revisions is not None and slots != expected_slot_revisions:
                raise Denied("slot-context-revision-mismatch")
            profile, now = self._profile(connection, action), integer(self.clock())
            interaction = secrets.token_hex(16)
            challenges = {}
            used = {interaction}
            for modality in sorted(MODALITIES):
                nonce = secrets.token_hex(16)
                while nonce in used:
                    nonce = secrets.token_hex(16)
                used.add(nonce)
                challenge = {
                    "v": 2,
                    "audience": self.audience,
                    "modality": modality,
                    "nonce": nonce,
                    "interaction_id": interaction,
                    "request_digest": action.digest,
                    "profile_digest": profile.digest,
                    "issued_at": now,
                    "expires_at": now + ttl,
                }
                challenges[modality] = challenge
                connection.execute(
                    "INSERT INTO challenges(nonce, document) VALUES (?, ?)", (nonce, canonical(challenge))
                )
            result = {
                "v": 2,
                "interaction_id": interaction,
                "profile_digest": profile.digest,
                "challenges": challenges,
            }
            connection.execute(
                "INSERT INTO interactions(id, document, profile) VALUES (?, ?, ?)",
                (interaction, canonical(result), canonical(profile.document)),
            )
            connection.execute(
                "INSERT INTO composition_context_bindings VALUES (?, ?, ?)",
                (interaction, self.audience, revision),
            )
            connection.execute(
                "INSERT INTO composition_slot_bindings VALUES (?, ?, ?)",
                (interaction, self.audience, canonical(slots)),
            )
            connection.commit()
            return result

    def cancel_interaction(self, interaction_id: str) -> bool:
        """Cancel an existing interaction at the trusted application boundary.

        True means cancelled (including a repeated cancellation); False means a
        receipt already committed. Unknown or foreign-audience IDs are denied.
        This invalidates only the interaction, not its independently scoped grant.
        """
        identifier(interaction_id)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT profile, consumed FROM interactions WHERE id=?", (interaction_id,)
            ).fetchone()
            if row is None or unpack(row[0])["audience"] != self.audience:
                raise Denied("unknown-interaction")
            if row[1]:
                connection.commit()
                return False
            connection.execute("INSERT OR IGNORE INTO cancelled_interactions VALUES (?)", (interaction_id,))
            connection.commit()
            return True

    def refresh_challenge(
        self,
        action: Action,
        interaction_id: str,
        modality: str,
        *,
        expected_nonce: str,
        expected_slot_revision: int | None = None,
    ) -> dict:
        """Retire one challenge without changing the action, profile or deadline.

        Trusted application code selects the affected modality. The expected nonce
        prevents stale invalidation requests from retiring a newer challenge.
        Unchanged evidence must still be independently appraised at commit.
        """
        if type(modality) is not str or modality not in MODALITIES:
            raise ValueError("unsupported modality")
        return self.refresh_challenges(
            action,
            interaction_id,
            expected_nonces={modality: expected_nonce},
            expected_slot_revisions=(
                None if expected_slot_revision is None else {modality: expected_slot_revision}
            ),
        )

    def refresh_challenges(
        self,
        action: Action,
        interaction_id: str,
        *,
        expected_nonces: dict[str, str],
        expected_slot_revisions: dict[str, int] | None = None,
    ) -> dict:
        """Atomically replace selected challenges and bind current slot revisions.

        Every supplied nonce and revision must still match. An omitted revision
        map retains the trusted single-slot API's unconditional revision binding.
        This operation does not appraise evidence or authorize a receipt.
        """
        identifier(interaction_id)
        if type(expected_nonces) is not dict or not expected_nonces:
            raise ValueError("a nonempty expected nonce map is required")
        expected_nonces = dict(expected_nonces)
        if not set(expected_nonces) <= MODALITIES:
            raise ValueError("unsupported modality")
        for nonce in expected_nonces.values():
            identifier(nonce)
        if expected_slot_revisions is not None:
            if type(expected_slot_revisions) is not dict:
                raise ValueError("expected slot revisions must be a map")
            expected_slot_revisions = dict(expected_slot_revisions)
            if set(expected_slot_revisions) != set(expected_nonces):
                raise ValueError("expected revisions must match selected modalities")
            for revision in expected_slot_revisions.values():
                integer(revision)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT document, profile, consumed FROM interactions WHERE id=?", (interaction_id,)
            ).fetchone()
            if row is None or unpack(row[1])["audience"] != self.audience:
                raise Denied("unknown-interaction")
            if row[2]:
                raise Denied("unknown-or-consumed-interaction")
            if connection.execute(
                "SELECT 1 FROM cancelled_interactions WHERE id=?", (interaction_id,)
            ).fetchone():
                raise Denied("interaction-cancelled")
            if row[1] != canonical(self._profile(connection, action).document):
                raise Denied("profile-or-action-mismatch")
            self._require_current_context(connection, interaction_id)
            bound = self._bound_slots(connection, interaction_id)
            slots = self._slot_revisions(connection)
            if expected_slot_revisions is not None and any(
                slots[slot] != revision for slot, revision in expected_slot_revisions.items()
            ):
                raise Denied("slot-context-revision-mismatch")
            current = unpack(row[0])
            challenges = current["challenges"]
            if any(challenges[slot]["nonce"] != nonce for slot, nonce in expected_nonces.items()):
                raise Denied("challenge-replaced")
            now = integer(self.clock())
            for challenge in challenges.values():
                if not challenge["issued_at"] <= now < challenge["expires_at"]:
                    raise Denied("expired-at-refresh")
                stored = connection.execute(
                    "SELECT document, consumed FROM challenges WHERE nonce=?", (challenge["nonce"],)
                ).fetchone()
                if stored is None or stored[0] != canonical(challenge) or stored[1]:
                    raise Denied("unknown-or-consumed-challenge")
            for modality, expected_nonce in sorted(expected_nonces.items()):
                old = challenges[modality]
                nonce = secrets.token_hex(16)
                while (
                    nonce == interaction_id
                    or connection.execute("SELECT 1 FROM challenges WHERE nonce=?", (nonce,)).fetchone()
                ):
                    nonce = secrets.token_hex(16)
                replacement = dict(old, nonce=nonce, issued_at=now)
                challenges[modality] = replacement
                connection.execute("UPDATE challenges SET consumed=1 WHERE nonce=?", (expected_nonce,))
                connection.execute(
                    "INSERT INTO challenges(nonce, document) VALUES (?, ?)", (nonce, canonical(replacement))
                )
                bound[modality] = slots[modality]
            connection.execute(
                "UPDATE interactions SET document=? WHERE id=?", (canonical(current), interaction_id)
            )
            connection.execute(
                "UPDATE composition_slot_bindings SET document=? WHERE interaction_id=? AND audience=?",
                (canonical(bound), interaction_id, self.audience),
            )
            connection.commit()
            return current

    def _composition_grant(self, token):
        try:
            protected = verify(token, self.delegators, "composition-grant")
            body = protected["body"]
            exact(
                body,
                (
                    "id",
                    "principal",
                    "audience",
                    "request_digest",
                    "profile_digest",
                    "required_modalities",
                    "policy_version",
                    "issued_at",
                    "expires_at",
                ),
            )
            for key in ("id", "principal", "audience", "policy_version"):
                identifier(body[key])
            for key in ("request_digest", "profile_digest"):
                _hash(body[key])
            if body["required_modalities"] != sorted(MODALITIES):
                raise ValueError("conjunction cannot be downgraded")
            start, end = integer(body["issued_at"]), integer(body["expires_at"])
            if body["audience"] != self.audience or not 1 <= end - start <= 3600:
                raise ValueError("grant audience or lifetime")
            return protected
        except (ValueError, TypeError, KeyError) as error:
            raise Denied("invalid-composition-grant") from error

    def register_grant(self, token: bytes):
        try:
            version = unpack(token)["protected"]["v"]
        except (ValueError, TypeError, KeyError) as error:
            raise Denied("invalid-grant") from error
        if type(version) is int and version == 1:
            return super().register_grant(token)
        permission = self._composition_grant(token)
        scope = permission["body"]
        if not scope["issued_at"] <= integer(self.clock()) < scope["expires_at"]:
            raise Denied("grant-not-current")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT OR IGNORE INTO grants(id, token_digest) VALUES (?, ?)",
                (scope["id"], digest(unpack(token))),
            )
            row = connection.execute("SELECT token_digest FROM grants WHERE id=?", (scope["id"],)).fetchone()
            if row[0] != digest(unpack(token)):
                raise Denied("grant-id-collision")
            connection.commit()

    def commit_composition(
        self, evidence: dict[str, bytes], token: bytes, action: Action, interaction_id: str
    ) -> dict:
        """Independently appraise both legs, then recheck all state under one lock."""
        try:
            identifier(interaction_id)
            if type(evidence) is not dict or set(evidence) != MODALITIES:
                raise Denied("incomplete-evidence-set")
            evidence = dict(evidence)
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT document, profile FROM interactions WHERE id=?", (interaction_id,)
                ).fetchone()
                if row is None:
                    raise Denied("unknown-interaction")
                encoded_set, encoded_profile = row
                if connection.execute(
                    "SELECT 1 FROM cancelled_interactions WHERE id=?", (interaction_id,)
                ).fetchone():
                    raise Denied("interaction-cancelled")
                self._require_current_context(connection, interaction_id)
                self._require_current_slots(connection, interaction_id)
                profile = self._profile(connection, action)
            if encoded_profile != canonical(profile.document):
                raise Denied("profile-or-action-mismatch")
            expected = unpack(encoded_set)
            permission = self._composition_grant(token)
            scope = permission["body"]
            if (
                scope["profile_digest"] != profile.digest
                or scope["request_digest"] != action.digest
                or scope["principal"] != action.document["principal"]
                or scope["policy_version"] != profile.document["policy_version"]
            ):
                raise Denied("composition-grant-scope")
            issuers, guarantees = [permission["issuer"]], {}
            now = integer(self.clock())
            for modality in sorted(MODALITIES):
                protected = verify(
                    evidence[modality], self.attesters.get(modality, {}), modality + "-evidence"
                )
                body = protected["body"]
                exact(body, ("challenge", "observation"))
                challenge = body["challenge"]
                validate_challenge(challenge, now=now, modality=modality)
                if canonical(challenge) != canonical(expected["challenges"][modality]):
                    raise Denied("challenge-set-mismatch")
                if modality == "sight":
                    from openast.protocol import appraise
                else:
                    from openatt.protocol import appraise
                supported = BASE | frozenset(appraise(body["observation"], challenge, action.document))
                if not REQUIRED[modality] <= supported:
                    raise Denied("unsupported-guarantee")
                if ASSUMPTIONS[modality] not in profile.document["permitted_assumptions"][modality]:
                    raise Denied("unaccepted-assumption")
                issuers.append(protected["issuer"])
                guarantees[modality] = sorted(supported)
        except Denied:
            raise
        except (ValueError, TypeError, KeyError) as error:
            raise Denied("invalid-composition-evidence") from error

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = integer(self.clock())
            if canonical(self._profile(connection, action).document) != encoded_profile:
                raise Denied("policy-changed-at-commit")
            row = connection.execute(
                "SELECT document, profile, consumed FROM interactions WHERE id=?", (interaction_id,)
            ).fetchone()
            if row is None or row[0] != encoded_set or row[1] != encoded_profile or row[2]:
                raise Denied("unknown-or-consumed-interaction")
            if connection.execute(
                "SELECT 1 FROM cancelled_interactions WHERE id=?", (interaction_id,)
            ).fetchone():
                raise Denied("interaction-cancelled")
            self._require_current_context(connection, interaction_id)
            self._require_current_slots(connection, interaction_id)
            if not scope["issued_at"] <= now < scope["expires_at"]:
                raise Denied("expired-at-commit")
            for challenge in expected["challenges"].values():
                if not challenge["issued_at"] <= now < challenge["expires_at"]:
                    raise Denied("expired-at-commit")
                row = connection.execute(
                    "SELECT document, consumed FROM challenges WHERE nonce=?", (challenge["nonce"],)
                ).fetchone()
                if row is None or row[0] != canonical(challenge) or row[1]:
                    raise Denied("unknown-or-consumed-challenge")
            for issuer in issuers:
                if connection.execute("SELECT 1 FROM revoked_issuers WHERE issuer=?", (issuer,)).fetchone():
                    raise Denied("issuer-revoked")
            if connection.execute("SELECT 1 FROM revoked_grants WHERE id=?", (scope["id"],)).fetchone():
                raise Denied("grant-inactive-or-consumed")
            row = connection.execute(
                "SELECT token_digest, revoked, consumed FROM grants WHERE id=?", (scope["id"],)
            ).fetchone()
            if row is None or row[0] != digest(unpack(token)) or row[1] or row[2]:
                raise Denied("grant-inactive-or-consumed")
            evidence_digest = digest({m: digest(unpack(evidence[m])) for m in sorted(MODALITIES)})
            receipt = {
                "v": 2,
                "result": "committed",
                "effect": "local-ledger-receipt",
                "committed_at": now,
                "request_digest": action.digest,
                "profile_digest": profile.digest,
                "policy_version": profile.document["policy_version"],
                "evidence_digest": evidence_digest,
                "guarantees": guarantees,
                "authorization": "delegated-permission",
                "assumptions": {m: [ASSUMPTIONS[m]] for m in sorted(MODALITIES)},
            }
            connection.execute(
                "INSERT INTO effects VALUES (?, ?, ?, ?, ?, ?)",
                (interaction_id, action.digest, evidence_digest, scope["id"], now, canonical(receipt)),
            )
            for challenge in expected["challenges"].values():
                connection.execute("UPDATE challenges SET consumed=1 WHERE nonce=?", (challenge["nonce"],))
            connection.execute("UPDATE grants SET consumed=1 WHERE id=?", (scope["id"],))
            connection.execute("UPDATE interactions SET consumed=1 WHERE id=?", (interaction_id,))
            connection.commit()
            return receipt
