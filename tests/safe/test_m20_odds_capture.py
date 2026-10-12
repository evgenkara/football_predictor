from data_collector.api_football.m20_horizons import (
    HORIZON_LABELS,
    horizon_for_hours,
)


def test_m20_horizon_labels_are_distinct():
    assert HORIZON_LABELS == (
        "M20_T1",
        "M20_T6",
        "M20_T24",
    )

    assert len(
        HORIZON_LABELS
    ) == len(
        set(
            HORIZON_LABELS
        )
    )


def test_t1_window():
    assert (
        horizon_for_hours(
            0.49
        )
        is None
    )

    assert (
        horizon_for_hours(
            0.50
        ).label
        == "M20_T1"
    )

    assert (
        horizon_for_hours(
            1.00
        ).label
        == "M20_T1"
    )

    assert (
        horizon_for_hours(
            1.50
        ).label
        == "M20_T1"
    )

    assert (
        horizon_for_hours(
            1.51
        )
        is None
    )


def test_t6_window():
    assert (
        horizon_for_hours(
            4.99
        )
        is None
    )

    assert (
        horizon_for_hours(
            5.00
        ).label
        == "M20_T6"
    )

    assert (
        horizon_for_hours(
            6.00
        ).label
        == "M20_T6"
    )

    assert (
        horizon_for_hours(
            7.00
        ).label
        == "M20_T6"
    )

    assert (
        horizon_for_hours(
            7.01
        )
        is None
    )


def test_t24_window():
    assert (
        horizon_for_hours(
            21.99
        )
        is None
    )

    assert (
        horizon_for_hours(
            22.00
        ).label
        == "M20_T24"
    )

    assert (
        horizon_for_hours(
            24.00
        ).label
        == "M20_T24"
    )

    assert (
        horizon_for_hours(
            26.00
        ).label
        == "M20_T24"
    )

    assert (
        horizon_for_hours(
            26.01
        )
        is None
    )


def test_windows_do_not_overlap():
    samples = [
        index / 100.0
        for index in range(
            0,
            3001,
        )
    ]

    for hours in samples:
        horizon = (
            horizon_for_hours(
                hours
            )
        )

        if horizon is None:
            continue

        assert horizon.label in (
            HORIZON_LABELS
        )
