"""Offline OddsPapi shadow coverage report. This module never uses HTTP."""

from __future__ import annotations

import json

from collections import defaultdict
from datetime import date as date_type, datetime, timezone as datetime_timezone
from pathlib import Path
from statistics import mean

from django.conf import settings
from django.core.management.base import BaseCommand

from football.models import ExternalMatchId, ExternalProvider, Match
from predictions.management.commands.collect_oddspapi_fallback_shadow import (
    board_has_odds,
    local_date_bounds,
    usable_api_match_ids,
)
from predictions.models import CanonicalOddsQuote, OddsPapiOddsSnapshot
from predictions.management.commands.validate_oddspapi_fallback import (
    chunked,
    extract_fixtures,
    write_json,
)


PRICE_CHANGE_AGE_BUCKETS = (
    ("0_15m", 15 * 60),
    ("15m_1h", 60 * 60),
    ("1h_3h", 3 * 60 * 60),
    ("3h_6h", 6 * 60 * 60),
    ("6h_12h", 12 * 60 * 60),
    ("12h_24h", 24 * 60 * 60),
    ("24h_48h", 48 * 60 * 60),
)


def _coverage(numerator, denominator):
    return {
        "count": numerator,
        "pct": round(100.0 * numerator / denominator, 1) if denominator else 0.0,
    }


def _price_change_age_bucket(age_seconds):
    for label, upper_bound in PRICE_CHANGE_AGE_BUCKETS:
        if age_seconds <= upper_bound:
            return label
    return "gt_48h"


