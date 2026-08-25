import json
import os

from datetime import datetime
from pathlib import Path

import requests

from django.core.management.base import BaseCommand
from dotenv import load_dotenv

from football.models import Match


load_dotenv()


BASE_URL = "https://api.oddspapi.io/v4"

MARKET_ID = 10226

BOOKMAKERS = (
    "pinnacle",
    "bet365",
    "sbobet",
)

CACHE_DIR = Path(
    "cache/oddspapi/historical"
)

MARKETS_CACHE = Path(
    "cache/oddspapi/markets_football.json"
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


class Command(BaseCommand):

    help = (
        "Inspect historical Home Team "
        "Over/Under 1.5 odds"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--fixture-id",
            default="id1000000861624442",
        )

        parser.add_argument(
            "--sofascore-id",
            type=int,
            default=14081819,
        )

    # =============================================
    # HISTORICAL ODDS
    # =============================================

    def get_history(
        self,
        fixture_id,
    ):

        CACHE_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        cache_file = (
            CACHE_DIR
            / f"{fixture_id}.json"
        )

        if cache_file.exists():

            self.stdout.write(
                "Using cached historical odds."
            )

            with open(
                cache_file,
                "r",
                encoding="utf-8",
            ) as file:

                return json.load(
                    file
                )

        api_key = os.getenv(
            "ODDSPAPI_API_KEY"
        )

        if not api_key:
            raise RuntimeError(
                "ODDSPAPI_API_KEY "
                "is missing."
            )

        self.stdout.write(
            "Downloading historical odds "
            "(free endpoint)..."
        )

        response = requests.get(
            f"{BASE_URL}/historical-odds",
            params={
                "apiKey": api_key,
                "fixtureId":
                    fixture_id,
                "bookmakers":
                    ",".join(
                        BOOKMAKERS
                    ),
            },
            timeout=120,
        )

        response.raise_for_status()

        data = response.json()

        with open(
            cache_file,
            "w",
            encoding="utf-8",
        ) as file:

            json.dump(
                data,
                file,
                ensure_ascii=False,
                indent=2,
            )

        return data

    # =============================================
    # MARKET METADATA
    # =============================================

    def get_outcome_names(
        self,
    ):

        if not MARKETS_CACHE.exists():

            raise RuntimeError(
                "Market catalog cache "
                "does not exist."
            )

        with open(
            MARKETS_CACHE,
            "r",
            encoding="utf-8",
        ) as file:

            markets = json.load(
                file
            )

        target_market = None

        for market in markets:

            if str(
                market.get(
                    "marketId"
                )
            ) == str(
                MARKET_ID
            ):

                target_market = market
                break

        if target_market is None:

            raise RuntimeError(
                f"Market {MARKET_ID} "
                f"not found in catalog."
            )

        outcome_names = {}

        for outcome in (
            target_market.get(
                "outcomes"
            )
            or []
        ):

            outcome_id = (
                outcome.get(
                    "outcomeId"
                )
            )

            if outcome_id is None:
                outcome_id = (
                    outcome.get(
                        "id"
                    )
                )

            if outcome_id is None:
                continue

            outcome_names[
                str(outcome_id)
            ] = (
                outcome.get(
                    "outcomeName"
                )
                or "?"
            )

        self.stdout.write("")
        self.stdout.write(
            "MARKET"
        )

        self.stdout.write(
            f"ID:   {MARKET_ID}"
        )

        self.stdout.write(
            f"Name: "
            f"{target_market.get('marketName')}"
        )

        self.stdout.write(
            f"Line: "
            f"{target_market.get('handicap')}"
        )

        self.stdout.write(
            f"Type: "
            f"{target_market.get('marketType')}"
        )

        self.stdout.write(
            f"Outcomes: "
            f"{outcome_names}"
        )

        return outcome_names

    # =============================================
    # COMMAND
    # =============================================

    def handle(
        self,
        *args,
        **options,
    ):

        fixture_id = (
            options["fixture_id"]
        )

        sofascore_id = (
            options["sofascore_id"]
        )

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

        self.stdout.write("")
        self.stdout.write(
            "=" * 88
        )

        self.stdout.write(
            "HOME TEAM TOTAL O1.5"
        )

        self.stdout.write(
            "=" * 88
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
            f"Fixture: "
            f"{fixture_id}"
        )

        outcome_names = (
            self.get_outcome_names()
        )

        history = self.get_history(
            fixture_id
        )

        bookmakers = (
            history.get(
                "bookmakers"
            )
            or {}
        )

        # =========================================
        # BOOKMAKERS
        # =========================================

        for bookmaker in BOOKMAKERS:

            self.stdout.write("")
            self.stdout.write(
                "=" * 88
            )

            self.stdout.write(
                bookmaker.upper()
            )

            self.stdout.write(
                "=" * 88
            )

            bookmaker_data = (
                bookmakers.get(
                    bookmaker
                )
            )

            if not bookmaker_data:

                self.stdout.write(
                    "No bookmaker data."
                )
                continue

            markets = (
                bookmaker_data.get(
                    "markets"
                )
                or {}
            )

            market = markets.get(
                str(MARKET_ID)
            )

            if not market:

                self.stdout.write(
                    f"Market {MARKET_ID} "
                    f"not available."
                )
                continue

            outcomes = (
                market.get(
                    "outcomes"
                )
                or {}
            )

            # =====================================
            # OUTCOMES
            # =====================================

            for (
                outcome_id,
                outcome_data,
            ) in outcomes.items():

                name = (
                    outcome_names.get(
                        str(outcome_id),
                        "?",
                    )
                )

                snapshots = []

                players = (
                    outcome_data.get(
                        "players"
                    )
                    or {}
                )

                for entries in (
                    players.values()
                ):

                    if isinstance(
                        entries,
                        list,
                    ):
                        snapshots.extend(
                            entries
                        )

                parsed = []

                for snapshot in snapshots:

                    created_at = (
                        parse_datetime(
                            snapshot.get(
                                "createdAt"
                            )
                        )
                    )

                    price = (
                        snapshot.get(
                            "price"
                        )
                    )

                    if (
                        created_at is None
                        or price is None
                    ):
                        continue

                    parsed.append({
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

                parsed.sort(
                    key=lambda item:
                        item[
                            "created_at"
                        ]
                )

                pre_match = [
                    item
                    for item in parsed
                    if (
                        item[
                            "created_at"
                        ]
                        <= kickoff
                    )
                ]

                active_pre_match = [
                    item
                    for item in pre_match
                    if item[
                        "active"
                    ]
                ]

                # Last price that was actually
                # available before kickoff.
                closing = (
                    active_pre_match[-1]
                    if active_pre_match
                    else None
                )

                self.stdout.write("")
                self.stdout.write(
                    f"{name} "
                    f"(outcomeId="
                    f"{outcome_id})"
                )

                self.stdout.write(
                    f"Snapshots: "
                    f"{len(parsed)}"
                )

                if parsed:

                    self.stdout.write(
                        f"First: "
                        f"{parsed[0]['created_at']} "
                        f"@ "
                        f"{parsed[0]['price']:.3f}"
                    )

                    self.stdout.write(
                        f"Last:  "
                        f"{parsed[-1]['created_at']} "
                        f"@ "
                        f"{parsed[-1]['price']:.3f} "
                        f"active="
                        f"{parsed[-1]['active']}"
                    )

                if closing:

                    minutes_before = (
                        (
                            kickoff
                            - closing[
                                "created_at"
                            ]
                        )
                        .total_seconds()
                        / 60
                    )

                    self.stdout.write(
                        f"CLOSING ACTIVE: "
                        f"{closing['price']:.3f}"
                    )

                    self.stdout.write(
                        f"Time: "
                        f"{closing['created_at']}"
                    )

                    self.stdout.write(
                        f"Before kickoff: "
                        f"{minutes_before:.1f} min"
                    )

                    self.stdout.write(
                        f"Limit: "
                        f"{closing['limit']}"
                    )

                else:

                    self.stdout.write(
                        "No active "
                        "pre-match snapshot."
                    )
