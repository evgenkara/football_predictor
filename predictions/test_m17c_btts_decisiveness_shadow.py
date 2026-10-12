import pytest

from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    auc_binary,
    checkpoint_prefix,
    evaluate_rows,
    validate_settlement,
)


def test_auc_binary_perfect():
    assert auc_binary(
        [0.9, 0.8],
        [0.2, 0.1],
    ) == 1.0


def test_auc_binary_reverse():
    assert auc_binary(
        [0.1, 0.2],
        [0.8, 0.9],
    ) == 0.0


def test_evaluate_rows_primary():
    rows = []

    for match_id in range(
        1,
        21,
    ):
        loss = (
            match_id > 10
        )

        rows.append({
            "match_id": match_id,
            "decisiveness_deficit": (
                0.9
                if loss
                else 0.1
            ),
            "selected_market_probability": (
                0.50
                + match_id / 1000
            ),
            "abs_model_market_disagreement": (
                match_id / 1000
            ),
            "hit": (
                not loss
            ),
        })

    result = evaluate_rows(
        rows
    )

    assert result[
        "n"
    ] == 20

    assert result[
        "primary_auc"
    ] == 1.0


def test_checkpoint_requires_prefix_settled():
    candidates = [
        {
            "match_id": 1,
            "candidate_created_at": "2026-09-26T10:00:00+00:00",
            "kickoff": "2026-09-26T12:00:00+00:00",
        },
        {
            "match_id": 2,
            "candidate_created_at": "2026-09-26T10:00:00+00:00",
            "kickoff": "2026-09-26T13:00:00+00:00",
        },
    ]

    status, joined = checkpoint_prefix(
        candidates,
        [
            {
                "match_id": 2,
                "hit": True,
            },
        ],
        2,
    )

    assert status == "PENDING_SETTLEMENTS"
    assert joined == []



def test_validate_settlement_accepts_consistent_row():
    candidate = {
        "match_id": 10,
        "selected_side": "YES",
        "kickoff": "2026-09-26T12:00:00+00:00",
    }

    freeze = {
        "m13_freeze_sha256": "m13-freeze",
    }

    row = {
        "experiment": "m17c_btts_model_decisiveness_shadow_v1",
        "match_id": 10,
        "selected_side": "YES",
        "home_goals": 2,
        "away_goals": 1,
        "hit": True,
        "m13_freeze_sha256": "m13-freeze",
        "m17c_freeze_sha256": "m17c-freeze",
        "settled_at": "2026-09-26T15:00:00+00:00",
    }

    validate_settlement(
        row,
        candidate,
        freeze,
        "m17c-freeze",
    )


def test_validate_settlement_rejects_score_hit_mismatch():
    candidate = {
        "match_id": 10,
        "selected_side": "YES",
        "kickoff": "2026-09-26T12:00:00+00:00",
    }

    freeze = {
        "m13_freeze_sha256": "m13-freeze",
    }

    row = {
        "experiment": "m17c_btts_model_decisiveness_shadow_v1",
        "match_id": 10,
        "selected_side": "YES",
        "home_goals": 2,
        "away_goals": 1,
        "hit": False,
        "m13_freeze_sha256": "m13-freeze",
        "m17c_freeze_sha256": "m17c-freeze",
        "settled_at": "2026-09-26T15:00:00+00:00",
    }

    with pytest.raises(
        RuntimeError,
        match="score/hit mismatch",
    ):
        validate_settlement(
            row,
            candidate,
            freeze,
            "m17c-freeze",
        )


def test_validate_settlement_rejects_freeze_mismatch():
    candidate = {
        "match_id": 10,
        "selected_side": "NO",
        "kickoff": "2026-09-26T12:00:00+00:00",
    }

    freeze = {
        "m13_freeze_sha256": "m13-freeze",
    }

    row = {
        "experiment": "m17c_btts_model_decisiveness_shadow_v1",
        "match_id": 10,
        "selected_side": "NO",
        "home_goals": 2,
        "away_goals": 0,
        "hit": True,
        "m13_freeze_sha256": "wrong-m13-freeze",
        "m17c_freeze_sha256": "m17c-freeze",
        "settled_at": "2026-09-26T15:00:00+00:00",
    }

    with pytest.raises(
        RuntimeError,
        match="M13U freeze",
    ):
        validate_settlement(
            row,
            candidate,
            freeze,
            "m17c-freeze",
        )


def test_checkpoint_rejects_duplicate_settlement_match():
    candidates = [
        {
            "match_id": 1,
            "candidate_created_at": "2026-09-26T10:00:00+00:00",
            "kickoff": "2026-09-26T12:00:00+00:00",
        },
    ]

    settlements = [
        {
            "match_id": 1,
            "hit": True,
        },
        {
            "match_id": 1,
            "hit": False,
        },
    ]

    with pytest.raises(
        RuntimeError,
        match="duplicate M17C settlement",
    ):
        checkpoint_prefix(
            candidates,
            settlements,
            1,
        )
