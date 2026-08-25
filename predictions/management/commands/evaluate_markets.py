import numpy as np

from django.core.management.base import BaseCommand

from football.models import Match
from football.services.poisson import PoissonPredictor


def binary_log_loss(
    y_true,
    probabilities,
):
    eps = 1e-15

    y_true = np.asarray(
        y_true,
        dtype=float,
    )

    probabilities = np.clip(
        np.asarray(
            probabilities,
            dtype=float,
        ),
        eps,
        1 - eps,
    )

    return -np.mean(
        y_true * np.log(
            probabilities
        )
        + (
            1 - y_true
        ) * np.log(
            1 - probabilities
        )
    )


def brier_score(
    y_true,
    probabilities,
):
    y_true = np.asarray(
        y_true,
        dtype=float,
    )

    probabilities = np.asarray(
        probabilities,
        dtype=float,
    )

    return np.mean(
        (
            probabilities
            - y_true
        ) ** 2
    )


class Command(BaseCommand):

    help = (
        "Evaluate Poisson betting markets "
        "across seasons"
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

        market_definitions = {
            "Over 1.5": (
                lambda m:
                    int(
                        (
                            m.home_score
                            + m.away_score
                        ) > 1.5
                    ),
                "p_over_1_5",
            ),

            "Over 2.5": (
                lambda m:
                    int(
                        (
                            m.home_score
                            + m.away_score
                        ) > 2.5
                    ),
                "p_over_2_5",
            ),

            "Over 3.5": (
                lambda m:
                    int(
                        (
                            m.home_score
                            + m.away_score
                        ) > 3.5
                    ),
                "p_over_3_5",
            ),

            "BTTS": (
                lambda m:
                    int(
                        m.home_score > 0
                        and
                        m.away_score > 0
                    ),
                "p_btts",
            ),

            "Home > 0.5": (
                lambda m:
                    int(
                        m.home_score > 0.5
                    ),
                "p_home_over_0_5",
            ),

            "Home > 1.5": (
                lambda m:
                    int(
                        m.home_score > 1.5
                    ),
                "p_home_over_1_5",
            ),

            "Away > 0.5": (
                lambda m:
                    int(
                        m.away_score > 0.5
                    ),
                "p_away_over_0_5",
            ),

            "Away > 1.5": (
                lambda m:
                    int(
                        m.away_score > 1.5
                    ),
                "p_away_over_1_5",
            ),
        }

        all_results = {}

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
                .select_related(
                    "home_team",
                    "away_team",
                )
                .order_by(
                    "start_timestamp"
                )
            )

            storage = {
                name: {
                    "actual": [],
                    "prob": [],
                }
                for name
                in market_definitions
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

                for (
                    market_name,
                    (
                        target_function,
                        probability_key,
                    ),
                ) in market_definitions.items():

                    storage[
                        market_name
                    ][
                        "actual"
                    ].append(
                        target_function(
                            match
                        )
                    )

                    storage[
                        market_name
                    ][
                        "prob"
                    ].append(
                        result[
                            probability_key
                        ]
                    )

                if index % 50 == 0:
                    self.stdout.write(
                        f"Season {season_id}: "
                        f"{index}/{len(matches)}"
                    )

            season_results = {}

            for (
                market_name,
                data,
            ) in storage.items():

                actual = np.asarray(
                    data["actual"]
                )

                probs = np.asarray(
                    data["prob"]
                )

                rate = float(
                    np.mean(actual)
                )

                model_ll = (
                    binary_log_loss(
                        actual,
                        probs,
                    )
                )

                baseline_probs = (
                    np.full(
                        len(actual),
                        rate,
                    )
                )

                baseline_ll = (
                    binary_log_loss(
                        actual,
                        baseline_probs,
                    )
                )

                model_brier = (
                    brier_score(
                        actual,
                        probs,
                    )
                )

                baseline_brier = (
                    brier_score(
                        actual,
                        baseline_probs,
                    )
                )

                predictions = (
                    probs >= 0.5
                ).astype(int)

                model_accuracy = (
                    np.mean(
                        predictions
                        == actual
                    )
                )

                majority = int(
                    rate >= 0.5
                )

                baseline_accuracy = (
                    np.mean(
                        actual
                        == majority
                    )
                )

                season_results[
                    market_name
                ] = {
                    "rate": rate,
                    "ll": model_ll,
                    "base_ll":
                        baseline_ll,
                    "ll_gain":
                        baseline_ll
                        - model_ll,
                    "brier":
                        model_brier,
                    "base_brier":
                        baseline_brier,
                    "accuracy":
                        model_accuracy,
                    "base_accuracy":
                        baseline_accuracy,
                }

            all_results[
                season_id
            ] = season_results

        # =========================================
        # PER-SEASON RESULTS
        # =========================================

        for season_id in season_ids:

            self.stdout.write("")
            self.stdout.write(
                "=" * 100
            )

            self.stdout.write(
                f"SEASON {season_id}"
            )

            self.stdout.write(
                "=" * 100
            )

            self.stdout.write(
                f"{'MARKET':18s} "
                f"{'RATE':>7s} "
                f"{'LL':>8s} "
                f"{'BASE':>8s} "
                f"{'GAIN':>8s} "
                f"{'BRIER':>8s} "
                f"{'ACC':>8s} "
                f"{'BASE A':>8s}"
            )

            self.stdout.write(
                "-" * 100
            )

            for (
                market_name,
                values,
            ) in all_results[
                season_id
            ].items():

                self.stdout.write(
                    f"{market_name:18s} "
                    f"{values['rate']:7.4f} "
                    f"{values['ll']:8.4f} "
                    f"{values['base_ll']:8.4f} "
                    f"{values['ll_gain']:8.4f} "
                    f"{values['brier']:8.4f} "
                    f"{values['accuracy']:8.4f} "
                    f"{values['base_accuracy']:8.4f}"
                )

        # =========================================
        # STABILITY SUMMARY
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "CROSS-SEASON STABILITY"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"{'MARKET':18s} "
            f"{'AVG GAIN':>10s} "
            f"{'MIN GAIN':>10s} "
            f"{'POSITIVE':>10s}"
        )

        self.stdout.write(
            "-" * 100
        )

        for market_name in (
            market_definitions.keys()
        ):

            gains = [
                all_results[
                    season_id
                ][
                    market_name
                ][
                    "ll_gain"
                ]
                for season_id
                in season_ids
            ]

            positive = sum(
                gain > 0
                for gain in gains
            )

            self.stdout.write(
                f"{market_name:18s} "
                f"{np.mean(gains):10.4f} "
                f"{np.min(gains):10.4f} "
                f"{positive:5d}/{len(gains):4d}"
            )
