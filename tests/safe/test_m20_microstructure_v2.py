from datetime import (
    datetime,
    timedelta,
    timezone,
)

import pytest

from predictions.services.model_arena.odds_microstructure_v2 import (
    build_1x2_consensus,
    build_movement_row,
    build_snapshot_row,
)


def raw_odds():
    return {
        "response": [
            {
                "bookmakers": [
                    {
                        "id": 1,
                        "name": "Book A",
                        "bets": [
                            {
                                "id": 1,
                                "name": "Match Winner",
                                "values": [
                                    {
                                        "value": "Home",
                                        "odd": "2.00",
                                    },
                                    {
                                        "value": "Draw",
                                        "odd": "4.00",
                                    },
                                    {
                                        "value": "Away",
                                        "odd": "4.00",
                                    },
                                ],
                            }
                        ],
                    },
                    {
                        "id": 2,
                        "name": "Book B",
                        "bets": [
                            {
                                "id": 1,
                                "name": "Match Winner",
                                "values": [
                                    {
                                        "value": "Home",
                                        "odd": "1.90",
                                    },
                                    {
                                        "value": "Draw",
                                        "odd": "4.20",
                                    },
                                    {
                                        "value": "Away",
                                        "odd": "4.50",
                                    },
                                ],
                            }
                        ],
                    },
                ]
            }
        ]
    }


def test_consensus_is_coherent_and_no_vig():
    result = build_1x2_consensus(
        raw_odds()
    )

    assert result is not None
    assert result["bookmaker_count"] == 2
    assert result["favorite"] == "HOME"

    probabilities = result[
        "probability"
    ]

    assert sum(
        probabilities.values()
    ) == pytest.approx(
        1.0
    )

    assert probabilities[
        "HOME"
    ] > probabilities[
        "DRAW"
    ]

    assert probabilities[
        "HOME"
    ] > probabilities[
        "AWAY"
    ]


def test_incomplete_bookmaker_is_ignored():
    raw = raw_odds()

    raw["response"][0][
        "bookmakers"
    ].append({
        "id": 3,
        "name": "Incomplete",
        "bets": [
            {
                "id": 1,
                "name": "Match Winner",
                "values": [
                    {
                        "value": "Home",
                        "odd": "2.0",
                    }
                ],
            }
        ],
    })

    result = build_1x2_consensus(
        raw
    )

    assert result[
        "bookmaker_count"
    ] == 2


def test_snapshot_timing_is_frozen():
    kickoff = datetime(
        2026,
        9,
        22,
        18,
        0,
        tzinfo=timezone.utc,
    )

    captured = (
        kickoff
        - timedelta(
            hours=6.25
        )
    )

    row = build_snapshot_row({
        "id": 10,
        "match_id": 20,
        "fixture_id": 30,
        "snapshot_label":
            "M20_T6",
        "kickoff":
            kickoff,
        "captured_at":
            captured,
        "source_updated_at":
            captured,
        "available":
            True,
        "raw_data":
            raw_odds(),
    })

    assert row[
        "hours_to_kickoff"
    ] == pytest.approx(
        6.25
    )

    assert row[
        "timing_error_minutes"
    ] == pytest.approx(
        15.0
    )

    assert row[
        "market_complete"
    ]


def test_movement_uses_probability_distance():
    early = {
        "match_id": 1,
        "fixture_id": 2,
        "snapshot_label":
            "M20_T24",
        "captured_at":
            "early",
        "market_complete":
            True,
        "market": {
            "bookmaker_count": 10,
            "median_overround": .05,
            "dispersion_pp": 2.0,
            "favorite": "HOME",
            "probability": {
                "HOME": .50,
                "DRAW": .25,
                "AWAY": .25,
            },
        },
    }

    late = {
        "match_id": 1,
        "fixture_id": 2,
        "snapshot_label":
            "M20_T6",
        "captured_at":
            "late",
        "market_complete":
            True,
        "market": {
            "bookmaker_count": 12,
            "median_overround": .04,
            "dispersion_pp": 1.5,
            "favorite": "AWAY",
            "probability": {
                "HOME": .40,
                "DRAW": .25,
                "AWAY": .35,
            },
        },
    }

    result = build_movement_row(
        early,
        late,
    )

    assert result[
        "movement_pp"
    ] == pytest.approx(
        10.0
    )

    assert result[
        "delta_probability_pp"
    ]["HOME"] == pytest.approx(
        -10.0
    )

    assert result[
        "delta_probability_pp"
    ]["AWAY"] == pytest.approx(
        10.0
    )

    assert result[
        "favorite_flip"
    ]
