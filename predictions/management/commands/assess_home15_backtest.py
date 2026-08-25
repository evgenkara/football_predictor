import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand


DATASET = (
    "datasets/home15_pinnacle_2026.csv"
)

THRESHOLDS = [
    0.00,
    0.025,
    0.05,
    0.075,
    0.10,
]

BOOTSTRAPS = 30000
SIMULATIONS = 100000

SEED = 42


def logloss_rows(
    y,
    p,
):
    p = np.clip(
        np.asarray(p, dtype=float),
        1e-12,
        1 - 1e-12,
    )

    y = np.asarray(
        y,
        dtype=float,
    )

    return -(
        y * np.log(p)
        +
        (1 - y)
        * np.log(1 - p)
    )


def brier_rows(
    y,
    p,
):
    y = np.asarray(
        y,
        dtype=float,
    )

    p = np.asarray(
        p,
        dtype=float,
    )

    return (
        p - y
    ) ** 2


def bootstrap_mean_ci(
    values,
    rng,
    iterations=BOOTSTRAPS,
):
    values = np.asarray(
        values,
        dtype=float,
    )

    n = len(values)

    if n == 0:
        return (
            np.nan,
            np.nan,
        )

    means = np.empty(
        iterations,
        dtype=float,
    )

    # Batches avoid excessive memory use.
    batch_size = 2000

    position = 0

    while position < iterations:

        count = min(
            batch_size,
            iterations - position,
        )

        indexes = rng.integers(
            0,
            n,
            size=(
                count,
                n,
            ),
        )

        means[
            position:
            position + count
        ] = (
            values[indexes]
            .mean(axis=1)
        )

        position += count

    return tuple(
        np.quantile(
            means,
            [
                0.025,
                0.975,
            ],
        )
    )


def market_null_pvalue(
    probabilities,
    odds,
    observed_profit,
    rng,
    simulations=SIMULATIONS,
):
    probabilities = np.asarray(
        probabilities,
        dtype=float,
    )

    odds = np.asarray(
        odds,
        dtype=float,
    )

    n = len(
        probabilities
    )

    exceed = 0
    completed = 0

    batch_size = 5000

    while completed < simulations:

        count = min(
            batch_size,
            simulations - completed,
        )

        random_values = rng.random(
            (
                count,
                n,
            )
        )

        wins = (
            random_values
            < probabilities
        )

        # Profit of 1-unit Over bet:
        #
        # win  -> odds - 1
        # lose -> -1
        #
        # equivalent:
        # wins * odds - 1
        simulated_profit = (
            wins * odds
            - 1.0
        ).sum(axis=1)

        exceed += int(
            np.sum(
                simulated_profit
                >= observed_profit
            )
        )

        completed += count

    # +1 correction avoids p=0.
    return (
        exceed + 1
    ) / (
        simulations + 1
    )


