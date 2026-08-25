import json

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from django.core.management.base import BaseCommand


DATASET = Path(
    "datasets/home15_pinnacle_2026.csv"
)

HISTORY_DIR = Path(
    "cache/oddspapi/historical"
)

MARKET_ID = "10226"
OVER_ID = "10226"
UNDER_ID = "10227"

DECISION_MINUTES = 15


def parse_datetime(value):

    if not value:
        return None

    return datetime.fromisoformat(
        value.replace(
            "Z",
            "+00:00",
        )
    )


def snapshots(
    market,
    outcome_id,
):

    outcome = (
        market
        .get("outcomes", {})
        .get(outcome_id)
    )

    if not outcome:
        return []

    result = []

    for entries in (
        outcome
        .get("players", {})
        .values()
    ):

        if not isinstance(
            entries,
            list,
        ):
            continue

        for item in entries:

            created_at = (
                parse_datetime(
                    item.get(
                        "createdAt"
                    )
                )
            )

            price = item.get(
                "price"
            )

            if (
                created_at is None
                or price is None
            ):
                continue

            result.append({
                "time":
                    created_at,

                "price":
                    float(price),

                "active":
                    
                    item.get(
                        "active"
                        ),
            })

    return sorted(
        result,
        key=lambda x:
            x["time"],
    )


def price_at(
    data,
    cutoff,
):

    # Reconstruct market state exactly
    # at the requested moment.
    available = [
        item
        for item in data
        if item["time"] <= cutoff
    ]

    if not available:
        return None

    last = available[-1]

    # The latest state before cutoff says
    # that the market was suspended.
    if last["active"] is False:
        return None

    if (
        last.get("price") is None
        or last["price"] <= 1.0
    ):
        return None

    return last


class Command(BaseCommand):

    help = (
        "Backtest Home O1.5 using "
        "Pinnacle odds 15 minutes "
        "before kickoff"
    )

    def handle(
        self,
        *args,
        **options,
    ):

        df = pd.read_csv(
            DATASET
        )

        rows = []

        missing = 0

        for _, row in df.iterrows():

            fixture_id = (
                row["fixture_id"]
            )

            cache_file = (
                HISTORY_DIR
                / f"{fixture_id}.json"
            )

            if not cache_file.exists():
                missing += 1
                continue

            with open(
                cache_file,
                "r",
                encoding="utf-8",
            ) as file:

                history = json.load(
                    file
                )

            pinnacle = (
                history
                .get("bookmakers", {})
                .get("pinnacle")
            )

            if not pinnacle:
                missing += 1
                continue

            market = (
                pinnacle
                .get("markets", {})
                .get(MARKET_ID)
            )

            if not market:
                missing += 1
                continue

            kickoff = (
                pd.to_datetime(
                    row["kickoff"],
                    utc=True,
                )
                .to_pydatetime()
            )

            cutoff = (
                kickoff
                - timedelta(
                    minutes=DECISION_MINUTES
                )
            )

            over = price_at(
                snapshots(
                    market,
                    OVER_ID,
                ),
                cutoff,
            )

            under = price_at(
                snapshots(
                    market,
                    UNDER_ID,
                ),
                cutoff,
            )

            if (
                over is None
                or under is None
            ):
                missing += 1
                continue

            over_odds = (
                over["price"]
            )

            under_odds = (
                under["price"]
            )

            raw_over = (
                1.0
                / over_odds
            )

            raw_under = (
                1.0
                / under_odds
            )

            fair_over = (
                raw_over
                /
                (
                    raw_over
                    + raw_under
                )
            )

            model_p = float(
                row[
                    "model_probability"
                ]
            )

            ev = (
                model_p
                * over_odds
                - 1.0
            )

            actual = int(
                row["actual"]
            )

            profit = (
                over_odds - 1.0
                if actual
                else -1.0
            )

            rows.append({
                "model_p":
                    model_p,

                "market_p":
                    fair_over,

                "odds":
                    over_odds,

                "ev":
                    ev,

                "actual":
                    actual,

                "profit":
                    profit,

                "minutes_since_over_update":
                    (
                        cutoff
                        - over["time"]
                    ).total_seconds()
                    / 60.0,

                "minutes_since_under_update":
                    (
                        cutoff
                        - under["time"]
                    ).total_seconds()
                    / 60.0,
            })

        result = pd.DataFrame(
            rows
        )

        # Standard column names so the same
        # statistical evaluator can be reused.

        result[
            "model_probability"
        ] = result[
            "model_p"
        ]

        result[
            "market_fair_probability"
        ] = result[
            "market_p"
        ]

        result[
            "over_odds"
        ] = result[
            "odds"
        ]

        result[
            "expected_value"
        ] = result[
            "ev"
        ]

        result[
            "unit_profit"
        ] = result[
            "profit"
        ]

        output_file = (
            "datasets/"
            "home15_pinnacle_t15_2026.csv"
        )

        result.to_csv(
            output_file,
            index=False,
        )

        self.stdout.write(
            f"T-15 dataset:       "
            f"{output_file}"
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 88
        )

        self.stdout.write(
            "HOME O1.5 — T-15 MINUTES"
        )

        self.stdout.write(
            "=" * 88
        )

        self.stdout.write(
            f"Closing dataset:    "
            f"{len(df)}"
        )

        self.stdout.write(
            f"T-15 available:     "
            f"{len(result)}"
        )

        self.stdout.write(
            f"Missing T-15:       "
            f"{missing}"
        )

        if result.empty:
            return

        bets = result[
            result["ev"] > 0
        ]

        self.stdout.write("")
        self.stdout.write(
            "EV > 0"
        )

        self.stdout.write(
            "-" * 88
        )

        self.stdout.write(
            f"Bets:               "
            f"{len(bets)}"
        )

        if len(bets):

            wins = int(
                bets[
                    "actual"
                ].sum()
            )

            profit = (
                bets[
                    "profit"
                ].sum()
            )

            roi = (
                profit
                / len(bets)
            )

            self.stdout.write(
                f"Wins:               "
                f"{wins}"
            )

            self.stdout.write(
                f"Win rate:           "
                f"{wins / len(bets):.4f}"
            )

            self.stdout.write(
                f"Mean odds:          "
                f"{bets['odds'].mean():.3f}"
            )

            self.stdout.write(
                f"Mean model P:       "
                f"{bets['model_p'].mean():.4f}"
            )

            self.stdout.write(
                f"Mean market P:      "
                f"{bets['market_p'].mean():.4f}"
            )

            self.stdout.write(
                f"Mean expected EV:   "
                f"{bets['ev'].mean():+.4f}"
            )

            self.stdout.write(
                f"Profit:             "
                f"{profit:+.3f}"
            )

            self.stdout.write(
                f"ROI:                "
                f"{roi:+.2%}"
            )

        self.stdout.write("")
        self.stdout.write(
            "QUOTE AGE AT T-15"
        )

        self.stdout.write(
            "-" * 88
        )

        self.stdout.write(
            f"Median Over age:    "
            f"{result['minutes_since_over_update'].median():.2f} min"
        )

        self.stdout.write(
            f"Median Under age:   "
            f"{result['minutes_since_under_update'].median():.2f} min"
        )

        self.stdout.write(
            f"95% Over age:       "
            f"{result['minutes_since_over_update'].quantile(.95):.2f} min"
        )

        self.stdout.write(
            f"95% Under age:      "
            f"{result['minutes_since_under_update'].quantile(.95):.2f} min"
        )
