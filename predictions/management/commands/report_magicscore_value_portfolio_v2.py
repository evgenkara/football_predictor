"""Read-only retrospective all-supported-market singles + two-leg challengers."""

from django.core.management.base import BaseCommand
from predictions.services.model_arena import value_router_v1_shadow as source
from predictions.services.model_arena.value_portfolio_v2 import (
    prepare, replay, describe,
)


class Command(BaseCommand):
    help = "Read-only cross-market hybrid singles and two-leg portfolio replay"

    def handle(self, *args, **options):
        freeze = source.load_freeze()  # Validate frozen source and upstream identities.
        candidates = source.read_jsonl(source.CANDIDATE_PATH)
        settlements = source.read_jsonl(source.SETTLEMENT_PATH)
        rows, skipped = prepare(candidates, settlements, expected_freeze=source.EXPECTED_FREEZE_SHA256)
        self.stdout.write("MAGICSCORE CROSS-MARKET VALUE PORTFOLIO — RETROSPECTIVE REPLAY")
        self.stdout.write(f"Source: value_router_v1 | SHA={source.EXPECTED_FREEZE_SHA256}")
        self.stdout.write(f"Frozen at: {freeze['frozen_at']}")
        self.stdout.write(f"Raw candidates={len(candidates)} settlements={len(settlements)} eligible={len(rows)}")
        self.stdout.write(f"Excluded: {dict(sorted(skipped.items()))}")
        self.stdout.write("All supported sides: 1X2 H/D/A, OU25 Over/Under, BTTS Yes/No")
        self.stdout.write("Bookmakers >=2. Singles >=threshold; paired legs 1.40..threshold (exclusive).")
        self.stdout.write("Two legs only, combined odds >=2.00, same Kyiv match day, <=6h gap in decisions.")
        self.stdout.write("Profit: flat 1 unit per bet; both-VOID refunded; one VOID repriced as surviving single. Results never enter selection.")
        for name, arms in replay(rows).items():
            self.stdout.write("\n" + name)
            for arm, bets in arms.items():
                self.stdout.write(describe(arm.upper(), bets))
            self.stdout.write("BY MARKET (SINGLES ONLY)")
            for market in ("1X2", "OU25", "BTTS"):
                selected = [b for b in arms["singles"] if b["markets"][0] == market]
                self.stdout.write(describe(market, selected))
        self.stdout.write("\nNO MODEL-BASED EV: calibrated p unavailable from this frozen source.")
        self.stdout.write("REPLAY ONLY: not independent prospective evidence, not live picks.")
        self.stdout.write("Matrix odds are historical references, not bookmaker-executable prices.")
        self.stdout.write("No database writes, provider HTTP, product promotion, or Telegram sends.")
