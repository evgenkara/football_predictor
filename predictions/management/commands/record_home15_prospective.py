import os
import re
import unicodedata

from datetime import timedelta
from difflib import SequenceMatcher

import requests

from django.core.management.base import BaseCommand
from django.utils import timezone

from dotenv import load_dotenv

from football.models import Match
from football.services.poisson import PoissonPredictor

from predictions.models import ProspectiveBet


load_dotenv()


BASE_URL = "https://api.oddspapi.io/v4"

TOURNAMENT_ID = 8
SOFASCORE_TOURNAMENT_ID = 36
SEASON_ID = 97268

STRATEGY_VERSION = (
    "home_o15_poisson_v1"
)

BOOKMAKER = "pinnacle"

MARKET_ID = "10226"
OVER_ID = "10226"
UNDER_ID = "10227"

# Cron can run every minute.
#
# A match is considered due when kickoff
# is between 14 and 16 minutes away.
DECISION_MINUTES = 15
WINDOW_SECONDS = 60


def parse_datetime(value):

    if not value:
        return None

    return (
        timezone.datetime
        .fromisoformat(
            value.replace(
                "Z",
                "+00:00",
            )
        )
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

    stopwords = {
        "fc",
        "cf",
        "rcd",
        "cd",
        "ud",
        "ca",
        "club",
        "de",
    }

    return " ".join(
        word
        for word in value.split()
        if word not in stopwords
    )


def similarity(
    left,
    right,
):
    return SequenceMatcher(
        None,
        normalize_name(left),
        normalize_name(right),
    ).ratio()


class Command(BaseCommand):

    help = (
        "Record immutable prospective "
        "Home O1.5 decision at T-15"
    )

    # =================================================
    # API
    # =================================================

    def get_live_odds(self):

        api_key = os.getenv(
            "ODDSPAPI_API_KEY"
        )

        if not api_key:
            raise RuntimeError(
                "ODDSPAPI_API_KEY missing"
            )

        response = requests.get(
            (
                f"{BASE_URL}/"
                f"odds-by-tournaments"
            ),
            params={
                "apiKey":
                    api_key,

                "tournamentIds":
                    str(
                        TOURNAMENT_ID
                    ),

                "bookmakers":
                    BOOKMAKER,

                "language":
                    "en",

                "verbosity":
                    3,
            },
            timeout=60,
        )

        if response.status_code != 200:

            try:
                body = response.json()
            except Exception:
                body = (
                    response.text[:1000]
                )

            raise RuntimeError(
                "OddsPapi live odds "
                f"HTTP "
                f"{response.status_code}: "
                f"{body}"
            )

        data = response.json()

        if isinstance(
            data,
            list,
        ):
            return data

        if isinstance(
            data,
            dict,
        ):

            return (
                data.get("fixtures")
                or
                data.get("events")
                or
                [data]
            )

        return []

    # =================================================
    # FIXTURE MATCHING
    # =================================================

    def find_fixture(
        self,
        match,
        fixtures,
    ):

        best = None
        best_score = -1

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

            time_diff = abs(
                (
                    fixture_time
                    - match.start_timestamp
                ).total_seconds()
            )

            if time_diff > 600:
                continue

            providers = (
                fixture.get(
                    "externalProviders"
                )
                or {}
            )

            sofa_id = providers.get(
                "sofascoreId"
            )

            exact_sofa = False

            if sofa_id is not None:

                try:
                    exact_sofa = (
                        int(sofa_id)
                        ==
                        match.sofascore_id
                    )
                except (
                    TypeError,
                    ValueError,
                ):
                    pass

            home_score = (
                similarity(
                    match.home_team.name,
                    fixture.get(
                        "participant1Name"
                    ),
                )
            )

            away_score = (
                similarity(
                    match.away_team.name,
                    fixture.get(
                        "participant2Name"
                    ),
                )
            )

            if (
                not exact_sofa
                and
                (
                    home_score < 0.50
                    or
                    away_score < 0.50
                )
            ):
                continue

            score = (
                home_score
                + away_score
            )

            if exact_sofa:
                score += 10

            score += max(
                0,
                1 - time_diff / 600,
            )

            if score > best_score:
                best = fixture
                best_score = score

        return best

    # =================================================
    # ODDS EXTRACTION
    # =================================================

    def extract_market(
        self,
        fixture,
    ):

        pinnacle = (
            fixture
            .get(
                "bookmakerOdds",
                {},
            )
            .get(
                BOOKMAKER
            )
        )

        if not pinnacle:

            return (
                None,
                "Pinnacle unavailable",
            )

        if (
            pinnacle.get(
                "bookmakerIsActive"
            )
            is False
        ):

            return (
                None,
                "Pinnacle inactive",
            )

        if (
            pinnacle.get(
                "suspended"
            )
            is True
        ):

            return (
                None,
                "Pinnacle suspended",
            )

        market = (
            pinnacle
            .get(
                "markets",
                {},
            )
            .get(
                MARKET_ID
            )
        )

        if not market:

            return (
                None,
                "Market 10226 unavailable",
            )

        if (
            market.get(
                "marketActive"
            )
            is False
        ):

            return (
                None,
                "Market suspended",
            )

        outcomes = (
            market.get(
                "outcomes",
                {}
            )
        )

        over = (
            outcomes
            .get(
                OVER_ID,
                {},
            )
            .get(
                "players",
                {},
            )
            .get(
                "0"
            )
        )

        under = (
            outcomes
            .get(
                UNDER_ID,
                {},
            )
            .get(
                "players",
                {},
            )
            .get(
                "0"
            )
        )

        if (
            not over
            or not under
        ):

            return (
                None,
                "Outcome pair unavailable",
            )

        if (
            over.get("active")
            is not True
            or
            under.get("active")
            is not True
        ):

            return (
                None,
                "Outcome suspended",
            )

        try:

            over_odds = float(
                over["price"]
            )

            under_odds = float(
                under["price"]
            )

        except (
            KeyError,
            TypeError,
            ValueError,
        ):

            return (
                None,
                "Invalid price",
            )

        if (
            over_odds <= 1
            or
            under_odds <= 1
        ):

            return (
                None,
                "Invalid decimal odds",
            )

        return ({
            "over":
                over,

            "under":
                under,

            "market":
                market,

            "pinnacle":
                pinnacle,

            "over_odds":
                over_odds,

            "under_odds":
                under_odds,
        }, "")

    # =================================================
    # SAVE NO-ODDS DECISION
    # =================================================

    def save_no_odds(
        self,
        match,
        target_time,
        reason,
        fixture=None,
    ):

        fixture_id = ""

        if fixture:
            fixture_id = (
                fixture.get(
                    "fixtureId"
                )
                or ""
            )

        obj, created = (
            ProspectiveBet.objects
            .get_or_create(
                match=match,
                strategy_version=(
                    STRATEGY_VERSION
                ),
                defaults={
                    "oddspapi_fixture_id":
                        fixture_id,

                    "kickoff":
                        match.start_timestamp,

                    "target_decision_time":
                        target_time,

                    "decision":
                        (
                            ProspectiveBet
                            .Decision
                            .NO_ODDS
                        ),

                    "reason":
                        reason,

                    "raw_odds":
                        fixture or {},
                },
            )
        )

        return created

    # =================================================
    # HANDLE
    # =================================================

    def handle(
        self,
        *args,
        **options,
    ):

        now = timezone.now()

        center = (
            now
            + timedelta(
                minutes=(
                    DECISION_MINUTES
                )
            )
        )

        start = (
            center
            - timedelta(
                seconds=(
                    WINDOW_SECONDS
                )
            )
        )

        end = (
            center
            + timedelta(
                seconds=(
                    WINDOW_SECONDS
                )
            )
        )

        # ---------------------------------------------
        # First check LOCAL DB.
        #
        # If no match is due, ZERO OddsPapi requests.
        # ---------------------------------------------

        due_matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    SOFASCORE_TOURNAMENT_ID
                ),

                season__sofascore_id=(
                    SEASON_ID
                ),

                start_timestamp__gte=
                    start,

                start_timestamp__lte=
                    end,
            )
            .select_related(
                "home_team",
                "away_team",
            )
            .order_by(
                "start_timestamp"
            )
        )

        due_matches = [
            match
            for match in due_matches
            if not (
                ProspectiveBet.objects
                .filter(
                    match=match,
                    strategy_version=(
                        STRATEGY_VERSION
                    ),
                )
                .exists()
            )
        ]

        if not due_matches:

            self.stdout.write(
                "No prospective decisions due. "
                "OddsPapi was NOT called."
            )

            return

        self.stdout.write(
            f"Decisions due: "
            f"{len(due_matches)}"
        )

        # Exactly ONE quota request for all
        # due LaLiga matches.
        fixtures = (
            self.get_live_odds()
        )

        predictor = (
            PoissonPredictor(
                tournament_id=(
                    SOFASCORE_TOURNAMENT_ID
                ),
                decay=1.0,
            )
        )

        for match in due_matches:

            target_time = (
                match.start_timestamp
                - timedelta(
                    minutes=(
                        DECISION_MINUTES
                    )
                )
            )

            fixture = (
                self.find_fixture(
                    match,
                    fixtures,
                )
            )

            # -----------------------------------------
            # Could not map fixture.
            # Still record that fact permanently.
            # -----------------------------------------

            if fixture is None:

                created = (
                    self.save_no_odds(
                        match,
                        target_time,
                        "OddsPapi fixture not matched",
                    )
                )

                self.stdout.write(
                    f"NO_ODDS | "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name} | "
                    f"fixture not matched | "
                    f"created={created}"
                )

                continue

            market_data, reason = (
                self.extract_market(
                    fixture
                )
            )

            if market_data is None:

                created = (
                    self.save_no_odds(
                        match,
                        target_time,
                        reason,
                        fixture,
                    )
                )

                self.stdout.write(
                    f"NO_ODDS | "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name} | "
                    f"{reason} | "
                    f"created={created}"
                )

                continue

            # -----------------------------------------
            # Leakage-safe model probability
            # -----------------------------------------

            prediction = (
                predictor.predict(
                    match
                )
            )

            model_p = float(
                prediction[
                    "p_home_over_1_5"
                ]
            )

            over_odds = (
                market_data[
                    "over_odds"
                ]
            )

            under_odds = (
                market_data[
                    "under_odds"
                ]
            )

            raw_over = (
                1.0 / over_odds
            )

            raw_under = (
                1.0 / under_odds
            )

            overround = (
                raw_over
                + raw_under
            )

            fair_over = (
                raw_over
                / overround
            )

            edge = (
                model_p
                - fair_over
            )

            ev = (
                model_p
                * over_odds
                - 1.0
            )

            decision = (
                ProspectiveBet.Decision.BET
                if ev > 0
                else
                ProspectiveBet.Decision.NO_BET
            )

            over = (
                market_data[
                    "over"
                ]
            )

            changed_at = (
                parse_datetime(
                    over.get(
                        "changedAt"
                    )
                )
            )

            quote_age = None

            if changed_at:

                quote_age = (
                    (
                        now
                        - changed_at
                    )
                    .total_seconds()
                )

            obj, created = (
                ProspectiveBet.objects
                .get_or_create(
                    match=match,
                    strategy_version=(
                        STRATEGY_VERSION
                    ),
                    defaults={
                        "oddspapi_fixture_id":
                            (
                                fixture.get(
                                    "fixtureId"
                                )
                                or ""
                            ),

                        "kickoff":
                            match.start_timestamp,

                        "target_decision_time":
                            target_time,

                        "model_probability":
                            model_p,

                        "lambda_home":
                            float(
                                prediction[
                                    "lambda_home"
                                ]
                            ),

                        "over_odds":
                            over_odds,

                        "under_odds":
                            under_odds,

                        "market_fair_probability":
                            fair_over,

                        "overround":
                            overround,

                        "edge":
                            edge,

                        "expected_value":
                            ev,

                        "quote_changed_at":
                            changed_at,

                        "quote_age_seconds":
                            quote_age,

                        "decision":
                            decision,

                        "reason":
                            (
                                "EV > 0"
                                if ev > 0
                                else
                                "EV <= 0"
                            ),

                        "raw_odds":
                            fixture,
                    },
                )
            )

            self.stdout.write(
                (
                    f"{decision} | "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name} | "
                    f"P={model_p:.3f} | "
                    f"odds={over_odds:.3f} | "
                    f"fair={fair_over:.3f} | "
                    f"EV={ev:+.3f} | "
                    f"created={created}"
                )
            )
