import numpy as np

from django.core.management.base import BaseCommand
from sklearn.metrics import log_loss

from football.models import Match
from football.services.poisson import (
    PoissonPredictor,
)
from football.services.dixon_coles import (
    adjust_1x2,
)


CLASSES = [
    "A",
    "D",
    "H",
]


RHO_VALUES = [
    0.00,
    -0.03,
    -0.06,
    -0.09,
    -0.12,
    -0.15,
    -0.18,
]


class Command(BaseCommand):

    help = "Tune Dixon-Coles rho on development season"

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

        matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    options["tournament"]
                ),
                season__sofascore_id=(
                    options["season"]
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

        predictor = PoissonPredictor(
            tournament_id=(
                options["tournament"]
            )
        )

        actual = []

        predictions = {
            rho: []
            for rho in RHO_VALUES
        }

        draw_probabilities = {
            rho: []
            for rho in RHO_VALUES
        }

        for index, match in enumerate(
            matches,
            start=1,
        ):

            result = predictor.predict(
                match
            )

            if result is None:
                continue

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

            actual.append(
                label
            )

            for rho in RHO_VALUES:

                dc = adjust_1x2(
                    lambda_home=result[
                        "lambda_home"
                    ],
                    lambda_away=result[
                        "lambda_away"
                    ],
                    p_home=result[
                        "p_home"
                    ],
                    p_draw=result[
                        "p_draw"
                    ],
                    p_away=result[
                        "p_away"
                    ],
                    rho=rho,
                )

                predictions[rho].append([
                    dc["p_away"],
                    dc["p_draw"],
                    dc["p_home"],
                ])

                draw_probabilities[
                    rho
                ].append(
                    dc["p_draw"]
                )

            if index % 50 == 0:
                self.stdout.write(
                    f"Processed "
                    f"{index}/"
                    f"{len(matches)}"
                )

        self.stdout.write("")
        self.stdout.write(
            "=" * 70
        )
        self.stdout.write(
            "DIXON-COLES RHO TUNING"
        )
        self.stdout.write(
            "=" * 70
        )

        self.stdout.write(
            f"{'RHO':>8s} "
            f"{'LOGLOSS':>10s} "
            f"{'AVG P(D)':>10s}"
        )

        self.stdout.write(
            "-" * 70
        )

        best_rho = None
        best_loss = float(
            "inf"
        )

        for rho in RHO_VALUES:

            probs = np.asarray(
                predictions[rho]
            )

            loss = log_loss(
                actual,
                probs,
                labels=CLASSES,
            )

            avg_draw = np.mean(
                draw_probabilities[
                    rho
                ]
            )

            self.stdout.write(
                f"{rho:8.2f} "
                f"{loss:10.4f} "
                f"{avg_draw:10.4f}"
            )

            if loss < best_loss:
                best_loss = loss
                best_rho = rho

        self.stdout.write("")
        self.stdout.write(
            f"BEST RHO: {best_rho:.2f}"
        )

        self.stdout.write(
            f"BEST LOG LOSS: "
            f"{best_loss:.4f}"
        )