class Command(BaseCommand):

    help = (
        "Statistical assessment of "
        "Home O1.5 Pinnacle backtest"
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

        # Some datasets, such as the T-15 dataset,
        # store model and market probabilities but
        # do not explicitly store probability edge.
        if "edge" not in df.columns:

            required = {
                "model_probability",
                "market_fair_probability",
            }

            missing = (
                required
                - set(df.columns)
            )

            if missing:
                raise RuntimeError(
                    "Cannot calculate edge. "
                    f"Missing columns: "
                    f"{sorted(missing)}"
                )

            df["edge"] = (
                df["model_probability"]
                - df[
                    "market_fair_probability"
                ]
            )

        rng = np.random.default_rng(
            SEED
        )

        y = (
            df["actual"]
            .to_numpy(
                dtype=float
            )
        )

        model_p = (
            df["model_probability"]
            .to_numpy(
                dtype=float
            )
        )

        market_p = (
            df[
                "market_fair_probability"
            ]
            .to_numpy(
                dtype=float
            )
        )

        # =========================================
        # PAIRED PROBABILITY COMPARISON
        # =========================================

        model_ll = logloss_rows(
            y,
            model_p,
        )

        market_ll = logloss_rows(
            y,
            market_p,
        )

        # Positive means MODEL is better.
        ll_advantage_rows = (
            market_ll
            - model_ll
        )

        ll_advantage = (
            ll_advantage_rows.mean()
        )

        ll_low, ll_high = (
            bootstrap_mean_ci(
                ll_advantage_rows,
                rng,
            )
        )

        model_br = brier_rows(
            y,
            model_p,
        )

        market_br = brier_rows(
            y,
            market_p,
        )

        brier_advantage_rows = (
            market_br
            - model_br
        )

        brier_advantage = (
            brier_advantage_rows.mean()
        )

        br_low, br_high = (
            bootstrap_mean_ci(
                brier_advantage_rows,
                rng,
            )
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "MODEL VS PINNACLE — "
            "PAIRED STATISTICAL TEST"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Matches: "
            f"{len(df)}"
        )

        self.stdout.write("")

        self.stdout.write(
            f"LL advantage:      "
            f"{ll_advantage:+.5f}"
        )

        self.stdout.write(
            f"95% bootstrap CI:  "
            f"[{ll_low:+.5f}, "
            f"{ll_high:+.5f}]"
        )

        self.stdout.write("")

        self.stdout.write(
            f"Brier advantage:   "
            f"{brier_advantage:+.5f}"
        )

        self.stdout.write(
            f"95% bootstrap CI:  "
            f"[{br_low:+.5f}, "
            f"{br_high:+.5f}]"
        )

        self.stdout.write("")
        self.stdout.write(
            "Positive advantage = model better."
        )

        # =========================================
        # BETTING TESTS
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 118
        )

        self.stdout.write(
            "VALUE BET SIGNIFICANCE"
        )

        self.stdout.write(
            "=" * 118
        )

        self.stdout.write(
            f"{'MIN EV':>8s} "
            f"{'N':>6s} "
            f"{'ROI':>9s} "
            f"{'95% ROI CI':>23s} "
            f"{'MODEL P':>9s} "
            f"{'MARKET P':>9s} "
            f"{'ACTUAL':>9s} "
            f"{'NULL ROI':>10s} "
            f"{'P(NULL)':>9s}"
        )

        self.stdout.write(
            "-" * 118
        )

        p_values = []

        result_rows = []

        for threshold in (
            THRESHOLDS
        ):

            subset = df[
                df[
                    "expected_value"
                ] >= threshold
            ].copy()

            n = len(
                subset
            )

            if n == 0:
                continue

            profits = (
                subset[
                    "unit_profit"
                ]
                .to_numpy(
                    dtype=float
                )
            )

            odds = (
                subset[
                    "over_odds"
                ]
                .to_numpy(
                    dtype=float
                )
            )

            subset_market_p = (
                subset[
                    "market_fair_probability"
                ]
                .to_numpy(
                    dtype=float
                )
            )

            observed_profit = (
                profits.sum()
            )

            roi = (
                profits.mean()
            )

            roi_low, roi_high = (
                bootstrap_mean_ci(
                    profits,
                    rng,
                )
            )

            # Expected ROI if Pinnacle's
            # de-vig probability is the
            # true probability.
            market_null_roi = np.mean(
                subset_market_p
                * odds
                - 1.0
            )

            p_value = (
                market_null_pvalue(
                    subset_market_p,
                    odds,
                    observed_profit,
                    rng,
                )
            )

            p_values.append(
                p_value
            )

            result_rows.append({
                "threshold":
                    threshold,

                "n":
                    n,

                "roi":
                    roi,

                "low":
                    roi_low,

                "high":
                    roi_high,

                "model_p":
                    subset[
                        "model_probability"
                    ].mean(),

                "market_p":
                    subset[
                        "market_fair_probability"
                    ].mean(),

                "actual":
                    subset[
                        "actual"
                    ].mean(),

                "null_roi":
                    market_null_roi,

                "p":
                    p_value,
            })

        # Conservative correction because
        # multiple EV thresholds are tested.
        number_of_tests = len(
            result_rows
        )

        for row in result_rows:

            adjusted_p = min(
                1.0,
                row["p"]
                * number_of_tests,
            )

            self.stdout.write(
                f"{row['threshold']:8.1%} "
                f"{row['n']:6d} "
                f"{row['roi']:9.2%} "
                f"["
                f"{row['low']:8.2%}, "
                f"{row['high']:8.2%}"
                f"] "
                f"{row['model_p']:9.3f} "
                f"{row['market_p']:9.3f} "
                f"{row['actual']:9.3f} "
                f"{row['null_roi']:10.2%} "
                f"{row['p']:9.4f}"
            )

            self.stdout.write(
                f"{'':8s} "
                f"Bonferroni-adjusted "
                f"p = {adjusted_p:.4f}"
            )

        # =========================================
        # EXTREME EDGE DIAGNOSTIC
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "EXTREME EDGE DIAGNOSTIC"
        )

        self.stdout.write(
            "=" * 100
        )

        edge_bins = [
            -1.0,
            0.0,
            0.025,
            0.05,
            0.075,
            0.10,
            0.15,
            0.20,
            1.0,
        ]

        labels = [
            "<0",
            "0-2.5",
            "2.5-5",
            "5-7.5",
            "7.5-10",
            "10-15",
            "15-20",
            "20+",
        ]

        df["edge_group"] = pd.cut(
            df["edge"],
            bins=edge_bins,
            labels=labels,
            right=False,
        )

        self.stdout.write(
            f"{'EDGE':>10s} "
            f"{'N':>6s} "
            f"{'MODEL':>9s} "
            f"{'MARKET':>9s} "
            f"{'ACTUAL':>9s} "
            f"{'M-ACT':>9s} "
            f"{'MK-ACT':>9s}"
        )

        self.stdout.write(
            "-" * 100
        )

        for label in labels:

            subset = df[
                df[
                    "edge_group"
                ] == label
            ]

            if subset.empty:
                continue

            model_mean = (
                subset[
                    "model_probability"
                ].mean()
            )

            market_mean = (
                subset[
                    "market_fair_probability"
                ].mean()
            )

            actual_mean = (
                subset[
                    "actual"
                ].mean()
            )

            self.stdout.write(
                f"{label:>10s} "
                f"{len(subset):6d} "
                f"{model_mean:9.3f} "
                f"{market_mean:9.3f} "
                f"{actual_mean:9.3f} "
                f"{model_mean - actual_mean:+9.3f} "
                f"{market_mean - actual_mean:+9.3f}"
            )
