"""Finalize completed Kyiv days for all frozen prospective M12 policies."""

from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.m12_shadow import POLICIES, collect


class Command(BaseCommand):
    help = "Snapshot live M12 status and append immutable selections for completed days."

    def add_arguments(self, parser):
        parser.add_argument("--m12-root", default="artifacts/model_arena/daily_selector_m12_v1")
        parser.add_argument("--m10-root", default="artifacts/model_arena/market_residual_m10_v1")
        parser.add_argument("--candidate-root", default="artifacts/model_arena/candidate_outcome_v2")

    def handle(self, *args, **options):
        root = Path(options["m12_root"]).expanduser().resolve()
        m10 = Path(options["m10_root"]).expanduser().resolve()
        candidate = Path(options["candidate_root"]).expanduser().resolve()
        live, new_days, days, selections = collect(root, m10, candidate, datetime.now(timezone.utc))
        self.stdout.write("MAGICSCORE M12 PROSPECTIVE DAILY SHADOW COLLECTOR")
        self.stdout.write(f"LIVE / NOT FINALIZED: {live['local_date']}")
        self.stdout.write(f"Current PRIMARY rich matches: {live['rich_primary_matches']}")
        self.stdout.write("Live policies: " + " ".join(f"{name}={live['policy_counts'][name]}" for name in POLICIES))
        self.stdout.write(f"New finalized days: {new_days or 'none'}")
        self.stdout.write(f"Finalized days total: {len(days)}; selection rows: {len(selections)}")
