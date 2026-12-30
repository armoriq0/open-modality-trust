"""Execute both acquisition strategies against the real local verifier."""

import pytest

from modality_trust.reacquisition_demo import SLOTS, TRACES, run_case, run_trace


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


@pytest.mark.parametrize(
    ("name", "full_counts", "selective_counts", "probes"),
    [
        ("repeated-sight", (2, 2), (1, 1), 6),
        ("alternating", (3, 3), (2, 1), 6),
        ("shared-before-checkpoint", (2, 2), (1, 2), 5),
    ],
)
def test_longitudinal_acquisition_counts(name, full_counts, selective_counts, probes):
    full = run_trace(TRACES[name], "full")
    selective = run_trace(TRACES[name], "selective")
    for result, expected in ((full, full_counts), (selective, selective_counts)):
        assert result["reacquisitions"] == dict(zip(SLOTS, expected, strict=True))
        assert result["stale_probes"] == probes
        assert result["deadline"] == 1030
        assert result["receipts"] == 1
        assert result["replay_denied"] is True


def test_notifications_coalesce_until_checkpoint():
    trace = ((("sight",), ("sight",), ("sight",)), (), (("sight",),))
    result = run_trace(trace, "selective")
    assert result["checkpoint_reacquisitions"] == [
        {"sight": 1, "tactile": 0},
        {"sight": 0, "tactile": 0},
        {"sight": 1, "tactile": 0},
    ]
    assert result["retained"] == ["tactile"]
    assert result["stale_probes"] == 6
    assert result["receipts"] == 1


@pytest.mark.parametrize("trace", [(((),),), ((("voice",),),), ((("sight",),) * 30,)])
def test_unsupported_trace_rejected(trace):
    with pytest.raises(ValueError, match="unsupported experiment trace"):
        run_trace(trace, "selective")
