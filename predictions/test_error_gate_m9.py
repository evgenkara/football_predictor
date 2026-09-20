"""Critical M9 decision and feature invariants."""

import numpy as np
import pytest

from predictions.services.model_arena.error_gate_m9 import (
    FEATURES, choose_decisions, feature_vector,
)


def candidate(outcome, odds=2.0, match_id=1):
    key = "HDA"[outcome]
    return dict(match_id=match_id, kickoff="2026-09-15T12:00:00+00:00",
                outcome=outcome, outcome_key=key, odds=odds, hit=outcome == 0,
                market_probability=.4, market_rank=1, is_market_favorite=True,
                m2b_probability=.4, m3b_probability=.42, m4_probability=.38,
                m5_probability=.45, m6_probability=.35, fp3_avg_probability=.4,
                rich_avg_probability=.4, all5_avg_probability=.4,
                hours_to_kickoff=2.0)


def test_one_decision_tie_break_and_ambiguity():
    rows = [candidate(2), candidate(1), candidate(0)]
    decisions = choose_decisions(rows, [.5, .5, .5])
    assert len(decisions) == 1
    assert decisions[0]["outcome_key"] == "H"
    assert decisions[0]["candidate_count"] == 3
    assert decisions[0]["ev_gap_best_second"] == 0
    assert decisions[0]["error_target"] == 0
    assert len(feature_vector(decisions[0])) == len(FEATURES)


def test_single_candidate_runner_up_rule():
    decision = choose_decisions([candidate(1)], [.6])[0]
    assert decision["second_best_ev"] == 0
    assert decision["ev_gap_best_second"] == pytest.approx(.2)
    assert decision["second_best_probability"] == 0
    assert decision["probability_gap_best_second"] == .6
    assert decision["error_target"] == 1


def test_feature_vector_rejects_nonfinite():
    decision = choose_decisions([candidate(0)], [.5])[0]
    decision["m5_probability"] = np.nan
    with pytest.raises(ValueError, match="Non-finite"):
        feature_vector(decision)
