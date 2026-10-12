from django.core.management.base import BaseCommand
from django.utils import timezone

from predictions.services.official_picks import (
    MIN_ODDS,
    MAX_ODDS_AGE_HOURS,
    SELECTION_VERSION,
    select_official_picks,
)


class Command(BaseCommand):
    help = "Preview or create prospective Official Magicscore Picks"

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Persist eligible Official Picks",
        )

    def handle(self, *args, **options):
        commit = options["commit"]
        now = timezone.now()

        result = select_official_picks(
            commit=commit,
            now=now,
        )

        self.stdout.write(
            f"mode: {'COMMIT' if commit else 'PREVIEW'}"
        )
        self.stdout.write(
            f"selection_version: {SELECTION_VERSION}"
        )
        self.stdout.write(f"as_of: {now.isoformat()}")
        self.stdout.write(f"min_odds: {MIN_ODDS:.2f}")
        self.stdout.write(
            f"max_odds_age_hours: {MAX_ODDS_AGE_HOURS:.1f}"
        )
        self.stdout.write(f"scanned: {result['scanned']}")

        self.stdout.write("reasons:")
        for reason, count in result["reasons"].items():
            self.stdout.write(f"  {reason}: {count}")

        self.stdout.write(
            f"eligible: {len(result['eligible'])}"
        )

        for item in result["eligible"]:
            snapshot = item["prediction_snapshot"]

            self.stdout.write(
                "  PICK "
                f"match={snapshot.match_id} "
                f"snapshot={snapshot.pk} "
                f"outcome={item['selected_outcome']} "
                f"p={item['model_probability']:.4f} "
                f"market={item['market_fair_probability']:.4f} "
                f"edge={item['edge']:+.4f} "
                f"odds={item['bookmaker_odds']:.3f} "
                f"books={item['bookmaker_count']} "
                f"odds_age={item['odds_age_hours']:.2f}h"
            )

        if commit:
            self.stdout.write(
                self.style.SUCCESS(
                    f"created: {len(result['created'])}"
                )
            )
        else:
            self.stdout.write(
                "No database changes made. "
                "Use --commit to create picks."
            )