def _rate(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else 0.0


def _file_timestamp(path):
    if not path.exists():
        return None
    return datetime.fromtimestamp(
        path.stat().st_mtime,
        tz=datetime_timezone.utc,
    )


def _cached_response_observability(cache_dir, manifest):
    """Read existing cache evidence without making requests or changing it."""
    if cache_dir is None or not isinstance(manifest.get("targets"), list):
        return None

    cache_dir = Path(cache_dir)
    fixture_board_at = _file_timestamp(cache_dir / "fixture_board.json")
    returned_fixture_ids = set()
    batch_fetched_at = {}
    board_to_batch_seconds = {}
    for batch_number, _tournaments in enumerate(
        chunked(manifest.get("tournament_ids") or [], 5),
        start=1,
    ):
        batch_name = f"batch_{batch_number:03d}"
        batch_path = cache_dir / f"{batch_name}.json"
        batch_at = _file_timestamp(batch_path)
        batch_fetched_at[batch_name] = batch_at.isoformat() if batch_at else None
        board_to_batch_seconds[batch_name] = (
            round((batch_at - fixture_board_at).total_seconds(), 3)
            if batch_at and fixture_board_at else None
        )
        if not batch_path.exists():
            continue
        payload = json.loads(batch_path.read_text(encoding="utf-8"))
        returned_fixture_ids.update(
            str(fixture["fixtureId"])
            for fixture in extract_fixtures(payload)
            if isinstance(fixture, dict) and fixture.get("fixtureId") is not None
        )

    return {
        "returned_fixture_ids": returned_fixture_ids,
        "fixture_board_fetched_at": (
            fixture_board_at.isoformat() if fixture_board_at else None
        ),
        "batch_fetched_at": batch_fetched_at,
        "board_to_batch_seconds": board_to_batch_seconds,
        "timestamp_source": "cache_file_mtime",
    }


def build_shadow_report(
    requested_date,
    snapshot_label,
    bookmaker,
    manifest=None,
    cache_dir=None,
):
    start, end = local_date_bounds(requested_date)
    local_matches = list(
        Match.objects.filter(start_timestamp__gte=start, start_timestamp__lt=end)
        .select_related("home_team", "away_team")
        .order_by("start_timestamp", "pk")
    )
    local_ids = {match.pk for match in local_matches}
    match_names = {match.pk: str(match) for match in local_matches}
    api_ids = usable_api_match_ids(local_matches, snapshot_label)
    target_ids = local_ids - api_ids
    snapshots = list(
        OddsPapiOddsSnapshot.objects.filter(
            match_id__in=target_ids,
            snapshot_label=snapshot_label,
            bookmaker=bookmaker,
        ).prefetch_related("canonical_quotes")
    )
    snapshot_by_match = {snapshot.match_id: snapshot for snapshot in snapshots}
    fixture_ids = {snapshot.pk: snapshot.fixture_id for snapshot in snapshots}
    available_ids = {
        snapshot.match_id for snapshot in snapshots if snapshot.available
    }
    recovered_ids = available_ids - api_ids
    union_ids = api_ids | available_ids

    available_snapshots = [snapshot for snapshot in snapshots if snapshot.available]
    quote_counts = []
    family_counts = []
    market_hits = defaultdict(int)
    aged_quotes = []
    for snapshot in available_snapshots:
        quotes = list(snapshot.canonical_quotes.all())
        quote_counts.append(len(quotes))
        family_counts.append(len({quote.market_family for quote in quotes}))
        signatures = {
            (quote.market_family, quote.team_scope, quote.line)
            for quote in quotes
        }
        families = {signature[0] for signature in signatures}
        tests = {
            "1x2": "RESULT_1X2" in families,
            "btts": "BTTS" in families,
            "double_chance": "DOUBLE_CHANCE" in families,
            "any_ft_total": "TOTALS" in families,
            "ou_1_5": ("TOTALS", "NONE", 1.5) in {
                (family, scope, float(line)) for family, scope, line in signatures if line is not None
            },
            "ou_2_5": ("TOTALS", "NONE", 2.5) in {
                (family, scope, float(line)) for family, scope, line in signatures if line is not None
            },
            "ou_3_5": ("TOTALS", "NONE", 3.5) in {
                (family, scope, float(line)) for family, scope, line in signatures if line is not None
            },
            "asian_handicap": "ASIAN_HANDICAP" in families,
            "home_team_total": ("TEAM_TOTAL", "HOME") in {
                (family, scope) for family, scope, _line in signatures
            },
            "away_team_total": ("TEAM_TOTAL", "AWAY") in {
                (family, scope) for family, scope, _line in signatures
            },
        }
        for key, hit in tests.items():
            market_hits[key] += int(hit)
        aged_quotes.extend(
            (
                (quote.captured_at - quote.source_updated_at).total_seconds(),
                quote,
            )
            for quote in quotes if quote.source_updated_at is not None
        )

    ages = [age_seconds for age_seconds, _quote in aged_quotes]
    age_buckets = {
        label: 0 for label, _upper_bound in PRICE_CHANGE_AGE_BUCKETS
    }
    age_buckets["gt_48h"] = 0
    for age_seconds in ages:
        age_buckets[_price_change_age_bucket(age_seconds)] += 1
    oldest_quotes = []
    for age_seconds, quote in sorted(
        aged_quotes,
        key=lambda item: (
            -item[0], item[1].match_id, item[1].market_family,
            item[1].source_market_id, item[1].pk,
        ),
    )[:20]:
        oldest_quotes.append({
            "match": match_names[quote.match_id],
            "fixture_id": fixture_ids[quote.oddspapi_snapshot_id],
            "market_family": quote.market_family,
            "source_market_id": quote.source_market_id,
            "source_updated_at": quote.source_updated_at.isoformat(),
            "captured_at": quote.captured_at.isoformat(),
            "price_change_age_seconds": round(age_seconds, 2),
        })

    manifest = manifest or {}
    manifest_mapping = manifest.get("mapping") or {}
    manifest_targets = manifest.get("targets")
    if isinstance(manifest_targets, list):
        board_match_rows = manifest.get("board_matches")
        if not isinstance(board_match_rows, list):
            board_match_rows = manifest_targets
        board_matched_ids = {
            row.get("local_match_id")
            for row in board_match_rows
            if isinstance(row, dict) and row.get("local_match_id") in target_ids
        }
        board_by_fixture_id = {}
        board_path = Path(cache_dir) / "fixture_board.json" if cache_dir else None
        if board_path and board_path.exists():
            board_by_fixture_id = {
                str(fixture["fixtureId"]): fixture
                for fixture in extract_fixtures(
                    json.loads(board_path.read_text(encoding="utf-8"))
                )
                if isinstance(fixture, dict) and fixture.get("fixtureId") is not None
            }

        def row_has_odds(row):
            fixture = board_by_fixture_id.get(str(row.get("fixture_id")))
            if fixture is not None:
                return board_has_odds(fixture)
            return row.get("global_has_odds") is True

        board_has_odds_ids = {
            row.get("local_match_id")
            for row in board_match_rows
            if (
                isinstance(row, dict)
                and row.get("local_match_id") in target_ids
                and row_has_odds(row)
            )
        }
        detailed_target_ids = {
            row.get("local_match_id")
            for row in manifest_targets
            if (
                isinstance(row, dict)
                and row.get("local_match_id") in board_has_odds_ids
                and row_has_odds(row)
            )
        }
    else:
        # Historical/direct callers may not have a frozen manifest. A stored
        # snapshot still proves that the fixture was matched and returned.
        board_matched_ids = set(snapshot_by_match)
        board_has_odds_ids = set(board_matched_ids)
        detailed_target_ids = set(board_matched_ids)
    cached_observability = _cached_response_observability(cache_dir, manifest)
    if cached_observability is None:
        detailed_returned_ids = set(snapshot_by_match) & detailed_target_ids
        fetch_timing = {
            "fixture_board_fetched_at": None,
            "batch_fetched_at": {},
            "board_to_batch_seconds": {},
            "timestamp_source": None,
        }
    else:
        fixture_to_match = {
            str(row["fixture_id"]): row["local_match_id"]
            for row in (manifest.get("board_matches") or manifest_targets)
            if (
                isinstance(row, dict)
                and row.get("fixture_id") is not None
                and row.get("local_match_id") in board_matched_ids
            )
        }
        detailed_returned_ids = {
            fixture_to_match[fixture_id]
            for fixture_id in cached_observability.pop("returned_fixture_ids")
            if fixture_id in fixture_to_match
        } & detailed_target_ids
        fetch_timing = cached_observability
    unmatched_or_ambiguous_ids = target_ids - board_matched_ids
    board_no_odds_ids = board_matched_ids - board_has_odds_ids
    detailed_availability_gap_ids = detailed_target_ids - detailed_returned_ids
    known_mapping_count = ExternalMatchId.objects.filter(
        provider=ExternalProvider.ODDSPAPI,
        match_id__in=target_ids,
    ).count()
    denominator = len(available_snapshots)
    report = {
        "title": "ODDS-ENABLED SHADOW UNIVERSE",
        "date": requested_date.isoformat(),
        "snapshot_label": snapshot_label,
        "bookmaker": bookmaker,
        "universe": {
            "local_fixtures": len(local_ids),
            "api_football_usable": len(api_ids),
            "api_football_missing": len(target_ids),
        },
        "fallback_gaps": {
            "api_football_missing": len(target_ids),
            "oddspapi_board_matched": len(board_matched_ids),
            "oddspapi_board_has_odds": len(board_has_odds_ids),
            "oddspapi_board_no_odds": len(board_no_odds_ids),
            "oddspapi_unmatched_or_ambiguous": len(unmatched_or_ambiguous_ids),
            "detailed_targets": len(detailed_target_ids),
            "detailed_returned": len(detailed_returned_ids),
            "detailed_availability_gap": len(detailed_availability_gap_ids),
        },
        "rates": {
            "board_match_rate": _rate(len(board_matched_ids), len(target_ids)),
            "board_odds_rate": _rate(
                len(board_has_odds_ids), len(board_matched_ids)
            ),
            "detailed_return_rate": _rate(
                len(detailed_returned_ids), len(detailed_target_ids)
            ),
            "final_recovery_rate": _rate(
                len(detailed_returned_ids), len(target_ids)
            ),
        },
        "fetch_timing": fetch_timing,
        "mapping": {
            "fixture_board_fixtures": manifest.get("fixture_board_count"),
            "known_external_match_id_mappings": known_mapping_count,
            "newly_matched": manifest_mapping.get("newly_matched", 0),
            "rejected_or_ambiguous": manifest_mapping.get("rejected_or_ambiguous", 0),
            "conflicts": manifest_mapping.get("conflicts", 0),
        },
        "snapshot_processing": {
            "fallback_target_matches": len(target_ids),
            "board_matched_fixtures": len(board_matched_ids),
            "board_has_odds_fixtures": len(board_has_odds_ids),
            "detailed_target_fixtures": len(detailed_target_ids),
            "detailed_responses_cached": len(detailed_returned_ids),
            "snapshots_recorded": len(snapshot_by_match),
            "snapshots_available": len(available_ids),
            "snapshots_unavailable": sum(not snapshot.available for snapshot in snapshots),
            "canonicalized_snapshots": sum(
                snapshot.normalization_status == "success" for snapshot in snapshots
            ),
            "normalization_errors": sum(
                snapshot.normalization_status == "error" for snapshot in snapshots
            ),
        },
        "union": {
            "api_football_odds_enabled": len(api_ids),
            "oddspapi_unique_recovered": len(recovered_ids),
            "api_union_oddspapi_odds_enabled": len(union_ids),
            "union_coverage_pct": round(100.0 * len(union_ids) / len(local_ids), 1) if local_ids else 0.0,
        },
        "canonical_market_coverage_among_oddspapi_snapshots": {
            key: _coverage(market_hits[key], denominator)
            for key in (
                "1x2", "btts", "double_chance", "any_ft_total",
                "ou_1_5", "ou_2_5", "ou_3_5", "asian_handicap",
                "home_team_total", "away_team_total",
            )
        },
        "depth": {
            "canonical_quotes_per_fixture": round(mean(quote_counts), 2) if quote_counts else 0.0,
            "supported_families_per_fixture": round(mean(family_counts), 2) if family_counts else 0.0,
        },
        "source_quality": {
            "price_change_age_seconds": {
                "count": len(ages),
                "average": round(mean(ages), 2) if ages else None,
                "minimum": round(min(ages), 2) if ages else None,
                "maximum": round(max(ages), 2) if ages else None,
            },
            "price_change_age_buckets": age_buckets,
            "oldest_quotes": oldest_quotes,
            "captured_before_kickoff_violations": sum(
                snapshot.captured_at >= snapshot.kickoff for snapshot in snapshots
            ),
        },
    }
    return report


class Command(BaseCommand):
    help = "Generate the offline ODDS-ENABLED SHADOW UNIVERSE JSON report (no HTTP)"

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=date_type.fromisoformat)
        parser.add_argument("--snapshot-label", default="T24")
        parser.add_argument("--bookmaker", default="1xbet")

    def handle(self, *args, **options):
        requested_date = options["date"]
        if isinstance(requested_date, str):
            requested_date = date_type.fromisoformat(requested_date)
        bookmaker = options["bookmaker"].strip().lower()
        snapshot_label = options["snapshot_label"]
        cache_dir = (
            Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"
            / "shadow" / requested_date.isoformat() / bookmaker / snapshot_label
        )
        manifest_path = cache_dir / "target_manifest.json"
        manifest = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.exists() else {}
        )
        report = build_shadow_report(
            requested_date,
            snapshot_label,
            bookmaker,
            manifest,
            cache_dir=cache_dir,
        )
        write_json(cache_dir / "report.json", report)
        self.stdout.write(json.dumps(report, indent=2, sort_keys=True))
