from predictions.services.model_arena.cross_market_portfolio_v2 import (
    ARMS,
    score,
    score_ev,
)


def row(market):
    base = {
        "market": market,
        "frozen_odds": 1.50,
        "market_probability": 0.60,
        "m10r_probability": None,
        "m13u_probability": None,
        "m15_probability": None,
    }

    if market == "1X2":
        base["m10r_probability"] = 0.70

    elif market == "BTTS":
        base["m13u_probability"] = 0.65

    elif market == "DOUBLE_CHANCE":
        base["market_probability"] = 0.68
        base["m15_probability"] = 0.66

    return base


def test_arms():
    assert ARMS == (
        "A_BASE",
        "B_DC_MARKET",
        "C_DC_M15",
    )


def test_base_rejects_dc():
    assert (
        score(
            row("DOUBLE_CHANCE"),
            "A_BASE",
        )
        is None
    )


def test_market_arm_uses_market_dc():
    assert (
        score(
            row("DOUBLE_CHANCE"),
            "B_DC_MARKET",
        )
        == 0.68
    )


def test_m15_arm_uses_m15_dc():
    assert (
        score(
            row("DOUBLE_CHANCE"),
            "C_DC_M15",
        )
        == 0.66
    )


def test_existing_markets_same_across_arms():
    for arm in ARMS:
        assert (
            score(
                row("1X2"),
                arm,
            )
            == 0.70
        )

        assert (
            score(
                row("BTTS"),
                arm,
            )
            == 0.65
        )


def test_arm_specific_ev():
    dc = row(
        "DOUBLE_CHANCE"
    )

    assert abs(
        score_ev(
            dc,
            "B_DC_MARKET",
        )
        - 0.02
    ) < 1e-12

    assert abs(
        score_ev(
            dc,
            "C_DC_M15",
        )
        - (-0.01)
    ) < 1e-12
