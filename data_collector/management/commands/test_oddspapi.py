import json
import os
import re
import unicodedata

from datetime import (
    UTC,
    datetime,
    timedelta,
)

from difflib import SequenceMatcher
from pathlib import Path

import requests

from django.core.management.base import BaseCommand
from dotenv import load_dotenv

from football.models import Match


load_dotenv()


BASE_URL = "https://api.oddspapi.io/v4"

ODDSPAPI_LALIGA_ID = 8
SOFASCORE_LALIGA_ID = 36
SOFASCORE_SEASON_ID = 77559

SPORT_ID = 10

CACHE_DIR = Path(
    "cache/oddspapi"
)

MARKETS_CACHE = (
    CACHE_DIR
    / "markets_football.json"
)


def normalize_name(value):
    value = (
        unicodedata
        .normalize(
            "NFKD",
            value or "",
        )
        .encode(
            "ascii",
            "ignore",
        )
        .decode()
        .lower()
    )

    value = re.sub(
        r"[^a-z0-9 ]+",
        " ",
        value,
    )

    words = value.split()

    stopwords = {
        "fc",
        "cf",
        "rcd",
        "cd",
        "ud",
        "club",
        "de",
    }

    words = [
        word
        for word in words
        if word not in stopwords
    ]

    return " ".join(words)


