"""Inspect v1.1 odds coverage gaps without provider calls."""

import json
from datetime import date, datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.odds_foundation.operations import (
    KYIV,
    build_operational_report,
    expected_coverage_after_plan,
)


class Command(BaseCommand):
    help = "Audit cutoff, market, source-complementarity and model-readiness odds gaps."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Europe/Kyiv date (YYYY-MM-DD); defaults to today")
        parser.add_argument("--days", type=int, default=1)
        parser.add_argument("--output")
        parser.add_argument("--artifact-dir", help="Write all four required v1.1 artifacts and summary")
        parser.add_argument("--max-requests", type=int)
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--beton-history-root", default="cache/beton_altenar/history")

    def handle(self, *args, **options):
        try:
            target = date.fromisoformat(options["date"]) if options["date"] else datetime.now(KYIV).date()
        except ValueError as exc:
            raise CommandError("--date must be YYYY-MM-DD") from exc
        if options["days"] < 1:
            raise CommandError("--days must be >= 1")
        report = build_operational_report(
            start_date=target, days=options["days"], now=datetime.now(KYIV),
            beton_history_root=options["beton_history_root"],
            max_requests=options["max_requests"],
        )
        payload = report["cutoff_gap_analysis"] | {
            "date": report["date"],
            "fixture_count": report["fixture_count"],
            "market_blockers": report["market_blockers"],
            "provider_complementarity": report["provider_complementarity"],
            "provider_coverage_detail": report["provider_coverage_detail"],
            "model_readiness": report["model_readiness"],
        }
        rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        if options["output"]:
            path = Path(options["output"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered, encoding="utf-8")
        if options["artifact_dir"]:
            directory = Path(options["artifact_dir"])
            directory.mkdir(parents=True, exist_ok=True)
            artifacts = {
                "coverage_before.json": report["current_coverage"],
                "cutoff_gap_analysis.json": payload,
                "capture_plan.json": report["capture_plan"],
                "expected_coverage_after_plan.json": expected_coverage_after_plan(report),
            }
            for filename, content in artifacts.items():
                (directory / filename).write_text(
                    json.dumps(content, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                )
            current = report["current_coverage"]["cutoffs"]
            lines = [
                "MAGICSCORE ODDS COVERAGE EXPANSION v1.1", "",
                f"Date: {report['date']}",
                f"Fixtures: {report['fixture_count']}", "", "CORE_3 BY CUTOFF",
            ]
            for cutoff in ("T24", "T12", "T6", "T3", "T1", "CLOSE"):
                metric = current[cutoff]["combinations"]["CORE_3"]
                lines.append(f"{cutoff:<6} {metric['count']:>4} / {report['fixture_count']}  {metric['percentage']:>7.3f}%")
            provider_detail = report["provider_coverage_detail"]
            combinations = report["provider_complementarity"]["fixture_source_combinations"]
            lines.extend((
                "", "CUTOFF DIAGNOSIS",
                "Coverage is non-monotonic because stored captures cluster near ~29/26/24h, ~12h, ~7/6h and ~1.4h.",
                "Foundation resolution is strictly as-of: later captures cannot backfill earlier cutoffs; older captures become stale.",
                "CLOSE has no capture in its strict final-hour pre-kickoff tolerance.",
                "", "GAP REASONS",
                *[f"{key:<28} {value:>5}" for key, value in payload["reason_counts"].items()],
                "", "PROVIDER MARGINAL VALUE",
                f"API-Football gross: {provider_detail['api_football']['gross_source_coverage']}",
                f"OddsPapi gross: {provider_detail['oddspapi']['gross_source_coverage']}",
                f"BETON gross: {provider_detail['beton_altenar']['gross_source_coverage']}",
                f"API + OddsPapi overlap: {provider_detail['overlap']['api_football_and_oddspapi']}",
                f"OddsPapi marginal unique: {provider_detail['marginal_unique']['oddspapi']}",
                f"No source: {combinations['no_source']['count']}",
                "", "T24 MISSING_MARKET BY MARKET",
                *[
                    f"{market:<24} {detail['total']:>5}  providers={json.dumps(detail['by_provider'], sort_keys=True)}"
                    for market, detail in report["market_blockers"].get("T24", {}).items()
                ],
                "", "CAPTURE PLAN",
                f"Required requests today: {report['capture_plan']['required_requests_today']}",
                f"Planned requests: {report['capture_plan']['planned_requests']}",
                f"Affordable targets: {report['capture_plan']['targets_affordable']}",
                f"Deferred targets: {report['capture_plan']['targets_deferred']}",
                f"Request categories: {json.dumps(report['capture_plan']['expected_request_cost_by_category'], sort_keys=True)}",
                "", "MODEL READINESS (T24 T12 T6 T3 T1 CLOSE)",
                *[
                    f"{model:<22} " + " ".join(
                        str(report['model_readiness']['by_cutoff'][cutoff][model]['count'])
                        for cutoff in ("T24", "T12", "T6", "T3", "T1", "CLOSE")
                    )
                    for model in report["model_readiness"]["ANY_USABLE_CUTOFF"]
                ],
                "", "Expected improvement remains conditional on provider response; no planned target is counted as achieved.",
            ))
            (directory / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        if options["json"]:
            self.stdout.write(rendered)
        else:
            self.stdout.write(
                f"ODDS COVERAGE GAPS v1.1\nFixtures: {report['fixture_count']}\n"
                f"Fixture/cutoff rows: {len(payload['rows'])}\n"
                f"Reasons: {json.dumps(payload['reason_counts'], sort_keys=True)}"
            )
