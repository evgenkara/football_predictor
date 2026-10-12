"""Offline coverage board for the canonical odds foundation."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError

from football.models import Match
from predictions.services.odds_foundation.context import get_odds_context
from predictions.services.odds_foundation.coverage import coverage_report
from predictions.services.odds_foundation.domain import Cutoff, MarketId
from predictions.services.odds_foundation.repository import (
    DjangoOddsRepository,
    InMemoryOddsRepository,
    load_beton_quotes_for_date,
)


KYIV = ZoneInfo("Europe/Kyiv")


class Command(BaseCommand):
    help = "Audit provider-independent Magicscore odds and model-readiness coverage."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Local start date (YYYY-MM-DD); defaults to today")
        parser.add_argument("--days", type=int, default=1, help="Number of local calendar days")
        parser.add_argument("--cutoff", choices=[value.value for value in Cutoff], default=Cutoff.T24.value)
        parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
        parser.add_argument("--output", help="Write the full JSON report to this path")
        parser.add_argument(
            "--beton-history-root",
            default="cache/beton_altenar/history",
            help="Immutable BETON history root (offline only)",
        )

    def handle(self, *args, **options):
        try:
            start_date = date.fromisoformat(options["date"]) if options["date"] else datetime.now(KYIV).date()
        except ValueError as exc:
            raise CommandError("--date must be YYYY-MM-DD") from exc
        if options["days"] < 1:
            raise CommandError("--days must be >= 1")
        start = datetime.combine(start_date, time.min, tzinfo=KYIV)
        end = start + timedelta(days=options["days"])
        fixtures = list(
            Match.objects.filter(start_timestamp__gte=start, start_timestamp__lt=end)
            .order_by("start_timestamp", "id")
            .values_list("id", flat=True)
        )
        repository = DjangoOddsRepository().preload(fixtures)
        beton_quotes = []
        beton_diagnostics = []
        for day_offset in range(options["days"]):
            day_quotes, diagnostics = load_beton_quotes_for_date(
                start_date + timedelta(days=day_offset),
                options["beton_history_root"],
            )
            beton_quotes.extend(day_quotes)
            beton_diagnostics.append({
                "date": (start_date + timedelta(days=day_offset)).isoformat(),
                **diagnostics,
            })
        repository = InMemoryOddsRepository((*repository.quotes, *beton_quotes))
        reports = {}
        for cutoff in Cutoff:
            contexts = [
                get_odds_context(
                    fixture_id,
                    cutoff=cutoff,
                    required_markets=tuple(MarketId),
                    repository=repository,
                )
                for fixture_id in fixtures
            ]
            reports[cutoff.value] = coverage_report(contexts)
        payload = {
            "schema_version": "magicscore_odds_coverage_board_v1",
            "generated_at": datetime.now(KYIV).isoformat(),
            "date": start_date.isoformat(),
            "days": options["days"],
            "primary_cutoff": options["cutoff"],
            "source_diagnostics": {"beton_altenar": beton_diagnostics},
            "cutoffs": reports,
        }
        if options["output"]:
            output = Path(options["output"])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if options["json"]:
            self.stdout.write(json.dumps(payload, indent=2, sort_keys=True))
        else:
            self.stdout.write(self._render(payload))

    @staticmethod
    def _render(payload):
        report = payload["cutoffs"][payload["primary_cutoff"]]
        lines = [
            "ODDS COVERAGE FOUNDATION v1",
            "",
            f"Date: {payload['date']}  Days: {payload['days']}  Cutoff: {payload['primary_cutoff']}",
            f"Fixtures: {report['total_fixtures']}",
            "",
        ]
        def add(label, metric):
            lines.append(f"{label:<20} {metric['count']:>6}  {metric['percentage']:>7.3f}%")
        add("Any source", report["any_source"])
        for provider, metric in report["provider_coverage"].items():
            add(f"Source: {provider}", metric)
        for label, market in (
            ("1X2", "MATCH_WINNER_1X2"),
            ("OU2.5", "TOTAL_GOALS_25"),
            ("BTTS", "BTTS"),
            ("OU1.5", "TOTAL_GOALS_15"),
            ("OU3.5", "TOTAL_GOALS_35"),
            ("Asian Handicap", "ASIAN_HANDICAP"),
            ("Double Chance", "DOUBLE_CHANCE"),
        ):
            add(label, report["markets"][market])
        for label in ("CORE_3", "GOAL_MARKETS", "FULL_V1"):
            add(label, report["combinations"][label])
        lines.extend(("", "MODEL READINESS"))
        for label, metric in report["model_readiness"].items():
            add(label, metric)
        lines.extend(("", "CUTOFF CORE_3 COVERAGE"))
        for cutoff, cutoff_report in payload["cutoffs"].items():
            add(cutoff, cutoff_report["combinations"]["CORE_3"])
        lines.extend(("", "PRIMARY BLOCKERS"))
        blockers = sorted(
            report["failure_reasons"].items(),
            key=lambda item: (-item[1]["count"], item[0]),
        )
        for label, metric in blockers:
            if metric["count"]:
                add(label, metric)
        lines.extend(("", "SOURCE DIAGNOSTICS"))
        for source, diagnostics in payload["source_diagnostics"].items():
            for row in diagnostics:
                lines.append(
                    f"{source} {row['date']}: {row['status']} "
                    f"events={row['events']} safe={row['safe_matches']} quotes={row['quotes']}"
                    + (f" reason={row.get('reason')}" if row.get("reason") else "")
                )
        return "\n".join(lines)
