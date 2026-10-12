import json
from datetime import datetime, timezone

import pytest

from data_collector.api_football.archive_policy import (
    BUDGETS,
    LIVE_CONSUMERS,
)
from data_collector.api_football.quota import (
    DailyQuota,
    QuotaPaused,
)


def test_m20_budget_is_explicit_and_safe():
    assert "odds_m20" in LIVE_CONSUMERS
    assert BUDGETS["odds_m20"] == 1200

    assert sum(BUDGETS.values()) == 6300

    # DailyQuota itself refuses configurations above
    # provider limit minus 500 safety requests.
    assert sum(BUDGETS.values()) <= 7000


def test_unspent_m20_budget_is_protected_from_other_consumers(
    tmp_path,
):
    ledger = tmp_path / "quota.json"

    ledger.write_text(
        json.dumps(
            {
                "day": datetime.now(
                    timezone.utc
                ).date().isoformat(),
                "remaining": 1700,
                "used": {
                    # Legacy odds pools fully spent.
                    "odds": 600,
                    "odds_retry": 1800,

                    # M20 has not spent its 1200 allocation.
                    "odds_m20": 0,
                },
            }
        )
    )

    quota = DailyQuota(
        ledger,
        "recent",
        BUDGETS,
    )

    with pytest.raises(
        QuotaPaused
    ) as exc:
        quota.charge(500)

    assert (
        exc.value.reason
        == "daily_reserve"
    )

    # Nothing was charged.
    state = json.loads(
        ledger.read_text()
    )

    assert state["remaining"] == 1700
    assert (
        state["used"].get(
            "recent",
            0,
        )
        == 0
    )


def test_m20_can_use_its_own_budget(
    tmp_path,
):
    ledger = tmp_path / "quota.json"

    ledger.write_text(
        json.dumps(
            {
                "day": datetime.now(
                    timezone.utc
                ).date().isoformat(),
                "remaining": 4000,
                "used": {
                    "odds": 600,
                    "odds_retry": 1800,
                    "odds_m20": 0,
                },
            }
        )
    )

    quota = DailyQuota(
        ledger,
        "odds_m20",
        BUDGETS,
    )

    _, remaining = quota.charge(
        500
    )

    assert remaining == 3999

    state = json.loads(
        ledger.read_text()
    )

    assert (
        state["used"]["odds_m20"]
        == 1
    )
