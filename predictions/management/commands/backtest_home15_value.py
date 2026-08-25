import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand


THRESHOLDS = [
    -999.0,   # all matches
    0.00,
    0.025,
    0.05,
    0.075,
    0.10,
]


def binary_log_loss(
    actual,
    probability,
):
    probability = np.clip(
        np.asarray(
            probability,
            dtype=float,
        ),
        1e-15,
        1 - 1e-15,
    )

    actual = np.asarray(
        actual,
        dtype=float,
    )

    return -np.mean(
        actual
        * np.log(probability)
        +
        (1 - actual)
        * np.log(
            1 - probability
        )
    )


def brier(
    actual,
    probability,
):
    return np.mean(
        (
            np.asarray(probability)
            - np.asarray(actual)
        ) ** 2
    )


class Command(BaseCommand):

    help = (
        "Backtest Home Team Over 1.5 "
        "value against Pinnacle closing odds"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--dataset",
            default=(
                "datasets/"
                "home15_pinnacle_2026.csv"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):

        df = pd.read_csv(
            options["dataset"]
        )

        if df.empty:

            self.stdout.write(
                "Dataset is empty."
            )
            return

        # =========================================
        # MODEL VS MARKET FORECAST QUALITY
        # =========================================

        model_ll = binary_log_loss(
            df["actual"],
            df["model_probability"],
        )

        market_ll = binary_log_loss(
            df["actual"],
            df[
                "market_fair_probability"
            ],
        )

        model_brier = brier(
            df["actual"],
            df["model_probability"],
        )

        market_brier = brier(
            df["actual"],
            df[
                "market_fair_probability"
            ],
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 92
        )

        self.stdout.write(
            "HOME TEAM OVER 1.5 — "
            "PINNACLE CLOSING BACKTEST"
        )

        self.stdout.write(
            "=" * 92
        )

        self.stdout.write(
            f"Matches:              "
            f"{len(df)}"
        )

        self.stdout.write(
            f"Actual event rate:    "
            f"{df['actual'].mean():.4f}"
        )

        self.stdout.write("")
        self.stdout.write(
            "PROBABILITY QUALITY"
        )

        self.stdout.write(
            "-" * 92
        )

        self.stdout.write(
            f"Model log loss:       "
            f"{model_ll:.4f}"
        )

        self.stdout.write(
            f"Pinnacle fair LL:     "
            f"{market_ll:.4f}"
        )

        self.stdout.write(
            f"LL advantage:         "
            f"{market_ll - model_ll:+.4f}"
        )

        self.stdout.write("")

        self.stdout.write(
            f"Model Brier:          "
            f"{model_brier:.4f}"
        )

        self.stdout.write(
            f"Pinnacle fair Brier:  "
            f"{market_brier:.4f}"
        )

        self.stdout.write(
            f"Brier advantage:      "
            f"{market_brier - model_brier:+.4f}"
        )

        self.stdout.write("")
        self.stdout.write(
            f"Mean model P:         "
            f"{df['model_probability'].mean():.4f}"
        )

        self.stdout.write(
            f"Mean market fair P:   "
            f"{df['market_fair_probability'].mean():.4f}"
        )

        self.stdout.write(
            f"Mean edge:            "
            f"{df['edge'].mean():+.4f}"
        )

        # =========================================
        # VALUE BETTING
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "VALUE BETS — FLAT 1 UNIT"
        )

        self.stdout.write(
            "-" * 92
        )

        self.stdout.write(
            f"{'MIN EV':>9s} "
            f"{'BETS':>7s} "
            f"{'WINS':>7s} "
            f"{'WIN%':>8s} "
            f"{'AVG ODDS':>10s} "
            f"{'EXP EV':>9s} "
            f"{'PROFIT':>10s} "
            f"{'ROI':>9s}"
        )

        self.stdout.write(
            "-" * 92
        )

        for threshold in THRESHOLDS:

            if threshold < -1:

                subset = df

                label = "ALL"

            else:

                subset = df[
                    df[
                        "expected_value"
                    ] >= threshold
                ]

                label = (
                    f"{threshold:.1%}"
                )

            bets = len(
                subset
            )

            if bets == 0:

                self.stdout.write(
                    f"{label:>9s} "
                    f"{0:7d}"
                )

                continue

            wins = int(
                subset[
                    "actual"
                ].sum()
            )

            win_rate = (
                wins / bets
            )

            average_odds = (
                subset[
                    "over_odds"
                ].mean()
            )

            average_expected_ev = (
                subset[
                    "expected_value"
                ].mean()
            )

            profit = (
                subset[
                    "unit_profit"
                ].sum()
            )

            roi = (
                profit / bets
            )

            self.stdout.write(
                f"{label:>9s} "
                f"{bets:7d} "
                f"{wins:7d} "
                f"{win_rate:8.4f} "
                f"{average_odds:10.3f} "
                f"{average_expected_ev:9.4f} "
                f"{profit:10.3f} "
                f"{roi:9.4f}"
            )

        # =========================================
        # EDGE BUCKETS
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "EDGE DISTRIBUTION"
        )

        self.stdout.write(
            "-" * 92
        )

        bins = [
            -1,
            0,
            0.025,
            0.05,
            0.075,
            0.10,
            1,
        ]

        labels = [
            "<0",
            "0-2.5%",
            "2.5-5%",
            "5-7.5%",
            "7.5-10%",
            "10%+",
        ]

        df["edge_bucket"] = pd.cut(
            df["edge"],
            bins=bins,
            labels=labels,
            right=False,
        )

        self.stdout.write(
            f"{'EDGE':>12s} "
            f"{'N':>7s} "
            f"{'MODEL P':>10s} "
            f"{'MARKET P':>10s} "
            f"{'ACTUAL':>10s}"
        )

        self.stdout.write(
            "-" * 92
        )

        for bucket in labels:

            subset = df[
                df[
                    "edge_bucket"
                ] == bucket
            ]

            if subset.empty:
                continue

            self.stdout.write(
                f"{bucket:>12s} "
                f"{len(subset):7d} "
                f"{subset['model_probability'].mean():10.4f} "
                f"{subset['market_fair_probability'].mean():10.4f} "
                f"{subset['actual'].mean():10.4f}"
            )
