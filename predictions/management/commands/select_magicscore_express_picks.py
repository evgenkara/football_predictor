from django.core.management.base import (
    BaseCommand,
)
from django.utils import timezone

from predictions.services.express_picks import (
    MAX_EXPRESSES_PER_RUN,
    MAX_LEG_ODDS,
    MIN_COMBINED_ODDS,
    MIN_LEG_ODDS,
    SELECTION_VERSION,
    select_express_picks,
)


class Command(BaseCommand):
    help = (
        "Preview or create Magicscore "
        "two-leg express picks"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Persist selected express picks",
        )

        parser.add_argument(
            "--max-picks",
            type=int,
            default=MAX_EXPRESSES_PER_RUN,
        )

    def handle(self, *args, **options):
        now = timezone.now()
        commit = options["commit"]

        result = select_express_picks(
            commit=commit,
            now=now,
            max_picks=options["max_picks"],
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
            f"as_of: {now.isoformat()}"
        )

        self.stdout.write(
            f"leg_odds: "
            f"{MIN_LEG_ODDS:.2f} <= odds "
            f"< {MAX_LEG_ODDS:.2f}"
        )

        self.stdout.write(
            f"min_combined_odds: "
            f"{MIN_COMBINED_ODDS:.2f}"
        )

        self.stdout.write(
            f"scanned: {result['scanned']}"
        )

        self.stdout.write("reasons:")

        for reason, count in (
            result["reasons"].items()
        ):
            self.stdout.write(
                f"  {reason}: {count}"
            )

        self.stdout.write(
            f"eligible legs: "
            f"{len(result['candidates'])}"
        )

        for leg in result["candidates"]:
            snapshot = (
                leg["prediction_snapshot"]
            )

            self.stdout.write(
                "  LEG "
                f"match={snapshot.match_id} "
                f"snapshot={snapshot.pk} "
                f"outcome="
                f"{leg['selected_outcome']} "
                f"p="
                f"{leg['model_probability']:.4f} "
                f"odds="
                f"{leg['bookmaker_odds']:.3f} "
                f"edge="
                f"{leg['edge']:+.4f} "
                f"EV="
                f"{leg['expected_value']:+.4f}"
            )

        self.stdout.write(
            f"possible pairs: "
            f"{len(result['all_pairs'])}"
        )

        self.stdout.write(
            f"selected pairs: "
            f"{len(result['selected_pairs'])}"
        )

        for index, pair in enumerate(
            result["selected_pairs"],
            start=1,
        ):
            first = pair["first"]
            second = pair["second"]

            self.stdout.write(
                f"  EXPRESS {index}: "
                f"match={first['match_id']} "
                f"{first['selected_outcome']}@"
                f"{first['bookmaker_odds']:.2f}"
                " + "
                f"match={second['match_id']} "
                f"{second['selected_outcome']}@"
                f"{second['bookmaker_odds']:.2f}"
                " | "
                f"combined="
                f"{pair['combined_odds']:.3f} "
                f"p_est="
                f"{pair['combined_model_probability']:.3f} "
                f"EV="
                f"{pair['combined_expected_value']:+.3f}"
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
                "Use --commit only after review."
            )
