"""Audit actual pre-match full-match odds markets without changing product state."""

import gzip
import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.utils import timezone

from predictions.models import ApiFootballOddsSnapshot, ProspectiveBet
from predictions.services.model_arena.market_universe_audit import (
    FAMILIES, audit_snapshots, aware, format_number, recommend, render_report, scorecard,
)


DEFAULT_OUTPUT = Path("artifacts/model_arena/market_universe_audit_v1")


class Command(BaseCommand):
    help = "Read-only API-Football market-universe coverage and quality audit."

    def add_arguments(self, parser):
        parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))
        parser.add_argument("--as-of", help="Fixed aware ISO timestamp for reproducibility")

    def handle(self, *args, **options):
        as_of = aware(options["as_of"]) if options["as_of"] else timezone.now()
        qs = (ApiFootballOddsSnapshot.objects
              .filter(
                  snapshot_label="T24",
                  captured_at__lte=as_of,
              )
              .values("id", "match_id", "kickoff", "captured_at", "source_updated_at",
                      "available", "raw_data")
              .order_by("match_id", "-captured_at", "-id").iterator(chunk_size=100))
        report, inventory, db_hash = audit_snapshots(qs, as_of)
        cache_dir = Path("cache/oddspapi/historical")
        catalog = Path("cache/oddspapi/markets_football.json")
        report["source_sha256"] = db_hash
        report["source_discovery"] = dict(
            primary="PostgreSQL predictions.ApiFootballOddsSnapshot.raw_data; full paginated API-Football odds",
            snapshot_model="legacy snapshot_label=T24 only; one retained operational observation per match; raw bookmaker/bet/value arrays",
            oddspapi_prospective_bet_rows=ProspectiveBet.objects.count(),
            oddspapi_historical_cache_files=len(list(cache_dir.glob("*.json"))) if cache_dir.exists() else 0,
            oddspapi_market_catalog_sha256=hashlib.sha256(catalog.read_bytes()).hexdigest() if catalog.exists() else None,
            excluded_other_sources="OddsPapi cache lacks audited Match/time join; historical CSV lacks exact row capture timestamp",
        )
        report["scorecard"] = scorecard(report)
        report["recommended_next_experiment"] = recommend(report)
        output = Path(options["output_dir"]).expanduser().resolve()
        output.mkdir(parents=True, exist_ok=True)
        inventory_path = output / "normalized_market_inventory.jsonl.gz"
        with inventory_path.open("wb") as stream:
            with gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as compressed:
                for row in inventory:
                    compressed.write((json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode())
        report_text = render_report(report)
        (output / "market_universe_audit.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        (output / "market_universe_audit.txt").write_text(report_text)
        manifest = dict(
            experiment="market_universe_audit_v1", generated_at=as_of.isoformat(),
            actual_data_sources=report["source_discovery"],
            source_sha256=db_hash, source_model="predictions.ApiFootballOddsSnapshot.raw_data",
            source_snapshot_rows=report["source_stats"]["snapshot_rows"],
            earliest_kickoff=report["historical"]["earliest_kickoff"],
            latest_kickoff=report["future"]["latest_kickoff"] or report["historical"]["latest_kickoff"],
            timezone="Europe/Kyiv", odds_bands=report["odds_bands"],
            markets_audited=list(FAMILIES),
            snapshot_policy=report["snapshot_policy"],
            no_model_training=True, no_selection_optimization=True, no_product_changes=True,
            artifact_sha256={name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                             for name in ("market_universe_audit.json", "market_universe_audit.txt",
                                          "normalized_market_inventory.jsonl.gz")},
        )
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        h = report["historical"]
        self.stdout.write("MAGICSCORE MARKET UNIVERSE AUDIT v1")
        self.stdout.write("DATA SOURCE: ApiFootballOddsSnapshot.raw_data (full API-Football bookmaker/bet/value payload)")
        self.stdout.write(f"DATE RANGE: {h['earliest_kickoff']} .. {h['latest_kickoff']}")
        self.stdout.write(f"VALID MATCHES: historical={h['valid_matches_with_any_market_data']} "
                          f"future={report['future']['valid_matches_with_any_market_data']}")
        self.stdout.write("MARKET COVERAGE — historical median bookmaker odds")
        self.stdout.write("FAMILY             MATCHES PRIMARY SHADOW MED/DAY MON-THU")
        for family in FAMILIES:
            c = h["coverage"][family]
            d = h["daily_primary_availability"][family]
            extra = h["incremental_vs_1x2"].get(family, {})
            self.stdout.write(f"{family:<18} {c['matches_with_market']:7} {c['primary_opportunities']:7} "
                              f"{c['shadow_opportunities']:6} {format_number(d['p50']):>7} "
                              f"{extra.get('delta_monday_thursday_opportunities', 'baseline')}")
        self.stdout.write("INCREMENTAL COVERAGE VS 1X2 — new PRIMARY matches / Mon–Thu opportunities")
        for family in ("DOUBLE_CHANCE", "BTTS", "TOTAL_GOALS", "ASIAN_HANDICAP", "TEAM_TOTALS", "DNB"):
            item = h["incremental_vs_1x2"][family]
            self.stdout.write(f"{family:<18} {item['unique_matches_without_primary_1x2']:5} / "
                              f"{item['delta_monday_thursday_opportunities']}")
        invalid = report["source_stats"]["snapshot_rows"] - report["source_stats"]["valid_latest_snapshots"]
        self.stdout.write(f"DATA QUALITY: {invalid} unavailable/invalid snapshot rows; family details in report")
        self.stdout.write("SETTLEMENT FEASIBILITY: simple DC/BTTS; complex handicap/totals; DNB absent")
        self.stdout.write("MODEL FEASIBILITY: coherent 1X2 sums for DC; goal distributions for BTTS/totals")
        rec = report["recommended_next_experiment"]
        self.stdout.write(f"RECOMMENDED NEXT EXPERIMENT: {rec['family']} — {rec['reason']}")
        self.stdout.write(f"Artifacts: {output}")
