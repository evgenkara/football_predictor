from django.core.management.base import BaseCommand

from predictions.services.express_shadow import (
    MIN_ODDS,
    STRATEGIES,
    TIMEZONE_NAME,
    select_shadow_expresses,
)


class Command(BaseCommand):
    help = (
        "Preview or persist prospective "
        "Magicscore shadow express experiments"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help=(
                "Persist frozen shadow express picks"
            ),
        )

    def handle(self, *args, **options):
        commit = options["commit"]

        result = select_shadow_expresses(
            commit=commit,
        )

        self.stdout.write(
            "MAGICSCORE EXPRESS SHADOW TRACKER"
        )
        self.stdout.write("=" * 100)

        self.stdout.write(
            "mode: "
            + (
                "COMMIT"
                if commit
                else "PREVIEW"
            )
        )

        self.stdout.write(
            f"as_of: {result['now'].isoformat()}"
        )

        self.stdout.write(
            f"timezone: {TIMEZONE_NAME}"
        )

        self.stdout.write(
            f"minimum leg odds: {MIN_ODDS:.2f}"
        )

        self.stdout.write(
            "pairing: same-day sequential"
        )

        self.stdout.write(
            "telegram delivery: DISABLED"
        )

        for strategy_name in STRATEGIES:
            data = result["results"][
                strategy_name
            ]

            strategy = data["strategy"]

            self.stdout.write("")
            self.stdout.write(
                "=" * 100
            )

            confidence_rule = (
                f"confidence>="
                f"{strategy['min_confidence']:.3f}"
            )

            if (
                strategy.get(
                    "max_confidence"
                )
                is not None
            ):
                confidence_rule += (
                    f" and confidence<"
                    f"{strategy['max_confidence']:.3f}"
                )

            if (
                strategy.get(
                    "market_draw_max"
                )
                is not None
            ):
                confidence_rule += (
                    f" and market_P(D)<"
                    f"{strategy['market_draw_max']:.3f}"
                )

            if strategy.get("allowed_outcomes"):
                confidence_rule += (
                    " and outcomes="
                    + "/".join(
                        strategy[
                            "allowed_outcomes"
                        ]
                    )
                )

            self.stdout.write(
                f"{strategy_name} | "
                f"version="
                f"{strategy['selection_version']} | "
                f"{confidence_rule}"
            )

            self.stdout.write(
                "=" * 100
            )

            self.stdout.write(
                f"scanned: {data['scanned']}"
            )

            self.stdout.write("reasons:")

            if data["reasons"]:
                for reason, count in (
                    data["reasons"].items()
                ):
                    self.stdout.write(
                        f"  {reason}: {count}"
                    )
            else:
                self.stdout.write(
                    "  none"
                )

            if data.get(
                "single_selection_version"
            ):
                self.stdout.write(
                    "single selector: "
                    f"{data['single_selection_version']}"
                )

                self.stdout.write(
                    "currently qualifying singles: "
                    f"{len(data['evaluated_candidates'])}"
                )

                self.stdout.write(
                    "pair-ready frozen/preview pool: "
                    f"{len(data['candidates'])}"
                )

                if commit:
                    self.stdout.write(
                        self.style.SUCCESS(
                            "new frozen singles: "
                            f"{len(data['created_singles'])}"
                        )
                    )
            else:
                self.stdout.write(
                    "eligible legs: "
                    f"{len(data['candidates'])}"
                )

            for leg in data["candidates"]:
                snapshot = (
                    leg[
                        "prediction_snapshot"
                    ]
                )

                self.stdout.write(
                    "  LEG "
                    f"snapshot={snapshot.pk} "
                    f"match={snapshot.match_id} "
                    f"kickoff="
                    f"{snapshot.kickoff.isoformat()} "
                    f"outcome="
                    f"{leg['selected_outcome']} "
                    f"conf="
                    f"{snapshot.confidence:.4f} "
                    f"odds="
                    f"{leg['bookmaker_odds']:.3f} "
                    f"EV="
                    f"{leg['expected_value']:+.4f}"
                )

            self.stdout.write(
                f"selected pairs: "
                f"{len(data['pairs'])}"
            )

            for index, pair in enumerate(
                data["pairs"],
                start=1,
            ):
                first = pair["first"]
                second = pair["second"]

                self.stdout.write(
                    f"  EXPRESS {index}: "
                    f"{pair['local_day']} | "
                    f"snapshot="
                    f"{first['prediction_snapshot'].pk} "
                    f"{first['selected_outcome']}@"
                    f"{first['bookmaker_odds']:.2f}"
                    " + "
                    f"snapshot="
                    f"{second['prediction_snapshot'].pk} "
                    f"{second['selected_outcome']}@"
                    f"{second['bookmaker_odds']:.2f}"
                    " | combined="
                    f"{pair['combined_odds']:.3f} "
                    f"EV="
                    f"{pair['combined_expected_value']:+.3f}"
                )

            if commit:
                self.stdout.write(
                    self.style.SUCCESS(
                        "created: "
                        f"{len(data['created'])}"
                    )
                )

        if not commit:
            self.stdout.write("")
            self.stdout.write(
                "PREVIEW ONLY — no database changes."
            )
