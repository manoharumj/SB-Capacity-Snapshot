"""Engine settings that were decided against measured accuracy.

200d490 (2026-12-14): the "receive what you ship" floor biased every forecast
up (Dec 2026 projected 311,601 PE vs 275,061 actual, 11.7% high). Turning it
back on needs a new accuracy run, not a quiet edit.
"""
import backend.build_gastank_v2 as g


def test_steady_state_floor_off_for_established_merchants():
    assert g.STEADY_STATE_FOR_ALL_ESTABLISHED is False, (
        "Re-enabling the steady-state floor reverses 200d490. Re-score against "
        "actuals with run_accuracy_scoring before changing this test."
    )
