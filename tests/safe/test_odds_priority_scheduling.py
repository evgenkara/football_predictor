from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from data_collector.api_football.odds_scheduling import (
    ODDS_PRIORITY_HIGH_CONFIDENCE,
    ODDS_PRIORITY_NORMAL,
    ODDS_PRIORITY_STRONG,
    FairRequests,
    cooldown_hours,
    retry_due,
)


def test_normal_cooldown_preserves_existing_policy():
    assert cooldown_hours(7, 0) == 1
    assert cooldown_hours(10, 0) == 2
    assert cooldown_hours(14, 0) == 4
    assert cooldown_hours(24, 0) == 6
    assert cooldown_hours(24, 3) == 8


def test_strong_prediction_gets_shorter_midrange_retry():
    assert (
        cooldown_hours(
            14,
            4,
            priority=ODDS_PRIORITY_STRONG,
        )
        == 3
    )

    assert (
        cooldown_hours(
            24,
            4,
            priority=ODDS_PRIORITY_STRONG,
        )
        == 6
    )


def test_high_confidence_gets_shorter_long_range_retry():
    assert (
        cooldown_hours(
            24,
            6,
            priority=ODDS_PRIORITY_HIGH_CONFIDENCE,
        )
        == 4
    )


def test_retry_due_respects_priority():
    now = datetime(
        2026,
        9,
        17,
        12,
        tzinfo=timezone.utc,
    )

    kickoff = now + timedelta(hours=24)

    state = SimpleNamespace(
        last_attempt_at=(
            now - timedelta(hours=5)
        ),
        attempt_started_at=None,
        consecutive_empty=5,
        quarantined_at=None,
    )

    assert not retry_due(
        state,
        now,
        kickoff,
        priority=ODDS_PRIORITY_NORMAL,
    )

    assert retry_due(
        state,
        now,
        kickoff,
        priority=ODDS_PRIORITY_HIGH_CONFIDENCE,
    )


def _link(
    match_id,
    kickoff,
    external_id,
):
    return SimpleNamespace(
        match_id=match_id,
        external_id=external_id,
        pk=match_id,
        match=SimpleNamespace(
            start_timestamp=kickoff,
        ),
    )


def test_fair_requests_prioritizes_high_confidence():
    now = datetime(
        2026,
        9,
        17,
        12,
        tzinfo=timezone.utc,
    )

    ordinary = _link(
        1,
        now + timedelta(hours=12),
        "1001",
    )

    hc = _link(
        2,
        now + timedelta(hours=20),
        "1002",
    )

    scheduler = FairRequests(
        [ordinary, hc],
        retry_ids={1, 2},
        capacity=10,
        request_count=lambda: 0,
        priority_by_match={
            1: ODDS_PRIORITY_NORMAL,
            2: ODDS_PRIORITY_HIGH_CONFIDENCE,
        },
    )

    iterator = iter(scheduler)

    assert next(iterator).match_id == 2


def test_priority_retry_receives_half_cycle_budget():
    now = datetime(
        2026,
        9,
        17,
        12,
        tzinfo=timezone.utc,
    )

    links = [
        _link(
            1,
            now + timedelta(hours=12),
            "1001",
        ),
        _link(
            2,
            now + timedelta(hours=12),
            "1002",
        ),
    ]

    scheduler = FairRequests(
        links,
        retry_ids={2},
        capacity=150,
        request_count=lambda: 0,
        priority_by_match={
            2: ODDS_PRIORITY_HIGH_CONFIDENCE,
        },
    )

    assert scheduler.budgets[True] == 75
    assert scheduler.budgets[False] == 75
