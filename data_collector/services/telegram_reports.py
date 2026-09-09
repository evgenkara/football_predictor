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
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
    ApiFootballPredictionSnapshot,
)
import shutil
from django.db import connection

CURSOR_KEY = (
    "api_football_global_history_v1"
)


def build_api_football_report(status="success", error=""):
    cursor = (
        ApiFootballHistoricalCursor.objects
        .get(
            key=CURSOR_KEY
        )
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

    injury_total = ApiFootballInjurySnapshot.objects.count()
    injury_available = ApiFootballInjurySnapshot.objects.filter(available=True).count()
    injury_empty = injury_total - injury_available

    odds_total = ApiFootballOddsSnapshot.objects.count()
    odds_available = ApiFootballOddsSnapshot.objects.filter(available=True).count()
    odds_empty = odds_total - odds_available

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
        (
            "📅 Historical cursor: "
            f"{cursor.next_date}"
        ),
        (
            "Phase: "
            f"{cursor.phase}"
        ),
        (
            "Dates completed: "
            f"{cursor.dates_completed:,}"
        ),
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
        "",
        "Prospective context:",
        f"Injury snapshots: {injury_total:,}",
        f"Injury available: {injury_available:,}",
        f"Injury empty: {injury_empty:,}",
        "",
        f"Odds snapshots: {odds_total:,}",
        f"Odds available: {odds_available:,}",
        f"Odds empty: {odds_empty:,}",
    ]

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
        ])
    except ApiFootballHistoricalCursor.DoesNotExist:
        lines.append("Historical cursor: not initialized")
    except Exception:
        lines.append("Historical cursor: unavailable")
    return "\n".join(lines)
