from django.core.management.base import BaseCommand
from django.utils import timezone

from predictions.services.official_picks import (
    MAX_ODDS_AGE_HOURS,
    MIN_ODDS,
)

from predictions.services.official_picks_v2 import (
    MIN_SIGNAL_CONFIDENCE,
    SELECTION_VERSION,
    select_official_picks,
)


class Command(BaseCommand):

    help = (
        "Preview or create Magicscore "
        "Official Picks V2"
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--commit",
            action="store_true",
            help=(
                "Persist eligible "
                "Official Picks V2"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        commit = options[
            "commit"
        ]

        now = timezone.now()

        result = (
            select_official_picks(
                commit=commit,
                now=now,
            )
        )

        self.stdout.write(
            f"mode: "
            f"{'COMMIT' if commit else 'PREVIEW'}"
        )

        self.stdout.write(
            f"selection_version: "
            f"{SELECTION_VERSION}"
        )

        self.stdout.write(
            f"as_of: "
            f"{now.isoformat()}"
        )

        self.stdout.write(
            f"min_confidence: "
            f"{MIN_SIGNAL_CONFIDENCE:.3f}"
        )

        self.stdout.write(
            f"min_odds: "
            f"{MIN_ODDS:.2f}"
        )

        self.stdout.write(
            f"max_odds_age_hours: "
            f"{MAX_ODDS_AGE_HOURS:.1f}"
        )

        self.stdout.write(
            f"scanned: "
            f"{result['scanned']}"
        )

        self.stdout.write(
            "reasons:"
        )

        for reason, count in (
            result[
                "reasons"
            ].items()
        ):
            self.stdout.write(
                f"  {reason}: "
                f"{count}"
            )

        self.stdout.write(
            f"eligible: "
            f"{len(result['eligible'])}"
        )

        for item in result[
            "eligible"
        ]:

            snapshot = item[
                "prediction_snapshot"
            ]

            self.stdout.write(
                "  PICK "
                f"match="
                f"{snapshot.match_id} "
                f"snapshot="
                f"{snapshot.pk} "
                f"tier="
                f"{item['signal_tier']} "
                f"outcome="
                f"{item['selected_outcome']} "
                f"p="
                f"{item['model_probability']:.4f} "
                f"market="
                f"{item['market_fair_probability']:.4f} "
                f"edge="
                f"{item['edge']:+.4f} "
                f"odds="
                f"{item['bookmaker_odds']:.3f} "
                f"books="
                f"{item['bookmaker_count']} "
                f"odds_age="
                f"{item['odds_age_hours']:.2f}h "
                f"late_odds="
                f"{item['odds_captured_after_prediction']}"
            )

        if commit:

            self.stdout.write(
                self.style.SUCCESS(
                    f"created: "
                    f"{len(result['created'])}"
                )
            )

        else:

            self.stdout.write(
                "No database changes made. "
                "Use --commit to create V2 picks."
            )
