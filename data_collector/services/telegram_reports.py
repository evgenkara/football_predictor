"""Read-only operational report builders shared by CLI and Telegram."""
from django.conf import settings
from django.db.models import Q

from data_collector.models import (
    ApiFootballHistoricalCursor,
)

from football.models import (
    ExternalMatchId,
    RawMatchData,
    MatchStatistics,
)

from predictions.models import (
    ApiFootballPredictionSnapshot,
)
import shutil
from django.db import connection
from data_collector.services.archive_audit import status_lines

CURSOR_KEY = (
    "api_football_global_history_v1"
)


def historical_archive_progress(cursor):
    total = max(
        (cursor.end_date - cursor.start_date).days + 1,
        0,
    )

    if cursor.phase == ApiFootballHistoricalCursor.Phase.COMPLETE:
        return total, total, 0, 100.0

    completed = min(max(cursor.dates_completed, 0), total)
    remaining = max(total - completed, 0)
    percent = (completed / total * 100.0) if total else 100.0

    return total, completed, remaining, percent


def build_api_football_report(status="success", error=""):
    cursor = (
        ApiFootballHistoricalCursor.objects
        .get(
            key=CURSOR_KEY
        )
    )

    (
        total_archive_days,
        completed_archive_days,
        days_remaining,
        progress_percent,
    ) = historical_archive_progress(
        cursor
    )

    api_links = (
        ExternalMatchId.objects
        .filter(
            provider="api_football"
        )
        .count()
    )

    raw_qs = (
        RawMatchData.objects
        .filter(
            provider="api_football"
        )
    )

    fixture_count = (
        raw_qs
        .filter(
            data_type="fixture"
        )
        .count()
    )

    statistics_count = (
        raw_qs
        .filter(
            data_type="statistics"
        )
        .count()
    )

    lineups_count = (
        raw_qs
        .filter(
            data_type="lineups"
        )
        .count()
    )

    players_count = (
        raw_qs
        .filter(
            data_type="players"
        )
        .count()
    )

    normalized = (
        MatchStatistics.objects
        .filter(
            provider="api_football"
        )
        .count()
    )

    with_xg = (
        MatchStatistics.objects
        .filter(
            provider="api_football",

            home_xg__isnull=False,
            away_xg__isnull=False,
        )
        .count()
    )

    without_xg = (
        MatchStatistics.objects
        .filter(
            provider="api_football"
        )
        .filter(
            Q(
                home_xg__isnull=True
            )
            |
            Q(
                away_xg__isnull=True
            )
        )
        .count()
    )

    normalization_errors = (
        raw_qs
        .filter(
            data_type="statistics",
            normalization_status="error",
        )
        .count()
    )

    empty_statistics = (
        raw_qs
        .filter(
            data_type="statistics",
            normalization_status="empty",
        )
        .count()
    )

    if status == "success":

        header = (
            "✅ API-Football pipeline "
            "completed"
        )

    else:

        header = (
            "🚨 API-Football pipeline "
            "FAILED"
        )

    prediction_total = (
        ApiFootballPredictionSnapshot
        .objects
        .count()
    )

    prediction_available = (
        ApiFootballPredictionSnapshot
        .objects
        .filter(
            available=True
        )
        .count()
    )

    prediction_empty = (
        ApiFootballPredictionSnapshot
        .objects
        .filter(
            available=False
        )
        .count()
    )

    from data_collector.services.odds_diagnostics import odds_metrics
    odds = odds_metrics()

    disk = shutil.disk_usage(
        settings.BASE_DIR
    )

    disk_free_gb = (
        disk.free
        / 1024
        / 1024
        / 1024
    )

    with connection.cursor() as cursor_db:
        cursor_db.execute(
            """
            SELECT pg_database_size(
                current_database()
            )
            """
        )

        database_size = (
            cursor_db.fetchone()[0]
        )

    database_size_gb = (
        database_size
        / 1024
        / 1024
        / 1024
    )

    lines = [
        "",
        "💾 Storage:",
        (
            "SSD free: "
            f"{disk_free_gb:.1f} GB"
        ),
        (
            "PostgreSQL: "
            f"{database_size_gb:.2f} GB"
        ),
        "⚽ Football Predictor",
        "",
        header,
        "",
        f"📅 Historical cursor: {cursor.next_date}",
        f"Archive start: {cursor.start_date}",
        f"Archive end: {cursor.end_date}",
        f"Phase: {cursor.phase}",
        (
            "Archive days: "
            f"{completed_archive_days:,} / "
            f"{total_archive_days:,}"
        ),
        f"Progress: {progress_percent:.1f}%",
        *([] if cursor.phase == 'complete' else [f"⏳ Days remaining: {days_remaining:,}"]),
        *status_lines(cursor),
        "",
        (
            "🔎 Fixtures discovered: "
            f"{cursor.fixtures_discovered:,}"
        ),
        (
            "📦 Detailed saved: "
            f"{cursor.detailed_fixtures_saved:,}"
        ),
        (
            "🔗 API match links: "
            f"{api_links:,}"
        ),
        "",
        (
            "Raw fixture: "
            f"{fixture_count:,}"
        ),
        (
            "Raw statistics: "
            f"{statistics_count:,}"
        ),
        (
            "Raw lineups: "
            f"{lineups_count:,}"
        ),
        (
            "Raw players: "
            f"{players_count:,}"
        ),
        "",
        (
            "🧠 Normalized: "
            f"{normalized:,}"
        ),
        (
            "xG available: "
            f"{with_xg:,}"
        ),
        (
            "xG missing: "
            f"{without_xg:,}"
        ),
        (
            "Empty statistics: "
            f"{empty_statistics:,}"
        ),
        (
            "Normalization errors: "
            f"{normalization_errors:,}"
        ),
        "",
        "🔮 API-Football predictions:",
        (
            "Snapshots: "
            f"{prediction_total:,}"
        ),
        (
            "Available: "
            f"{prediction_available:,}"
        ),
        (
            "Empty: "
            f"{prediction_empty:,}"
        ),
    ]

    rate = odds['availability_pct']
    lines.extend([
        "",
        f"Odds: {odds['available']:,}/{odds['total']:,} available "
        + (f"({rate:.1f}%)" if rate is not None else "(n/a)"),
        f"Odds awaiting retry in 6–30h: {odds['live_candidate_unavailable']:,}",
    ])

    if (
        cursor.last_error
    ):

        lines.extend([
            "",
            "⚠ Cursor error:",
            "Recorded (details omitted for security)",
        ])

    if error:

        lines.extend([
            "",
            "🚨 Pipeline error:",
            "Provided (details omitted for security)",
        ])

    text = "\n".join(
        lines
    )

    return text


