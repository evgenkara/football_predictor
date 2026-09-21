"""Pure M20 odds horizon definitions.

No Django imports. Safe to use from unit tests and scheduling code.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class M20Horizon:
    label: str
    target_hours: float
    min_hours: float
    max_hours: float
    priority: int


HORIZONS = (
    M20Horizon(
        label="M20_T1",
        target_hours=1.0,
        min_hours=0.5,
        max_hours=1.5,
        priority=0,
    ),
    M20Horizon(
        label="M20_T6",
        target_hours=6.0,
        min_hours=5.0,
        max_hours=7.0,
        priority=1,
    ),
    M20Horizon(
        label="M20_T24",
        target_hours=24.0,
        min_hours=22.0,
        max_hours=26.0,
        priority=2,
    ),
)

HORIZON_LABELS = tuple(
    horizon.label
    for horizon in HORIZONS
)

MIN_HOURS = min(
    horizon.min_hours
    for horizon in HORIZONS
)

MAX_HOURS = max(
    horizon.max_hours
    for horizon in HORIZONS
)


def horizon_for_hours(
    hours_to_kickoff,
):
    hours = float(
        hours_to_kickoff
    )

    matches = [
        horizon
        for horizon in HORIZONS
        if (
            horizon.min_hours
            <= hours
            <= horizon.max_hours
        )
    ]

    if len(matches) > 1:
        raise RuntimeError(
            "Overlapping M20 horizon windows"
        )

    return (
        matches[0]
        if matches
        else None
    )


def actual_hours_to_kickoff(
    kickoff,
    captured_at,
):
    return (
        kickoff
        - captured_at
    ).total_seconds() / 3600.0
