import numpy as np

from django.core.management.base import BaseCommand

from sklearn.metrics import log_loss

from football.models import Match
from football.services.poisson import PoissonPredictor


DECAYS = [
    1.00,
    0.98,
    0.95,
    0.92,
    0.90,
]

CLASSES = [
    "A",
    "D",
    "H",
]


class Command(BaseCommand):

    help = "Compare Poisson decay factors"

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--season",
            type=int,
            required=True,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        tournament_id = (
            options["tournament"]
        )

        season_id = (
            options["season"]
        )

        matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    tournament_id
                ),
                season__sofascore_id=(
                    season_id
                ),
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .select_related(
                "home_team",
                "away_team",
            )
            .order_by(
                "start_timestamp"
            )
        )

        actual = []

        probabilities = {
            decay: []
            for decay in DECAYS
        }

        for index, match in enumerate(
            matches,
            start=1,
        ):

            if (
                match.home_score
                > match.away_score
            ):
                label = "H"

            elif (
                match.home_score
                < match.away_score
            ):
                label = "A"

            else:
                label = "D"

            actual.append(label)

            for decay in DECAYS:

                predictor = PoissonPredictor(
                    tournament_id=(
                        tournament_id
                    ),
                    decay=decay,
                )

                result = predictor.predict(
                    match
                )

                probabilities[
                    decay
                ].append([
                    result["p_away"],
                    result["p_draw"],
                    result["p_home"],
                ])

            if index % 50 == 0:
                self.stdout.write(
                    f"Processed "
                    f"{index}/"
                    f"{len(matches)}"
                )

        self.stdout.write("")
        self.stdout.write(
            "=" * 60
        )
        self.stdout.write(
            "POISSON DECAY TUNING"
        )
        self.stdout.write(
            "=" * 60
        )

        self.stdout.write(
            f"{'DECAY':>10s} "
            f"{'LOGLOSS':>12s}"
        )

        self.stdout.write(
            "-" * 60
        )

        best_decay = None
        best_loss = float("inf")

        for decay in DECAYS:

            loss = log_loss(
                actual,
                np.asarray(
                    probabilities[
                        decay
                    ]
                ),
                labels=CLASSES,
            )

            self.stdout.write(
                f"{decay:10.2f} "
                f"{loss:12.4f}"
            )

            if loss < best_loss:
                best_loss = loss
                best_decay = decay

        self.stdout.write("")
        self.stdout.write(
            f"BEST DECAY: "
            f"{best_decay:.2f}"
        )

        self.stdout.write(
            f"BEST LOG LOSS: "
            f"{best_loss:.4f}"
        )
