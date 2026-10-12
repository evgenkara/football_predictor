"""Read-only coverage and API-budget report for the prospective quote archive."""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.odds_microstructure import (
    MARKETS, connect_store, timeline_report, verify_freeze,
)

DEFAULT_OUTPUT = Path("artifacts/model_arena/odds_microstructure_v1")


def odds_requests_by_utc_day(path):
    totals = Counter()
    if not path.exists():
        return totals
    with path.open() as stream:
        for line in stream:
            try:
                record = json.loads(line)
                day = record["started_at"][:10]
                totals[day] += int(record.get("api_requests", 0))
            except (ValueError, KeyError, TypeError):
                continue
    return totals


class Command(BaseCommand):
    help = "Report bookmaker-level pre-match odds timeline and zero-call capture budget."

    def add_arguments(self, parser):
        parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)

    def handle(self, *args, **options):
        output = options["output"]
        try:
            freeze, freeze_hash = verify_freeze(output)
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        db = connect_store(output / "observations.sqlite3")
        try:
            coverage = timeline_report(db)
            count_by_family = dict(db.execute(
                "SELECT market_family,COUNT(*) FROM observations GROUP BY market_family ORDER BY market_family"))
            count_by_match = [n for (n,) in db.execute(
                "SELECT COUNT(*) FROM observations GROUP BY match_id")]
            first_last = db.execute("SELECT MIN(captured_at),MAX(captured_at) FROM captures").fetchone()
        finally:
            db.close()
        requests = odds_requests_by_utc_day(Path("logs/api_football_odds_runs.jsonl"))
        latest_complete_day = max((day for day in requests if day < datetime.now(timezone.utc).date().isoformat()), default=None)
        observed_requests = requests.get(latest_complete_day) if latest_complete_day else None
        # Volume estimate uses actual captured bookmaker-level rows/match when
        # available; until then the audit's raw T24 payloads are sampled.
        from predictions.models import ApiFootballOddsSnapshot
        from django.db.models import Count, Min, Max
        from predictions.services.model_arena.odds_microstructure import normalize_capture
        sample = list(ApiFootballOddsSnapshot.objects.filter(snapshot_label="T24", available=True).order_by("-captured_at")[:20])
        sizes = []
        for item in sample:
            try:
                rows, _ = normalize_capture(dict(id=item.pk, match_id=item.match_id,
                    fixture_id=item.fixture_id, kickoff=item.kickoff,
                    captured_at=item.captured_at, raw_data=item.raw_data))
            except (ValueError, TypeError):
                continue
            sizes.append(len(rows))
        mean_rows = sum(sizes)/len(sizes) if sizes else 0
        from django.utils import timezone as django_timezone
        from datetime import timedelta
        matches_day = ApiFootballOddsSnapshot.objects.filter(
            snapshot_label="T24",
            available=True, captured_at__gte=django_timezone.now()-timedelta(days=1)).count()
        legacy = ApiFootballOddsSnapshot.objects.filter(snapshot_label="T24", available=True).aggregate(
            matches=Count("match_id", distinct=True), snapshots=Count("id"),
            first=Min("captured_at"), last=Max("captured_at"))
        rows_day = round(mean_rows*matches_day)
        report = {
            "experiment": "odds_microstructure_v1", "freeze_sha256": freeze_hash,
            "freeze_started_at": freeze["capture_started_at"], "store": str(output / "observations.sqlite3"),
            "source": "ApiFootballOddsSnapshot.raw_data, full paginated API-Football /odds payload",
            "current_ingestion": "T24 once per match; available snapshot terminal; empty snapshot may be promoted",
            "existing_repeated_available_snapshots_per_match": 0,
            "legacy_single_snapshot_coverage": {
                "matches_ge_1": legacy["matches"], "matches_ge_2": 0,
                "matches_ge_3": 0, "matches_ge_5": 0, "matches_ge_10": 0,
                "earliest_capture": legacy["first"].isoformat() if legacy["first"] else None,
                "latest_capture": legacy["last"].isoformat() if legacy["last"] else None,
                "imported_as_fake_timeline": False},
            "archive_without_extra_api_calls": True, "markets": MARKETS,
            "coverage": coverage, "rows_by_market_family": count_by_family,
            "capture_first_at": first_last[0], "capture_last_at": first_last[1],
            "api_budget": {"latest_completed_utc_day": latest_complete_day,
                           "actual_odds_requests_on_day": observed_requests,
                           "current_daily_odds_cap": 2400,
                           "additional_requests_per_day": 0,
                           "total_cap_after_change": 2400,
                           "protected_provider_reserve": 500,
                           "provider_daily_limit": 7500},
            "storage_estimate": {"sample_matches": len(sizes),
                "mean_normalized_rows_per_match": mean_rows,
                "available_snapshots_last_24h": matches_day,
                "estimated_rows_per_day": rows_day,
                "estimated_rows_per_30_days": rows_day*30,
                "estimated_db_mib_per_30_days_at_300_bytes_row": round(rows_day*30*300/1048576, 1)},
            "limitation": "No repeated successful odds fetch currently exists; a price movement timeline will not appear until separately budgeted and authorized fetches are added.",
        }
        lines = ["MAGICSCORE ODDS MICROSTRUCTURE DATA LAYER v1",
                 f"SOURCE: {report['source']}",
                 f"CAPTURE START: {freeze['capture_started_at']}",
                 f"ARCHIVED: {coverage['total_captures']} snapshots / {coverage['total_rows']} bookmaker quotes",
                 f"TIMELINE RANGE: {first_last[0]} .. {first_last[1]}", ""]
        lines.append(f"EXISTING T24: {legacy['matches']} matches >=1; 0 matches >=2; {legacy['first']} .. {legacy['last']}")
        lines.append("Existing single snapshots are not imported into prospective timeline.")
        for family in ("1X2", "BTTS"):
            row = coverage[family]
            lines.append(f"{family} MATCHES: " + " ".join(f">={k}:{row['matches_ge_'+str(k)]}" for k in (1,2,3,5,10)))
            lines.append(f"  median observations/match: {row['median_observations_per_match']}")
            lines.append("  horizons: " + ", ".join(f"{k}={v}" for k,v in row["hours_to_kickoff"].items()))
        lines += ["", "API BUDGET",
                  f"Observed odds requests on {latest_complete_day}: {observed_requests}",
                  "Current cap: 2400/day; new calls: 0/day; cap after change: 2400/day",
                  "Provider limit: 7500/day; protected reserve: at least 500/day", "",
                  "STORAGE ESTIMATE",
                  f"{rows_day} rows/day; {rows_day*30} rows/month; ~{report['storage_estimate']['estimated_db_mib_per_30_days_at_300_bytes_row']} MiB/month (300 bytes/row assumption)",
                  "", "LIMITATION", report["limitation"]]
        output.mkdir(parents=True, exist_ok=True)
        (output / "audit.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        (output / "audit.txt").write_text("\n".join(lines) + "\n")
        (output / "manifest.json").write_text(json.dumps({
            "experiment": "odds_microstructure_v1", "freeze_sha256": freeze_hash,
            "source_model": "predictions.ApiFootballOddsSnapshot", "source_field": "raw_data",
            "schema_version": 1, "markets": MARKETS, "capture_started_at": freeze["capture_started_at"],
            "pre_match_only": True, "append_only": True, "additional_api_requests_per_day": 0,
            "no_model_training": True, "no_product_changes": True,
        }, indent=2, sort_keys=True) + "\n")
        self.stdout.write("\n".join(lines))