def name_similarity(
    left,
    right,
):
    return SequenceMatcher(
        None,
        normalize_name(left),
        normalize_name(right),
    ).ratio()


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
        "Low-quota OddsPapi "
        "historical odds diagnostic"
    )

    # =============================================
    # API
    # =============================================

    def api_get(
        self,
        path,
        **params,
    ):
        api_key = os.getenv(
            "ODDSPAPI_API_KEY"
        )

        if not api_key:
            raise RuntimeError(
                "ODDSPAPI_API_KEY "
                "is missing in .env"
            )

        params[
            "apiKey"
        ] = api_key

        response = requests.get(
            f"{BASE_URL}/{path}",
            params=params,
            timeout=120,
        )

        if response.status_code == 429:
            raise RuntimeError(
                "OddsPapi returned 429. "
                "Do not retry automatically — "
                "we are saving quota."
            )

        response.raise_for_status()

        return response.json()

    # =============================================
    # MARKET CATALOG
    # =============================================

    def get_markets(
        self,
    ):
        CACHE_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        if MARKETS_CACHE.exists():

            self.stdout.write(
                "Using cached market catalog."
            )

            with open(
                MARKETS_CACHE,
                "r",
                encoding="utf-8",
            ) as file:
                return json.load(file)

        self.stdout.write(
            "Downloading market catalog "
            "(1 billable request)..."
        )

        markets = self.api_get(
            "markets",
            language="en",
            sportId=SPORT_ID,
        )

        football_markets = [
            market
            for market in markets
            if market.get(
                "sportId"
            ) == SPORT_ID
        ]

        with open(
            MARKETS_CACHE,
            "w",
            encoding="utf-8",
        ) as file:

            json.dump(
                football_markets,
                file,
                ensure_ascii=False,
                indent=2,
            )

        return football_markets

    # =============================================
    # COMMAND
    # =============================================

    def handle(
        self,
        *args,
        **options,
    ):

        # -----------------------------------------
        # 1. Pick a LOCAL match guaranteed to be
        #    inside historical-odds coverage.
        # -----------------------------------------

        target = (
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    SOFASCORE_LALIGA_ID
                ),
                season__sofascore_id=(
                    SOFASCORE_SEASON_ID
                ),
                status="finished",
                start_timestamp__gte=(
                    datetime(
                        2026,
                        3,
                        1,
                        tzinfo=UTC,
                    )
                ),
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
            .first()
        )

        if target is None:
            raise RuntimeError(
                "No local LaLiga match "
                "after 2026-03-01 found."
            )

        self.stdout.write("")
        self.stdout.write(
            "=" * 80
        )

        self.stdout.write(
            "LOCAL TARGET"
        )

        self.stdout.write(
            "=" * 80
        )

        self.stdout.write(
            f"SofaScore: "
            f"{target.sofascore_id}"
        )

        self.stdout.write(
            f"{target.home_team.name} "
            f"- "
            f"{target.away_team.name}"
        )

        self.stdout.write(
            f"Kickoff: "
            f"{target.start_timestamp}"
        )

        # -----------------------------------------
        # 2. ONE fixtures request.
        # -----------------------------------------

        start = (
            target.start_timestamp
            - timedelta(hours=12)
        )

        end = (
            target.start_timestamp
            + timedelta(hours=12)
        )

        self.stdout.write("")
        self.stdout.write(
            "Fetching fixtures "
            "(1 billable request)..."
        )

        fixtures = self.api_get(
            "fixtures",
            sportId=SPORT_ID,
            tournamentId=(
                ODDSPAPI_LALIGA_ID
            ),
            **{
                "from":
                    start.isoformat(),
                "to":
                    end.isoformat(),
            },
        )

        self.stdout.write(
            f"Fixtures returned: "
            f"{len(fixtures)}"
        )

        # -----------------------------------------
        # 3. Match locally.
        # -----------------------------------------

        best_fixture = None
        best_score = -1.0

        for fixture in fixtures:

            fixture_time = (
                parse_datetime(
                    fixture.get(
                        "startTime"
                    )
                )
            )

            if fixture_time is None:
                continue

            hours_difference = abs(
                (
                    fixture_time
                    - target.start_timestamp
                ).total_seconds()
            ) / 3600

            if hours_difference > 6:
                continue

            home_similarity = (
                name_similarity(
                    target.home_team.name,
                    fixture.get(
                        "participant1Name"
                    ),
                )
            )

            away_similarity = (
                name_similarity(
                    target.away_team.name,
                    fixture.get(
                        "participant2Name"
                    ),
                )
            )

            providers = (
                fixture.get(
                    "externalProviders"
                )
                or {}
            )

            sofa_id = (
                providers.get(
                    "sofascoreId"
                )
            )

            exact_sofa = (
                sofa_id is not None
                and int(sofa_id)
                == target.sofascore_id
            )

            score = (
                home_similarity
                + away_similarity
            )

            if exact_sofa:
                score += 10.0

            # Small time bonus.
            score += max(
                0,
                1.0
                - (
                    hours_difference
                    / 6.0
                ),
            )

            self.stdout.write(
                f"{fixture.get('fixtureId')} | "
                f"{fixture.get('participant1Name')} - "
                f"{fixture.get('participant2Name')} | "
                f"Sofa={sofa_id} | "
                f"name={home_similarity:.2f}/"
                f"{away_similarity:.2f} | "
                f"time={hours_difference:.1f}h"
            )

            if score > best_score:
                best_score = score
                best_fixture = fixture

        if best_fixture is None:
            self.stdout.write(
                "No matching fixture."
            )
            return

        fixture_id = (
            best_fixture[
                "fixtureId"
            ]
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 80
        )

        self.stdout.write(
            "MATCHED ODDS FIXTURE"
        )

        self.stdout.write(
            "=" * 80
        )

        self.stdout.write(
            f"Fixture ID: "
            f"{fixture_id}"
        )

        self.stdout.write(
            f"{best_fixture.get('participant1Name')} "
            f"- "
            f"{best_fixture.get('participant2Name')}"
        )

        self.stdout.write(
            f"Match score: "
            f"{best_score:.3f}"
        )

        # -----------------------------------------
        # 4. Historical odds.
        #    FREE endpoint.
        # -----------------------------------------

        self.stdout.write("")
        self.stdout.write(
            "Fetching historical odds "
            "(FREE request)..."
        )

        history = self.api_get(
            "historical-odds",
            fixtureId=fixture_id,
            bookmakers=(
                "pinnacle,"
                "bet365,"
                "sbobet"
            ),
        )

        bookmakers = (
            history.get(
                "bookmakers"
            )
            or {}
        )

        self.stdout.write(
            "Bookmakers: "
            + ", ".join(
                bookmakers.keys()
            )
        )

        if not bookmakers:

            self.stdout.write(
                "No historical odds "
                "for selected bookmakers."
            )
            return

        # -----------------------------------------
        # 5. Collect market IDs actually present.
        # -----------------------------------------

        present_market_ids = set()

        for bookmaker_data in (
            bookmakers.values()
        ):

            markets = (
                bookmaker_data.get(
                    "markets"
                )
                or {}
            )

            present_market_ids.update(
                str(market_id)
                for market_id
                in markets.keys()
            )

        self.stdout.write(
            f"Markets in historical odds: "
            f"{len(present_market_ids)}"
        )

        # -----------------------------------------
        # 6. One-time cached market catalog.
        # -----------------------------------------

        catalog = self.get_markets()

        market_lookup = {
            str(
                market[
                    "marketId"
                ]
            ): market
            for market in catalog
        }

        # -----------------------------------------
        # 7. Print interesting markets.
        # -----------------------------------------

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "TEAM / TOTAL / GOAL MARKETS"
        )

        self.stdout.write(
            "=" * 100
        )

        found = 0

        for market_id in sorted(
            present_market_ids,
            key=lambda value: int(value),
        ):

            market = (
                market_lookup.get(
                    market_id
                )
            )

            if not market:
                continue

            name = (
                market.get(
                    "marketName"
                )
                or ""
            )

            market_type = (
                market.get(
                    "marketType"
                )
                or ""
            )

            lowered = name.lower()

            interesting = (
                market_type == "totals"
                or "team" in lowered
                or "goal" in lowered
                or "total" in lowered
                or "over under" in lowered
            )

            if not interesting:
                continue

            outcomes = ", ".join(
                outcome.get(
                    "outcomeName",
                    "?",
                )
                for outcome
                in market.get(
                    "outcomes",
                    []
                )
            )

            self.stdout.write(
                f"{market_id:>8s} | "
                f"line="
                f"{str(market.get('handicap')):>5s} | "
                f"{market_type:10s} | "
                f"{name} | "
                f"{outcomes}"
            )

            found += 1

        self.stdout.write("")
        self.stdout.write(
            f"Interesting markets found: "
            f"{found}"
        )