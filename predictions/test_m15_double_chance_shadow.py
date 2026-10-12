from predictions.services.model_arena.m15_double_chance_shadow import (
    PRIMARY_MIN,
    extract_double_chance,
)


def _raw():
    return {
        "response": [{
            "bookmakers": [
                {
                    "id": 1,
                    "bets": [
                        {
                            "name": "Match Winner",
                            "values": [
                                {"value": "Home", "odd": "2.00"},
                                {"value": "Draw", "odd": "3.50"},
                                {"value": "Away", "odd": "4.00"},
                            ],
                        },
                        {
                            "name": "Double Chance",
                            "values": [
                                {"value": "Home/Draw", "odd": "1.40"},
                                {"value": "Home/Away", "odd": "1.30"},
                                {"value": "Draw/Away", "odd": "1.80"},
                            ],
                        },
                    ],
                },
                {
                    "id": 2,
                    "bets": [
                        {
                            "name": "Match Winner",
                            "values": [
                                {"value": "Home", "odd": "2.10"},
                                {"value": "Draw", "odd": "3.40"},
                                {"value": "Away", "odd": "3.90"},
                            ],
                        },
                        {
                            "name": "Double Chance",
                            "values": [
                                {"value": "Home/Draw", "odd": "1.42"},
                                {"value": "Home/Away", "odd": "1.32"},
                                {"value": "Draw/Away", "odd": "1.84"},
                            ],
                        },
                    ],
                },
            ]
        }]
    }


def test_hard_minimum_is_140():
    assert PRIMARY_MIN == 1.40


def test_extract_double_chance():
    result = extract_double_chance(
        _raw()
    )

    assert result is not None
    assert set(result["1x2"]) == {
        "H", "D", "A"
    }
    assert set(result["dc"]) == {
        "1X", "12", "X2"
    }

    assert (
        result["dc"]["1X"]["median_odds"]
        == 1.41
    )

    assert (
        result["dc"]["X2"]["median_odds"]
        == 1.82
    )


def test_fair_dc_identity():
    result = extract_double_chance(
        _raw()
    )

    total = (
        result["p_home"]
        + result["p_draw"]
        + result["p_away"]
    )

    assert abs(total - 1.0) < 1e-12

    assert abs(
        result["dc"]["1X"]["market_probability"]
        - (
            result["p_home"]
            + result["p_draw"]
        )
    ) < 1e-12


def test_missing_match_winner_rejected():
    raw = _raw()

    raw["response"][0]["bookmakers"][0]["bets"] = [
        raw["response"][0]["bookmakers"][0]["bets"][1]
    ]

    raw["response"][0]["bookmakers"][1]["bets"] = [
        raw["response"][0]["bookmakers"][1]["bets"][1]
    ]

    assert extract_double_chance(raw) is None
