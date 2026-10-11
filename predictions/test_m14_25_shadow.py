import json

from predictions.services.model_arena.m14_25_shadow import (
    LINE,
    extract_ou25,
    local_date,
    one_per_match,
)


def _raw():
    return {
        "response": [
            {
                "bookmakers": [
                    {
                        "id": 1,
                        "name": "Book A",
                        "bets": [
                            {
                                "name": "Goals Over/Under",
                                "values": [
                                    {
                                        "value": "Over 2.5",
                                        "odd": "1.90",
                                    },
                                    {
                                        "value": "Under 2.5",
                                        "odd": "1.95",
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
                                "name": "Goals Over/Under",
                                "values": [
                                    {
                                        "value": "Over 2.5",
                                        "odd": "2.00",
                                    },
                                    {
                                        "value": "Under 2.5",
                                        "odd": "1.85",
                                    },
                                ],
                            }
                        ],
                    },
                ]
            }
        ]
    }


def test_line_is_25():
    assert LINE == 2.5


def test_extract_complete_ou25():
    result = extract_ou25(
        _raw()
    )

    assert result is not None

    assert (
        result[
            "OVER"
        ][
            "bookmaker_count"
        ]
        == 2
    )

    assert (
        result[
            "UNDER"
        ][
            "bookmaker_count"
        ]
        == 2
    )

    assert abs(
        result[
            "OVER"
        ][
            "median_odds"
        ]
        - 1.95
    ) < 1e-12

    assert abs(
        result[
            "UNDER"
        ][
            "median_odds"
        ]
        - 1.90
    ) < 1e-12


def test_market_probabilities_sum_one():
    result = extract_ou25(
        _raw()
    )

    assert abs(
        result[
            "market_probability_over"
        ]
        + result[
            "market_probability_under"
        ]
        - 1.0
    ) < 1e-12


def test_incomplete_market_excluded():
    raw = _raw()

    raw[
        "response"
    ][0][
        "bookmakers"
    ][0][
        "bets"
    ][0][
        "values"
    ] = [
        {
            "value": "Over 2.5",
            "odd": "1.90",
        }
    ]

    raw[
        "response"
    ][0][
        "bookmakers"
    ] = raw[
        "response"
    ][0][
        "bookmakers"
    ][:1]

    assert extract_ou25(
        raw
    ) is None


def test_team_total_not_mixed():
    raw = {
        "bookmakers": [
            {
                "id": 1,
                "bets": [
                    {
                        "name": "Home Team Total Goals",
                        "values": [
                            {
                                "value": "Over 2.5",
                                "odd": "2.0",
                            },
                            {
                                "value": "Under 2.5",
                                "odd": "1.8",
                            },
                        ],
                    }
                ],
            }
        ]
    }

    assert extract_ou25(
        raw
    ) is None


def test_one_per_match_uses_highest_probability():
    rows = [
        {
            "match_id": 1,
            "outcome": "OVER",
            "m14_probability": 0.66,
            "m14_ev": 0.01,
        },
        {
            "match_id": 1,
            "outcome": "UNDER",
            "m14_probability": 0.70,
            "m14_ev": 0.00,
        },
    ]

    selected = one_per_match(
        rows,
        "m14_probability",
    )

    assert len(selected) == 1
    assert (
        selected[0][
            "outcome"
        ]
        == "UNDER"
    )


def test_probability_tie_uses_ev():
    rows = [
        {
            "match_id": 1,
            "outcome": "OVER",
            "m14_probability": 0.65,
            "m14_ev": 0.05,
        },
        {
            "match_id": 1,
            "outcome": "UNDER",
            "m14_probability": 0.65,
            "m14_ev": 0.02,
        },
    ]

    selected = one_per_match(
        rows,
        "m14_probability",
    )

    assert (
        selected[0][
            "outcome"
        ]
        == "OVER"
    )


def test_json_string_payload_supported():
    result = extract_ou25(
        json.dumps(
            _raw()
        )
    )

    assert result is not None
