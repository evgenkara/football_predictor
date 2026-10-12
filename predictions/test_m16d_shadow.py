from datetime import datetime
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from django.core.management.base import (
    CommandError,
)

from predictions.services.model_arena.goal_distribution_m16d import (
    M16D_FEATURES,
    TARGET_LINES,
    build_distribution_features,
    joint_market_lambda,
    poisson_over,
)

from predictions.services.model_arena.m16d_shadow import (
    CHECKPOINTS,
    EXPERIMENT,
    TRAINING_CUTOFF,
    _market_probability_keys,
    checked_candidates,
    checkpoint,
    settle_rows,
)


FREEZE = (
    "2026-09-25T00:00:00+00:00"
)

SCORING = (
    "2026-09-25T01:00:00+00:00"
)

KICKOFF = (
    "2026-09-25T12:00:00+00:00"
)

DIGEST = "freeze-test"


def candidate(
    *,
    match_id=1,
):
    seed_lambda = 2.45

    market_probabilities = {
        line: poisson_over(
            seed_lambda,
            line,
        )
        for line in TARGET_LINES
    }

    market_lambda = (
        joint_market_lambda(
            market_probabilities
        )
    )

    lh = 1.25
    la = 1.15

    features = (
        build_distribution_features(
            market_probabilities=(
                market_probabilities
            ),
            market_lambda=(
                market_lambda
            ),
            m2b_lambda_home=lh,
            m2b_lambda_away=la,
        )
    )

    m2b_lambda = (
        lh + la
    )

    m16d_lambda = 2.50

    row = {
        "schema_version": 1,
        "experiment": EXPERIMENT,
        "m16d_freeze_sha256": (
            DIGEST
        ),
        "frozen_at": FREEZE,
        "candidate_created_at": (
            SCORING
        ),
        "scoring_time": SCORING,
        "match_id": match_id,
        "kickoff": KICKOFF,
        "snapshot_id": 10,
        # A pre-freeze snapshot is allowed;
        # prediction itself is still created after freeze.
        "captured_at": (
            "2026-09-24T23:00:00+00:00"
        ),
        "source_updated_at": (
            "2026-09-24T23:00:00+00:00"
        ),
        "hours_to_kickoff": 11.0,
        "market_lambda": (
            market_lambda
        ),
        "m2b_lambda_home": lh,
        "m2b_lambda_away": la,
        "m16d_lambda": (
            m16d_lambda
        ),
        **features,
    }

    for line in TARGET_LINES:
        keys = (
            _market_probability_keys(
                line
            )
        )

        market_over = (
            market_probabilities[
                line
            ]
        )

        market_under = (
            1.0
            - market_over
        )

        # Fair odds are sufficient for a
        # deterministic no-vig test fixture.
        row[
            keys[
                "odds_over"
            ]
        ] = (
            1.0
            / market_over
        )

        row[
            keys[
                "odds_under"
            ]
        ] = (
            1.0
            / market_under
        )

        row[
            keys[
                "bookmakers"
            ]
        ] = 8

        row[
            keys[
                "market_over"
            ]
        ] = market_over

        row[
            keys[
                "market_under"
            ]
        ] = market_under

        for prefix, lam in (
            (
                "joint",
                market_lambda,
            ),
            (
                "m2b",
                m2b_lambda,
            ),
            (
                "m16d",
                m16d_lambda,
            ),
        ):
            over = poisson_over(
                lam,
                line,
            )

            row[
                keys[
                    f"{prefix}_over"
                ]
            ] = over

            row[
                keys[
                    f"{prefix}_under"
                ]
            ] = (
                1.0 - over
            )

    return row


def test_shadow_contract():
    assert (
        EXPERIMENT
        == "m16d_goal_distribution_shadow_v1"
    )

    assert (
        TRAINING_CUTOFF
        == "2026-09-15T00:00:00+00:00"
    )

    assert CHECKPOINTS == (
        100,
        250,
        500,
    )


