import json

from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand

from football.models import Match
from football.services.poisson import PoissonPredictor


MARKET_ID = "10226"
OVER_OUTCOME_ID = "10226"
UNDER_OUTCOME_ID = "10227"

BOOKMAKER = "pinnacle"

CACHE_DIR = Path(
    "cache/oddspapi/historical"
)


def parse_datetime(value):
    if not value:
        return None

    return datetime.fromisoformat(
        value.replace(
            "Z",
            "+00:00",
        )
    )


def get_snapshots(
    market,
    outcome_id,
):
    outcome = (
        market
        .get("outcomes", {})
        .get(str(outcome_id))
    )

    if not outcome:
        return []

    result = []

    players = (
        outcome.get("players")
        or {}
    )

    for entries in players.values():

        if not isinstance(
            entries,
            list,
        ):
            continue

        for snapshot in entries:

            created_at = (
                parse_datetime(
                    snapshot.get(
                        "createdAt"
                    )
                )
            )

            price = snapshot.get(
                "price"
            )

            if (
                created_at is None
                or price is None
            ):
                continue

            result.append({
                "created_at":
                    created_at,

                "price":
                    float(price),

                "active":
                    bool(
                        snapshot.get(
                            "active"
                        )
                    ),

                "limit":
                    snapshot.get(
                        "limit"
                    ),
            })

    return sorted(
        result,
        key=lambda item:
            item["created_at"],
    )


def closing_price(
    snapshots,
    kickoff,
):
    available = [
        snapshot
        for snapshot in snapshots
        if (
            snapshot["active"]
            and
            snapshot["created_at"]
            <= kickoff
        )
    ]

    if not available:
        return None

    return available[-1]


class Command(BaseCommand):

    help = (
        "Compare Poisson probability "
        "with Pinnacle closing Home O1.5"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--sofascore-id",
            type=int,
            default=14081819,
        )

        parser.add_argument(
            "--fixture-id",
            default=(
                "id1000000861624442"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):

        sofascore_id = (
            options["sofascore_id"]
        )

        fixture_id = (
            options["fixture_id"]
        )

        # =========================================
        # MATCH
        # =========================================

        match = (
            Match.objects
            .select_related(
                "home_team",
                "away_team",
            )
            .get(
                sofascore_id=sofascore_id
            )
        )

        kickoff = (
            match.start_timestamp
        )

        # =========================================
        # MODEL
        # =========================================

        predictor = (
            PoissonPredictor(
                tournament_id=36,
                decay=1.0,
            )
        )

        prediction = (
            predictor.predict(
                match
            )
        )

        model_probability = (
            prediction[
                "p_home_over_1_5"
            ]
        )

        # =========================================
        # CACHED ODDS
        # =========================================

        cache_file = (
            CACHE_DIR
            / f"{fixture_id}.json"
        )

        if not cache_file.exists():

            raise RuntimeError(
                f"Cache file missing: "
                f"{cache_file}"
            )

        with open(
            cache_file,
            "r",
            encoding="utf-8",
        ) as file:

            history = json.load(
                file
            )

        bookmaker = (
            history
            .get("bookmakers", {})
            .get(BOOKMAKER)
        )

        if not bookmaker:
            raise RuntimeError(
                "Pinnacle not found."
            )

        market = (
            bookmaker
            .get("markets", {})
            .get(MARKET_ID)
        )

        if not market:
            raise RuntimeError(
                "Market 10226 "
                "not found."
            )

        # =========================================
        # CLOSING OVER / UNDER
        # =========================================

        over_snapshots = (
            get_snapshots(
                market,
                OVER_OUTCOME_ID,
            )
        )

        under_snapshots = (
            get_snapshots(
                market,
                UNDER_OUTCOME_ID,
            )
        )

        over_close = (
            closing_price(
                over_snapshots,
                kickoff,
            )
        )

        under_close = (
            closing_price(
                under_snapshots,
                kickoff,
            )
        )

        if (
            over_close is None
            or under_close is None
        ):
            raise RuntimeError(
                "Closing odds unavailable."
            )

        odds_over = (
            over_close["price"]
        )

        odds_under = (
            under_close["price"]
        )

        # =========================================
        # REMOVE BOOKMAKER MARGIN
        # =========================================

        raw_over = (
            1.0 / odds_over
        )

        raw_under = (
            1.0 / odds_under
        )

        overround = (
            raw_over
            + raw_under
        )

        fair_over = (
            raw_over
            / overround
        )

        fair_under = (
            raw_under
            / overround
        )

        # =========================================
        # VALUE
        # =========================================

        probability_edge = (
            model_probability
            - fair_over
        )

        expected_value = (
            model_probability
            * odds_over
            - 1.0
        )

        actual = int(
            match.home_score >= 2
        )

        profit = (
            odds_over - 1.0
            if actual
            else -1.0
        )

        minutes_before = (
            (
                kickoff
                - over_close[
                    "created_at"
                ]
            )
            .total_seconds()
            / 60.0
        )

        # =========================================
        # OUTPUT
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            "HOME TEAM OVER 1.5 VALUE CHECK"
        )

        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            f"{match.home_team.name} "
            f"- "
            f"{match.away_team.name}"
        )

        self.stdout.write(
            f"Kickoff: "
            f"{kickoff}"
        )

        self.stdout.write(
            f"Final score: "
            f"{match.home_score}:"
            f"{match.away_score}"
        )

        self.stdout.write("")
        self.stdout.write(
            "MODEL"
        )

        self.stdout.write(
            "-" * 72
        )

        self.stdout.write(
            f"Lambda home:       "
            f"{prediction['lambda_home']:.4f}"
        )

        self.stdout.write(
            f"P(Home > 1.5):     "
            f"{model_probability:.4f} "
            f"({model_probability * 100:.2f}%)"
        )

        self.stdout.write("")
        self.stdout.write(
            "PINNACLE CLOSING"
        )

        self.stdout.write(
            "-" * 72
        )

        self.stdout.write(
            f"Over 1.5 odds:     "
            f"{odds_over:.3f}"
        )

        self.stdout.write(
            f"Under 1.5 odds:    "
            f"{odds_under:.3f}"
        )

        self.stdout.write(
            f"Overround:         "
            f"{overround:.4f} "
            f"({(overround - 1) * 100:.2f}%)"
        )

        self.stdout.write(
            f"Fair P(Over):      "
            f"{fair_over:.4f} "
            f"({fair_over * 100:.2f}%)"
        )

        self.stdout.write(
            f"Fair P(Under):     "
            f"{fair_under:.4f} "
            f"({fair_under * 100:.2f}%)"
        )

        self.stdout.write(
            f"Closing before KO: "
            f"{minutes_before:.2f} min"
        )

        self.stdout.write("")
        self.stdout.write(
            "VALUE"
        )

        self.stdout.write(
            "-" * 72
        )

        self.stdout.write(
            f"Probability edge:  "
            f"{probability_edge:+.4f} "
            f"({probability_edge * 100:+.2f} pp)"
        )

        self.stdout.write(
            f"Expected value:    "
            f"{expected_value:+.4f} "
            f"({expected_value * 100:+.2f}%)"
        )

        self.stdout.write(
            f"Actual event:      "
            f"{actual}"
        )

        self.stdout.write(
            f"1-unit profit:     "
            f"{profit:+.3f}"
        )
