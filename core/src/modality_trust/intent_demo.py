"""Synthetic pickup authority fixture; no modality evidence or order release."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .crypto import Signer
from .gateway import Denied
from .intent_authority import LocalReferenceProvider, collect_order_action, issue_local_intent


def run_demo() -> dict:
    issuer = Signer.generate("fixture-owner")
    action = collect_order_action("fixture-agent", "42")
    with TemporaryDirectory() as directory:
        provider = LocalReferenceProvider(
            str(Path(directory) / "authority.sqlite3"),
            audience="fixture-store",
            issuers={issuer.issuer: issuer.public_key},
            clock=lambda: 1000,
        )
        token = issue_local_intent(issuer, action, "fixture-store", now=1000)
        verified = provider.verify_authority(token, action)

        def rejected(candidate):
            try:
                provider.verify_authority(token, candidate)
            except Denied as error:
                return str(error)
            raise AssertionError("unexpected allow")

        wrong_order = rejected(collect_order_action("fixture-agent", "43"))
        provider.revoke_intent(verified.issuer, verified.intent_id)
        revoked = rejected(action)
        return {
            "provider": verified.provider,
            "authorized_action": verified.action.document,
            "wrong_order": wrong_order,
            "revoked": revoked,
            "effect_executed": False,
        }


if __name__ == "__main__":
    print(json.dumps(run_demo(), indent=2, sort_keys=True))
