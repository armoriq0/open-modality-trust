"""Execute both acquisition strategies against the real local verifier."""

import pytest

from modality_trust.reacquisition_demo import SLOTS, run_case


@pytest.mark.parametrize(
    ("affected", "expected"),
    [((), (0, 0)), (("sight",), (1, 0)), (("tactile",), (0, 1)), (SLOTS, (1, 1))],
)
def test_real_acquisition_counts_and_receipts(affected, expected):
    full = run_case(affected, "full")
    selective = run_case(affected, "selective")
    assert full["reacquisitions"] == dict.fromkeys(SLOTS, int(bool(affected)))
    assert selective["reacquisitions"] == dict(zip(SLOTS, expected, strict=True))
    assert selective["retained"] == [slot for slot in SLOTS if slot not in affected]
    for result in (full, selective):
        assert result["receipts"] == 1
        assert result["stale_pair_denied"] == bool(affected)
        assert result["replay_denied"] is True
