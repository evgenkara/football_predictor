"""Preview the quota-aware v1.1 capture queue."""

import json
from datetime import date, datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.odds_foundation.operations import KYIV, build_operational_report


class Command(BaseCommand):
    help = "Plan canonical odds target captures; never calls a provider."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Europe/Kyiv date (YYYY-MM-DD); defaults to today")
        parser.add_argument("--days", type=int, default=1)
        parser.add_argument("--max-requests", type=int)
        parser.add_argument("--provider", choices=("api_football", "oddspapi", "beton", "all"), default="api_football")
        parser.add_argument("--output")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--beton-history-root", default="cache/beton_altenar/history")

    def handle(self, *args, **options):
        try:
            target = date.fromisoformat(options["date"]) if options["date"] else datetime.now(KYIV).date()
        except ValueError as exc:
            raise CommandError("--date must be YYYY-MM-DD") from exc
        if options["max_requests"] is not None and options["max_requests"] < 0:
            raise CommandError("--max-requests must be >= 0")
        report = build_operational_report(
            start_date=target, days=options["days"], now=datetime.now(KYIV),
            beton_history_root=options["beton_history_root"],
            max_requests=options["max_requests"],
        )
        payload = report["capture_plan"] | {"date": target.isoformat(), "provider": options["provider"]}
        rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        if options["output"]:
            path = Path(options["output"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered, encoding="utf-8")
        if options["json"]:
            self.stdout.write(rendered)
        else:
            self.stdout.write(
                f"ODDS CAPTURE PLAN v1.1 (offline)\n"
                f"Required requests today: {payload['required_requests_today']}\n"
                f"Planned: {payload['planned_requests']}  affordable targets: {payload['targets_affordable']}  "
                f"deferred: {payload['targets_deferred']}\n"
                f"Quota remaining: {payload['quota']['quota_remaining']}"
            )