def build_status():
    """Small, read-only health query; partial failures expose no exception details."""
    lines = ["⚽ Magicscore status", ""]
    try:
        with connection.cursor() as db:
            db.execute("SELECT 1")
            db.fetchone()
        lines.append("Database: OK")
    except Exception:
        lines.append("Database: unavailable")
    try:
        free = shutil.disk_usage(settings.BASE_DIR).free / 1024**3
        lines.append(f"SSD free: {free:.1f} GB")
    except OSError:
        lines.append("SSD free: unavailable")
    try:
        with connection.cursor() as db:
            db.execute("SELECT pg_database_size(current_database())")
            size = db.fetchone()[0] / 1024**3
        lines.append(f"PostgreSQL: {size:.2f} GB")
    except Exception:
        lines.append("PostgreSQL: unavailable")
    try:
        cursor = ApiFootballHistoricalCursor.objects.get(key=CURSOR_KEY)
        lines.extend([
            f"Historical phase: {cursor.phase}",
            f"Historical cursor: {cursor.next_date}",
            f"Dates completed: {cursor.dates_completed:,}",
            f"Fixtures discovered: {cursor.fixtures_discovered:,}",
            f"Detailed saved: {cursor.detailed_fixtures_saved:,}",
            *status_lines(cursor),
        ])
    except ApiFootballHistoricalCursor.DoesNotExist:
        lines.append("Historical cursor: not initialized")
    except Exception:
        lines.append("Historical cursor: unavailable")
    return "\n".join(lines)
