from collections import defaultdict, deque
from datetime import datetime, timezone as dt_timezone

from django.utils import timezone

from football.models import Match


StatsModel = Match._meta.get_field(
    "normalized_statistics"
).related_model


HISTORY_START = datetime(
    2022, 1, 1,
    tzinfo=dt_timezone.utc,
)

PERIODS = {
    "TRAIN": (
        datetime(2023, 1, 1, tzinfo=dt_timezone.utc),
        datetime(2025, 1, 1, tzinfo=dt_timezone.utc),
    ),
    "DEVELOPMENT": (
        datetime(2025, 1, 1, tzinfo=dt_timezone.utc),
        datetime(2026, 1, 1, tzinfo=dt_timezone.utc),
    ),
    "ARCHIVE": (
        datetime(2026, 1, 1, tzinfo=dt_timezone.utc),
        datetime(2026, 9, 1, tzinfo=dt_timezone.utc),
    ),
    "POST": (
        datetime(2026, 9, 1, tzinfo=dt_timezone.utc),
        timezone.now(),
    ),
}


CORE = (
    "shots",
    "shots_on_goal",
    "shots_inside_box",
    "possession",
    "corners",
    "passes",
    "passes_accurate",
)


def period_for(ts):
    for name, (start, end) in PERIODS.items():
        if start <= ts < end:
            return name
    return None


# ------------------------------------------------------------
# Find matches with a COMPLETE FP4A stat row.
# ------------------------------------------------------------

filters = {
    "match__status": "finished",
    "match__start_timestamp__gte": HISTORY_START,
    "match__home_score__isnull": False,
    "match__away_score__isnull": False,
}

for metric in CORE:
    filters[f"home_{metric}__isnull"] = False
    filters[f"away_{metric}__isnull"] = False


valid_stat_matches = set(
    StatsModel.objects
    .filter(**filters)
    .values_list(
        "match_id",
        flat=True,
    )
)


print("=" * 115)
print("MAGICSCORE FP4A — LEAKAGE-SAFE HISTORICAL COVERAGE")
print("=" * 115)

print()
print(
    "Complete FP4A historical match rows:",
    f"{len(valid_stat_matches):,}",
)


# ------------------------------------------------------------
# Chronological replay.
#
# We only need timestamps of previous complete-stat matches
# for each team. Updates happen AFTER an entire kickoff batch.
# ------------------------------------------------------------

history = defaultdict(
    lambda: deque()
)

results = {
    name: {
        "n": 0,

        "both_1": 0,
        "both_3": 0,
        "both_5": 0,

        "both_1_90d": 0,
        "both_3_90d": 0,
        "both_5_90d": 0,

        "both_1_180d": 0,
        "both_3_180d": 0,
        "both_5_180d": 0,

        "both_1_365d": 0,
        "both_3_365d": 0,
        "both_5_365d": 0,

        "home_zero": 0,
        "away_zero": 0,
        "either_zero": 0,

        "home_counts": [],
        "away_counts": [],
        "home_age": [],
        "away_age": [],
    }
    for name in PERIODS
}


qs = (
    Match.objects
    .filter(
        status="finished",
        start_timestamp__gte=HISTORY_START,
        start_timestamp__lt=timezone.now(),
        home_score__isnull=False,
        away_score__isnull=False,
    )
    .only(
        "id",
        "start_timestamp",
        "home_team_id",
        "away_team_id",
    )
    .order_by(
        "start_timestamp",
        "id",
    )
)


def count_since(team_history, now, days):
    cutoff = (
        now.timestamp()
        - days * 86400
    )

    return sum(
        ts >= cutoff
        for ts in team_history
    )


def last_age_days(team_history, now):
    if not team_history:
        return None

    return (
        now.timestamp()
        - team_history[-1]
    ) / 86400.0


batch_ts = None
batch = []


def process_batch(matches):
    if not matches:
        return

    kickoff = matches[0].start_timestamp

    # -----------------------------------------------
    # READ STATE FIRST.
    # No same-kickoff match is allowed to influence
    # another match at this timestamp.
    # -----------------------------------------------

    for match in matches:

        period = period_for(
            match.start_timestamp
        )

        if period is None:
            continue

        bucket = results[
            period
        ]

        home_hist = history[
            match.home_team_id
        ]

        away_hist = history[
            match.away_team_id
        ]

        h_all = len(
            home_hist
        )

        a_all = len(
            away_hist
        )

        bucket["n"] += 1

        bucket[
            "home_counts"
        ].append(
            h_all
        )

        bucket[
            "away_counts"
        ].append(
            a_all
        )

        if h_all == 0:
            bucket[
                "home_zero"
            ] += 1

        if a_all == 0:
            bucket[
                "away_zero"
            ] += 1

        if (
            h_all == 0
            or a_all == 0
        ):
            bucket[
                "either_zero"
            ] += 1

        for minimum in (
            1,
            3,
            5,
        ):
            if (
                h_all >= minimum
                and a_all >= minimum
            ):
                bucket[
                    f"both_{minimum}"
                ] += 1

        for days in (
            90,
            180,
            365,
        ):
            h_recent = count_since(
                home_hist,
                kickoff,
                days,
            )

            a_recent = count_since(
                away_hist,
                kickoff,
                days,
            )

            for minimum in (
                1,
                3,
                5,
            ):
                if (
                    h_recent >= minimum
                    and a_recent >= minimum
                ):
                    bucket[
                        f"both_{minimum}_{days}d"
                    ] += 1

        h_age = last_age_days(
            home_hist,
            kickoff,
        )

        a_age = last_age_days(
            away_hist,
            kickoff,
        )

        if h_age is not None:
            bucket[
                "home_age"
            ].append(
                h_age
            )

        if a_age is not None:
            bucket[
                "away_age"
            ].append(
                a_age
            )

    # -----------------------------------------------
    # ONLY NOW update state with stats from this
    # kickoff batch.
    # -----------------------------------------------

    for match in matches:

        if (
            match.id
            not in valid_stat_matches
        ):
            continue

        ts = (
            match.start_timestamp
            .timestamp()
        )

        history[
            match.home_team_id
        ].append(
            ts
        )

        history[
            match.away_team_id
        ].append(
            ts
        )

        # We never need more than a few years for this audit.
        cutoff = (
            ts
            - 730 * 86400
        )

        for team_id in (
            match.home_team_id,
            match.away_team_id,
        ):
            team_history = history[
                team_id
            ]

            while (
                team_history
                and team_history[0]
                < cutoff
            ):
                team_history.popleft()


