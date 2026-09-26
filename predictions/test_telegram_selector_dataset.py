from predictions.services.telegram_selector_dataset import (
    confidence_bucket,
    failure_type,
    feature_state,
    flat_profit,
    odds_bucket,
    split_feature_state,
)


def test_confidence_buckets():
    assert confidence_bucket(
        0.49
    ) == "<0.50"

    assert confidence_bucket(
        0.65
    ) == "0.65–<0.70"

    assert confidence_bucket(
        0.7449
    ) == "0.70–<0.745"

    assert confidence_bucket(
        0.745
    ) == "0.745–<0.80"

    assert confidence_bucket(
        0.80
    ) == ">=0.80"


def test_odds_buckets():
    assert odds_bucket(
        None
    ) == "MISSING"

    assert odds_bucket(
        1.39
    ) == "<1.40"

    assert odds_bucket(
        1.40
    ) == "1.40–<1.60"

    assert odds_bucket(
        1.60
    ) == "1.60–<1.80"

    assert odds_bucket(
        1.80
    ) == "1.80–<2.00"

    assert odds_bucket(
        2.0
    ) == ">=2.00"


def test_failure_taxonomy():
    assert failure_type(
        "H",
        "H",
        True,
    ) == "WIN"

    assert failure_type(
        "H",
        "D",
        False,
    ) == "DRAW_LOSS"

    assert failure_type(
        "H",
        "A",
        False,
    ) == "OPPOSITE_LOSS"

    assert failure_type(
        "D",
        "H",
        False,
    ) == "OTHER_LOSS"

    assert failure_type(
        "H",
        None,
        None,
    ) is None


def test_flat_profit():
    assert abs(
        flat_profit(
            True,
            1.50,
        )
        - 0.50
    ) < 1e-12

    assert flat_profit(
        False,
        1.50,
    ) == -1.0

    assert flat_profit(
        True,
        None,
    ) is None


def test_feature_state_at_send():
    candidate = {
        "candidate_created_at": (
            "2026-09-26T10:00:00+00:00"
        ),
        "signal": 0.25,
    }

    state = feature_state(
        candidate,
        "2026-09-26T11:00:00+00:00",
        (
            "signal",
        ),
    )

    assert (
        state[
            "status"
        ]
        == "AT_SEND"
    )

    at_send, after_send = (
        split_feature_state(
            state
        )
    )

    assert at_send == {
        "signal": 0.25,
    }

    assert after_send is None


def test_feature_state_after_send_is_separated():
    candidate = {
        "candidate_created_at": (
            "2026-09-26T12:00:00+00:00"
        ),
        "signal": 0.25,
    }

    state = feature_state(
        candidate,
        "2026-09-26T11:00:00+00:00",
        (
            "signal",
        ),
    )

    assert (
        state[
            "status"
        ]
        == "POST_SEND_RESEARCH_ONLY"
    )

    at_send, after_send = (
        split_feature_state(
            state
        )
    )

    assert at_send is None

    assert after_send == {
        "signal": 0.25,
    }
