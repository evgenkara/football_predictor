from predictions.services.model_arena.m17d_goal_market_router_shadow import (
    checkpoint_result,
    derive_market_profile,
    evaluate_settlements,
    route_market_profile,
)


def raw_profile(
    *,
    t_o25,
    t_u25,
    tm_o25,
    tm_u25,
    b_yes,
    b_no,
    bm_yes,
    bm_no,
    t_o15=0.80,
    t_u15=0.20,
    tm_o15=0.78,
    tm_u15=0.22,
):
    return {
        "totals_model_over_15": t_o15,
        "totals_model_under_15": t_u15,
        "totals_model_over_25": t_o25,
        "totals_model_under_25": t_u25,
        "totals_market_over_15": tm_o15,
        "totals_market_under_15": tm_u15,
        "totals_market_over_25": tm_o25,
        "totals_market_under_25": tm_u25,
        "btts_model_yes": b_yes,
        "btts_model_no": b_no,
        "btts_market_yes": bm_yes,
        "btts_market_no": bm_no,
    }


def test_totals_strict_pareto():
    profile = derive_market_profile(
        raw_profile(
            t_o25=0.65,
            t_u25=0.35,
            tm_o25=0.62,
            tm_u25=0.38,
            b_yes=0.55,
            b_no=0.45,
            bm_yes=0.60,
            bm_no=0.40,
        )
    )

    assert route_market_profile(
        profile
    ) == (
        "TOTALS",
        "STRICT_PARETO_TOTALS",
    )


def test_btts_strict_pareto():
    profile = derive_market_profile(
        raw_profile(
            t_o25=0.55,
            t_u25=0.45,
            tm_o25=0.54,
            tm_u25=0.46,
            b_yes=0.65,
            b_no=0.35,
            bm_yes=0.65,
            bm_no=0.35,
        )
    )

    assert route_market_profile(
        profile
    ) == (
        "BTTS",
        "STRICT_PARETO_BTTS",
    )


def test_ambiguous_goes_no_pick():
    profile = derive_market_profile(
        raw_profile(
            t_o25=0.65,
            t_u25=0.35,
            tm_o25=0.55,
            tm_u25=0.45,
            b_yes=0.55,
            b_no=0.45,
            bm_yes=0.60,
            bm_no=0.40,
        )
    )

    assert route_market_profile(
        profile
    ) == (
        "NO_PICK",
        "AMBIGUOUS",
    )


def test_logical_violation_veto():
    profile = derive_market_profile(
        raw_profile(
            t_o25=0.65,
            t_u25=0.35,
            tm_o25=0.62,
            tm_u25=0.38,
            b_yes=0.85,
            b_no=0.15,
            bm_yes=0.60,
            bm_no=0.40,
            t_o15=0.80,
            t_u15=0.20,
        )
    )

    assert (
        profile[
            "model_logic_violation"
        ]
        > 0
    )

    assert route_market_profile(
        profile
    ) == (
        "NO_PICK",
        "LOGICAL_INTEGRITY_VETO",
    )


def test_router_metrics_wtl():
    rows = [
        {
            "route": "TOTALS",
            "chosen_hit": True,
            "alternative_hit": False,
            "totals_hit": True,
            "btts_hit": False,
            "selection_advantage": 1,
        },
        {
            "route": "BTTS",
            "chosen_hit": False,
            "alternative_hit": True,
            "totals_hit": True,
            "btts_hit": False,
            "selection_advantage": -1,
        },
        {
            "route": "TOTALS",
            "chosen_hit": True,
            "alternative_hit": True,
            "totals_hit": True,
            "btts_hit": True,
            "selection_advantage": 0,
        },
    ]

    metrics = (
        evaluate_settlements(
            rows
        )
    )

    assert metrics[
        "n"
    ] == 3

    assert metrics[
        "wins"
    ] == 1

    assert metrics[
        "ties"
    ] == 1

    assert metrics[
        "losses"
    ] == 1

    assert abs(
        metrics[
            "net_selection_advantage"
        ]
    ) < 1e-12


def test_checkpoint_counts_only_routed():
    candidates = [
        {
            "match_id": 1,
            "route": "NO_PICK",
            "candidate_created_at": "2026-09-26T10:00:00+00:00",
            "kickoff": "2026-09-26T12:00:00+00:00",
        },
        {
            "match_id": 2,
            "route": "TOTALS",
            "candidate_created_at": "2026-09-26T10:00:00+00:00",
            "kickoff": "2026-09-26T12:30:00+00:00",
        },
        {
            "match_id": 3,
            "route": "BTTS",
            "candidate_created_at": "2026-09-26T10:00:00+00:00",
            "kickoff": "2026-09-26T13:00:00+00:00",
        },
    ]

    settlements = {
        2: {
            "route": "TOTALS",
            "chosen_hit": True,
            "alternative_hit": False,
            "totals_hit": True,
            "btts_hit": False,
            "selection_advantage": 1,
        },
        3: {
            "route": "BTTS",
            "chosen_hit": True,
            "alternative_hit": True,
            "totals_hit": True,
            "btts_hit": True,
            "selection_advantage": 0,
        },
    }

    result = (
        checkpoint_result(
            candidates,
            settlements,
            2,
        )
    )

    assert result[
        "status"
    ] == "READY"

    assert result[
        "routed_candidates"
    ] == 2

    assert result[
        "settled_prefix"
    ] == 2