def test_temporal_guard_and_prefreeze_snapshot():
    row = candidate()

    assert checked_candidates(
        [row],
        DIGEST,
        FREEZE,
    ) == {1}

    assert (
        datetime.fromisoformat(
            row["captured_at"]
        )
        < datetime.fromisoformat(
            row["frozen_at"]
        )
        < datetime.fromisoformat(
            row["scoring_time"]
        )
        < datetime.fromisoformat(
            row["kickoff"]
        )
    )


def test_duplicate_and_wrong_freeze_rejected():
    row = candidate()

    with pytest.raises(
        CommandError,
        match="Duplicate",
    ):
        checked_candidates(
            [
                row,
                row,
            ],
            DIGEST,
            FREEZE,
        )

    with pytest.raises(
        CommandError,
        match="Wrong-freeze",
    ):
        checked_candidates(
            [row],
            "wrong",
            FREEZE,
        )


def test_started_or_prefreeze_scoring_rejected():
    row = candidate()

    bad = dict(row)

    bad[
        "scoring_time"
    ] = FREEZE

    bad[
        "candidate_created_at"
    ] = FREEZE

    with pytest.raises(
        CommandError,
        match="temporal",
    ):
        checked_candidates(
            [bad],
            DIGEST,
            FREEZE,
        )

    bad = dict(row)

    bad[
        "kickoff"
    ] = SCORING

    with pytest.raises(
        CommandError,
        match="temporal",
    ):
        checked_candidates(
            [bad],
            DIGEST,
            FREEZE,
        )


def test_candidate_side_and_cross_line_coherence():
    row = candidate()

    checked_candidates(
        [row],
        DIGEST,
        FREEZE,
    )

    for prefix in (
        "joint",
        "m2b",
        "m16d",
    ):
        over = []

        for line in TARGET_LINES:
            keys = (
                _market_probability_keys(
                    line
                )
            )

            p_over = row[
                keys[
                    f"{prefix}_over"
                ]
            ]

            p_under = row[
                keys[
                    f"{prefix}_under"
                ]
            ]

            assert (
                p_over
                + p_under
            ) == pytest.approx(
                1.0
            )

            over.append(
                p_over
            )

        assert (
            over[0]
            >= over[1]
            >= over[2]
        )


def test_settlement_pending_and_dedupe():
    row = candidate()

    match = SimpleNamespace(
        start_timestamp=(
            datetime.fromisoformat(
                KICKOFF
            )
        ),
        home_score=2,
        away_score=1,
    )

    settled, reasons = (
        settle_rows(
            [row],
            [],
            {
                1: match,
            },
            datetime.fromisoformat(
                "2026-09-25T15:00:00+00:00"
            ),
            DIGEST,
        )
    )

    assert len(
        settled
    ) == 1

    assert (
        settled[0][
            "total_goals"
        ]
        == 3
    )

    assert (
        settled[0][
            "over_15_hit"
        ]
        == 1
    )

    assert (
        settled[0][
            "over_25_hit"
        ]
        == 1
    )

    assert (
        settled[0][
            "over_35_hit"
        ]
        == 0
    )

    repeated, _ = settle_rows(
        [row],
        settled,
        {
            1: match,
        },
        datetime.fromisoformat(
            "2026-09-25T16:00:00+00:00"
        ),
        DIGEST,
    )

    assert repeated == []

    pending, reasons = settle_rows(
        [row],
        [],
        {},
        datetime.fromisoformat(
            "2026-09-25T15:00:00+00:00"
        ),
        DIGEST,
    )

    assert pending == []

    assert (
        reasons["pending"]
        == 1
    )


def test_checkpoint_contract():
    assert (
        checkpoint(0)[
            "status"
        ]
        == "INSUFFICIENT_PROSPECTIVE_SAMPLE"
    )

    assert (
        checkpoint(99)[
            "next"
        ]
        == 100
    )

    assert (
        checkpoint(100)[
            "next"
        ]
        == 250
    )

    assert (
        checkpoint(500)[
            "next"
        ]
        is None
    )


def test_feature_contract_remains_five_frozen_features():
    row = candidate()

    assert all(
        name in row
        for name in M16D_FEATURES
    )

    assert len(
        M16D_FEATURES
    ) == 5
