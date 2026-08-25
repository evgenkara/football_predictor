import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand


DATASET = (
    "datasets/home15_pinnacle_2026.csv"
)


def binary_log_loss(
    y,
    p,
):
    y = np.asarray(
        y,
        dtype=float,
    )

    p = np.clip(
        np.asarray(
            p,
            dtype=float,
        ),
        1e-12,
        1 - 1e-12,
    )

    return -np.mean(
        y * np.log(p)
        +
        (1 - y)
        * np.log(1 - p)
    )


def metrics(
    df,
):
    if df.empty:
        return None

    actual = (
        df["actual"]
        .to_numpy(
            dtype=float
        )
    )

    model = (
        df["model_probability"]
        .to_numpy(
            dtype=float
        )
    )

    market = (
        df[
            "market_fair_probability"
        ]
        .to_numpy(
            dtype=float
        )
    )

    model_ll = binary_log_loss(
        actual,
        model,
    )

    market_ll = binary_log_loss(
        actual,
        market,
    )

    bets = df[
        df[
            "expected_value"
        ] > 0
    ]

    if len(bets):

        profit = (
            bets[
                "unit_profit"
            ].sum()
        )

        roi = (
            profit
            / len(bets)
        )

        win_rate = (
            bets[
                "actual"
            ].mean()
        )

    else:

        profit = 0.0
        roi = np.nan
        win_rate = np.nan

    return {
        "n":
            len(df),

        "actual":
            df[
                "actual"
            ].mean(),

        "model_p":
            df[
                "model_probability"
            ].mean(),

        "market_p":
            df[
                "market_fair_probability"
            ].mean(),

        "ll_adv":
            market_ll
            - model_ll,

        "bets":
            len(bets),

        "wins":
            int(
                bets[
                    "actual"
                ].sum()
            ),

        "win_rate":
            win_rate,

        "profit":
            profit,

        "roi":
            roi,
    }


class Command(BaseCommand):

    help = (
        "Analyse Home O1.5 value "
        "backtest stability over time"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--dataset",
            default=DATASET,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        df = pd.read_csv(
            options["dataset"]
        )

        df["kickoff"] = (
            pd.to_datetime(
                df["kickoff"],
                utc=True,
            )
        )

        df = df.sort_values(
            "kickoff"
        ).reset_index(
            drop=True
        )

        df["month"] = (
            df["kickoff"]
            .dt
            .to_period("M")
            .astype(str)
        )

        # ==========================================
        # MONTH BY MONTH
        # ==========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 120
        )

        self.stdout.write(
            "HOME O1.5 — "
            "TIME STABILITY"
        )

        self.stdout.write(
            "=" * 120
        )

        self.stdout.write(
            f"{'PERIOD':>10s} "
            f"{'N':>5s} "
            f"{'ACTUAL':>8s} "
            f"{'MODEL':>8s} "
            f"{'MARKET':>8s} "
            f"{'LL ADV':>9s} "
            f"{'BETS':>6s} "
            f"{'WINS':>6s} "
            f"{'WIN%':>8s} "
            f"{'PROFIT':>9s} "
            f"{'ROI':>9s}"
        )

        self.stdout.write(
            "-" * 120
        )

        for (
            month,
            group,
        ) in df.groupby(
            "month",
            sort=True,
        ):

            result = metrics(
                group
            )

            roi = (
                f"{result['roi']:.2%}"
                if not np.isnan(
                    result["roi"]
                )
                else "-"
            )

            win_rate = (
                f"{result['win_rate']:.3f}"
                if not np.isnan(
                    result["win_rate"]
                )
                else "-"
            )

            self.stdout.write(
                f"{month:>10s} "
                f"{result['n']:5d} "
                f"{result['actual']:8.3f} "
                f"{result['model_p']:8.3f} "
                f"{result['market_p']:8.3f} "
                f"{result['ll_adv']:+9.4f} "
                f"{result['bets']:6d} "
                f"{result['wins']:6d} "
                f"{win_rate:>8s} "
                f"{result['profit']:9.3f} "
                f"{roi:>9s}"
            )

        # ==========================================
        # CHRONOLOGICAL HALVES
        # ==========================================

        midpoint = (
            len(df) // 2
        )

        periods = {
            "FIRST_HALF":
                df.iloc[
                    :midpoint
                ],

            "SECOND_HALF":
                df.iloc[
                    midpoint:
                ],
        }

        self.stdout.write("")
        self.stdout.write(
            "=" * 120
        )

        self.stdout.write(
            "CHRONOLOGICAL HALVES"
        )

        self.stdout.write(
            "=" * 120
        )

        for (
            name,
            subset,
        ) in periods.items():

            result = metrics(
                subset
            )

            self.stdout.write("")
            self.stdout.write(
                name
            )

            self.stdout.write(
                f"Matches:        "
                f"{result['n']}"
            )

            self.stdout.write(
                f"Actual rate:    "
                f"{result['actual']:.4f}"
            )

            self.stdout.write(
                f"Model mean P:   "
                f"{result['model_p']:.4f}"
            )

            self.stdout.write(
                f"Market mean P:  "
                f"{result['market_p']:.4f}"
            )

            self.stdout.write(
                f"LL advantage:   "
                f"{result['ll_adv']:+.5f}"
            )

            self.stdout.write(
                f"EV>0 bets:      "
                f"{result['bets']}"
            )

            self.stdout.write(
                f"Profit:         "
                f"{result['profit']:+.3f}"
            )

            self.stdout.write(
                f"ROI:            "
                f"{result['roi']:+.2%}"
            )

        # ==========================================
        # CUMULATIVE EV>0
        # ==========================================

        bets = (
            df[
                df[
                    "expected_value"
                ] > 0
            ]
            .copy()
            .reset_index(
                drop=True
            )
        )

        bets[
            "cumulative_profit"
        ] = (
            bets[
                "unit_profit"
            ]
            .cumsum()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 120
        )

        self.stdout.write(
            "EV > 0 CUMULATIVE"
        )

        self.stdout.write(
            "=" * 120
        )

        if len(bets):

            # Print every 10th bet and final bet.
            checkpoints = list(
                range(
                    9,
                    len(bets),
                    10,
                )
            )

            if (
                len(bets) - 1
                not in checkpoints
            ):
                checkpoints.append(
                    len(bets) - 1
                )

            for index in checkpoints:

                row = (
                    bets.iloc[
                        index
                    ]
                )

                n = (
                    index + 1
                )

                profit = (
                    row[
                        "cumulative_profit"
                    ]
                )

                roi = (
                    profit / n
                )

                self.stdout.write(
                    f"Bet {n:3d} | "
                    f"{row['kickoff']} | "
                    f"Cum profit "
                    f"{profit:+8.3f} | "
                    f"ROI "
                    f"{roi:+7.2%}"
                )
