import numpy as np

from django.core.management.base import BaseCommand

from football.models import Match
from football.services.poisson import (
    PoissonPredictor,
)


MARKETS = {
    "home_over_1_5": {
        "probability": "p_home_over_1_5",
        "target": lambda m:
            int(m.home_score > 1.5),
    },

    "home_over_0_5": {
        "probability": "p_home_over_0_5",
        "target": lambda m:
            int(m.home_score > 0.5),
    },

    "over_2_5": {
        "probability": "p_over_2_5",
        "target": lambda m:
            int(
                (
                    m.home_score
                    + m.away_score
                ) > 2.5
            ),
    },
}


BINS = [
    0.0,
    0.1,
    0.2,
    0.3,
    0.4,
    0.5,
    0.6,
    0.7,
    0.8,
    0.9,
    1.01,
]


class Command(BaseCommand):

    help = (
        "Analyse probability calibration "
        "for selected Poisson markets"
    )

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
            "--seasons",
            type=int,
            nargs="+",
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

        season_ids = (
            options["seasons"]
        )

        predictor = PoissonPredictor(
            tournament_id=tournament_id,
            decay=1.0,
        )

        storage = {
            market: {
                "probabilities": [],
                "targets": [],
            }
            for market in MARKETS
        }

        # ==========================================
        # COLLECT
        # ==========================================

        for season_id in season_ids:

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
                .order_by(
                    "start_timestamp"
                )
            )

            for index, match in enumerate(
                matches,
                start=1,
            ):

                prediction = (
                    predictor.predict(
                        match
                    )
                )

                if prediction is None:
                    continue

                for (
                    market_name,
                    config,
                ) in MARKETS.items():

                    probability = (
                        prediction[
                            config[
                                "probability"
                            ]
                        ]
                    )

                    target = (
                        config["target"](
                            match
                        )
                    )

                    storage[
                        market_name
                    ][
                        "probabilities"
                    ].append(
                        probability
                    )

                    storage[
                        market_name
                    ][
                        "targets"
                    ].append(
                        target
                    )

            self.stdout.write(
                f"Season {season_id}: "
                f"{len(matches)} matches"
            )

        # ==========================================
        # CALIBRATION
        # ==========================================

        for (
            market_name,
            data,
        ) in storage.items():

            probabilities = np.asarray(
                data["probabilities"]
            )

            targets = np.asarray(
                data["targets"]
            )

            self.stdout.write("")
            self.stdout.write(
                "=" * 78
            )

            self.stdout.write(
                market_name.upper()
            )

            self.stdout.write(
                "=" * 78
            )

            self.stdout.write(
                f"{'BIN':12s} "
                f"{'N':>6s} "
                f"{'AVG P':>10s} "
                f"{'ACTUAL':>10s} "
                f"{'DIFF':>10s}"
            )

            self.stdout.write(
                "-" * 78
            )

            ece = 0.0

            for lower, upper in zip(
                BINS[:-1],
                BINS[1:],
            ):

                mask = (
                    (probabilities >= lower)
                    &
                    (probabilities < upper)
                )

                count = int(
                    np.sum(mask)
                )

                if count == 0:
                    continue

                average_probability = (
                    float(
                        np.mean(
                            probabilities[
                                mask
                            ]
                        )
                    )
                )

                actual_rate = (
                    float(
                        np.mean(
                            targets[
                                mask
                            ]
                        )
                    )
                )

                difference = (
                    actual_rate
                    - average_probability
                )

                weight = (
                    count
                    / len(targets)
                )

                ece += (
                    weight
                    * abs(
                        difference
                    )
                )

                self.stdout.write(
                    f"{lower:.1f}-{upper:.1f} "
                    f"{count:6d} "
                    f"{average_probability:10.4f} "
                    f"{actual_rate:10.4f} "
                    f"{difference:+10.4f}"
                )

            self.stdout.write("")
            self.stdout.write(
                f"Matches: {len(targets)}"
            )

            self.stdout.write(
                f"Mean predicted: "
                f"{np.mean(probabilities):.4f}"
            )

            self.stdout.write(
                f"Actual rate:    "
                f"{np.mean(targets):.4f}"
            )

            self.stdout.write(
                f"ECE:            "
                f"{ece:.4f}"
            )
