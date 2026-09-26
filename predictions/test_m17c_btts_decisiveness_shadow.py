from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    auc_binary,
    checkpoint_prefix,
    evaluate_rows,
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