for match in qs.iterator(
    chunk_size=5000
):

    if (
        batch_ts is None
        or match.start_timestamp
        == batch_ts
    ):
        batch.append(
            match
        )
        batch_ts = (
            match.start_timestamp
        )
        continue

    process_batch(
        batch
    )

    batch = [
        match
    ]

    batch_ts = (
        match.start_timestamp
    )


process_batch(
    batch
)


# ------------------------------------------------------------
# Report
# ------------------------------------------------------------

def pct(value, n):
    if not n:
        return 0.0
    return (
        value
        / n
        * 100.0
    )


def median(values):
    if not values:
        return None

    values = sorted(
        values
    )

    n = len(values)

    middle = n // 2

    if n % 2:
        return values[
            middle
        ]

    return (
        values[
            middle - 1
        ]
        + values[
            middle
        ]
    ) / 2.0


for name in (
    "TRAIN",
    "DEVELOPMENT",
    "ARCHIVE",
    "POST",
):

    r = results[
        name
    ]

    n = r[
        "n"
    ]

    print()
    print("=" * 115)
    print(name)
    print("=" * 115)

    print(
        "targets:",
        f"{n:,}",
    )

    print()
    print("ANY HISTORICAL FP4A MATCHES")
    print("-" * 75)

    for minimum in (
        1,
        3,
        5,
    ):
        value = r[
            f"both_{minimum}"
        ]

        print(
            f"both teams >= {minimum}: "
            f"{value:8,d} "
            f"{pct(value, n):6.2f}%"
        )

    print()
    print("WITHIN LAST 90 DAYS")
    print("-" * 75)

    for minimum in (
        1,
        3,
        5,
    ):
        value = r[
            f"both_{minimum}_90d"
        ]

        print(
            f"both teams >= {minimum}: "
            f"{value:8,d} "
            f"{pct(value, n):6.2f}%"
        )

    print()
    print("WITHIN LAST 180 DAYS")
    print("-" * 75)

    for minimum in (
        1,
        3,
        5,
    ):
        value = r[
            f"both_{minimum}_180d"
        ]

        print(
            f"both teams >= {minimum}: "
            f"{value:8,d} "
            f"{pct(value, n):6.2f}%"
        )

    print()
    print("WITHIN LAST 365 DAYS")
    print("-" * 75)

    for minimum in (
        1,
        3,
        5,
    ):
        value = r[
            f"both_{minimum}_365d"
        ]

        print(
            f"both teams >= {minimum}: "
            f"{value:8,d} "
            f"{pct(value, n):6.2f}%"
        )

    print()
    print("MISSING HISTORY")
    print("-" * 75)

    print(
        "home has zero:",
        f"{r['home_zero']:8,d}",
        f"{pct(r['home_zero'], n):6.2f}%",
    )

    print(
        "away has zero:",
        f"{r['away_zero']:8,d}",
        f"{pct(r['away_zero'], n):6.2f}%",
    )

    print(
        "either team zero:",
        f"{r['either_zero']:8,d}",
        f"{pct(r['either_zero'], n):6.2f}%",
    )

    print()
    print("RECENCY")
    print("-" * 75)

    home_med = median(
        r["home_age"]
    )

    away_med = median(
        r["away_age"]
    )

    print(
        "median days since HOME team's "
        "last complete FP4A match:",
        (
            f"{home_med:.1f}"
            if home_med is not None
            else "n/a"
        ),
    )

    print(
        "median days since AWAY team's "
        "last complete FP4A match:",
        (
            f"{away_med:.1f}"
            if away_med is not None
            else "n/a"
        ),
    )


print()
print("=" * 115)
print("INTERPRETATION GUIDE")
print("=" * 115)
print()
print(
    "If DEVELOPMENT both>=3 within 365d is comfortably >20%, "
    "FP4A can be tested as a broad missingness-aware feature pack."
)
print(
    "If it is only ~5-10%, FP4A should become a specialist branch "
    "rather than a replacement for FP3."
)
print(
    "If both>=5 within 180d is tiny, do not require a fixed five-match "
    "statistics window."
)

print()
print("DONE")
