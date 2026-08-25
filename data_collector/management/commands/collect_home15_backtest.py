import csv
import json
import os
import re
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

import requests

from django.core.management.base import BaseCommand
from dotenv import load_dotenv

from football.models import Match
from football.services.poisson import PoissonPredictor


load_dotenv()


BASE_URL = "https://api.oddspapi.io/v4"

SOFASCORE_TOURNAMENT_ID = 36
SOFASCORE_SEASON_ID = 77559

ODDSPAPI_TOURNAMENT_ID = 8
SPORT_ID = 10

MARKET_ID = "10226"
OVER_OUTCOME_ID = "10226"
UNDER_OUTCOME_ID = "10227"

BOOKMAKER = "pinnacle"

DATE_FROM = datetime(
    2026, 1, 1,
    tzinfo=UTC,
)

DATE_TO = datetime(
    2026, 5, 25, 23, 59, 59,
    tzinfo=UTC,
)

CACHE_DIR = Path(
    "cache/oddspapi"
)

HISTORY_DIR = (
    CACHE_DIR / "historical"
)

FIXTURES_CACHE = (
    CACHE_DIR
    / "laliga_2026_pinnacle_fixtures.json"
)

OUTPUT_FILE = Path(
    "datasets/home15_pinnacle_2026.csv"
)


def normalize_name(value):
    value = (
        unicodedata
        .normalize("NFKD", value or "")
        .encode("ascii", "ignore")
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
        "club",
        "de",
        "ca",
    }

    return " ".join(
        word
        for word in value.split()
        if word not in stopwords
    )


def similarity(left, right):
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


def outcome_snapshots(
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

    snapshots = []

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

        for item in entries:

            created_at = (
                parse_datetime(
                    item.get("createdAt")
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

            snapshots.append({
                "created_at":
                    created_at,

                "price":
                    float(price),

                "active":
                    bool(
                        item.get("active")
                    ),

                "limit":
                    item.get("limit"),
            })

    snapshots.sort(
        key=lambda item:
            item["created_at"]
    )

    return snapshots


def closing_snapshot(
    snapshots,
    kickoff,
):
    available = [
        item
        for item in snapshots
        if (
            item["active"]
            and
            item["created_at"]
            <= kickoff
        )
    ]

    if not available:
        return None

    return available[-1]


class Command(BaseCommand):

    help = (
        "Collect Pinnacle closing Home Team "
        "Over 1.5 data for backtest"
    )

    def __init__(
        self,
        *args,
        **kwargs,
    ):
        super().__init__(
            *args,
            **kwargs,
        )

        self.last_historical_request = None
        self.last_fixture_request = None

    # =====================================================
    # API
    # =====================================================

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
                "ODDSPAPI_API_KEY missing"
            )

        params["apiKey"] = api_key

        # ==========================================
        # Endpoint-specific cooldown
        # ==========================================

        if (
            path == "fixtures"
            and
            self.last_fixture_request
            is not None
        ):
            elapsed = (
                time.monotonic()
                - self.last_fixture_request
            )

            remaining = (
                2.1 - elapsed
            )

            if remaining > 0:

                self.stdout.write(
                    f"  fixtures cooldown: "
                    f"{remaining:.2f}s"
                )

                time.sleep(
                    remaining
                )

        # ==========================================
        # Request + rate-limit retry
        # ==========================================

        max_attempts = 5

        for attempt in range(
            1,
            max_attempts + 1,
        ):

            response = requests.get(
                f"{BASE_URL}/{path}",
                params=params,
                timeout=120,
            )

            now = time.monotonic()

            if path == "fixtures":
                self.last_fixture_request = now

            # --------------------------------------
            # Success
            # --------------------------------------

            if response.status_code == 200:
                return response.json()

            # --------------------------------------
            # Empty fixtures window
            # --------------------------------------

            if (
                response.status_code == 404
                and
                path == "fixtures"
            ):

                try:
                    body = response.json()
                except Exception:
                    body = {}

                error = (
                    body.get("error")
                    or {}
                )

                code = error.get(
                    "code"
                )

                if (
                    code == "FIXTURE_NOT_FOUND"
                    or not body
                ):
                    self.stdout.write(
                        "  no fixtures "
                        "in this window"
                    )

                    return []

            # --------------------------------------
            # Rate limit
            # --------------------------------------

            if response.status_code == 429:

                try:
                    body = response.json()
                except Exception:
                    body = {}

                # OddsPapi uses slightly different
                # response shapes depending on the
                # type of rate-limit response.
                error = (
                    body.get("error")
                    or body
                    or {}
                )

                code = (
                    error.get("code")
                    or body.get("code")
                )

                # Monthly quota exhausted.
                if (
                    code
                    == "REQUEST_LIMIT_EXCEEDED"
                ):
                    raise RuntimeError(
                        "OddsPapi monthly request "
                        "quota has been exhausted."
                    )

                retry_ms = (
                    error.get("retryMs")
                    or body.get("retryMs")
                    or 2200
                )

                wait_seconds = (
                    float(retry_ms)
                    / 1000.0
                    + 0.25
                )

                self.stdout.write(
                    self.style.WARNING(
                        f"  429 rate limit | "
                        f"attempt "
                        f"{attempt}/"
                        f"{max_attempts} | "
                        f"waiting "
                        f"{wait_seconds:.2f}s"
                    )
                )

                time.sleep(
                    wait_seconds
                )

                continue

            # --------------------------------------
            # Other API error
            # --------------------------------------

            try:
                body = response.json()
            except Exception:
                body = (
                    response.text[:1000]
                )

            # IMPORTANT:
            # don't use raise_for_status()
            # because requests would include
            # the full URL with apiKey.
            raise RuntimeError(
                f"OddsPapi /{path} "
                f"returned HTTP "
                f"{response.status_code}: "
                f"{body}"
            )

        raise RuntimeError(
            f"OddsPapi /{path} remained "
            f"rate-limited after "
            f"{max_attempts} attempts."
        )

    # =====================================================
    # FIXTURES
    # =====================================================

    def get_fixtures(self):

        CACHE_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        # Final combined cache.
        if FIXTURES_CACHE.exists():

            self.stdout.write(
                "Using cached combined fixture list."
            )

            with open(
                FIXTURES_CACHE,
                "r",
                encoding="utf-8",
            ) as file:
                return json.load(file)

        windows_dir = (
            CACHE_DIR
            / "fixture_windows"
        )

        windows_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        fixtures_by_id = {}

        current = DATE_FROM

        window_number = 0

        while current < DATE_TO:

            window_number += 1

            window_end = min(
                current
                + timedelta(days=7),
                DATE_TO,
            )

            # OddsPapi examples use UTC Z notation.
            from_value = (
                current
                .strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
            )

            to_value = (
                window_end
                .strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
            )

            cache_file = (
                windows_dir
                / (
                    f"{current:%Y%m%d}_"
                    f"{window_end:%Y%m%d}.json"
                )
            )

            if cache_file.exists():

                self.stdout.write(
                    f"[{window_number}] "
                    f"{current.date()} -> "
                    f"{window_end.date()} "
                    f"| CACHE"
                )

                with open(
                    cache_file,
                    "r",
                    encoding="utf-8",
                ) as file:

                    window_fixtures = (
                        json.load(file)
                    )

            else:

                self.stdout.write(
                    f"[{window_number}] "
                    f"{current.date()} -> "
                    f"{window_end.date()} "
                    f"| API"
                )

                window_fixtures = (
                    self.api_get(
                        "fixtures",

                        tournamentId=(
                            ODDSPAPI_TOURNAMENT_ID
                        ),

                        statusId=2,

                        **{
                            "from":
                                from_value,

                            "to":
                                to_value,
                        },
                    )
                )

                with open(
                    cache_file,
                    "w",
                    encoding="utf-8",
                ) as file:

                    json.dump(
                        window_fixtures,
                        file,
                        ensure_ascii=False,
                        indent=2,
                    )

            for fixture in (
                window_fixtures
            ):

                fixture_id = (
                    fixture.get(
                        "fixtureId"
                    )
                )

                if fixture_id is None:
                    continue

                fixtures_by_id[
                    fixture_id
                ] = fixture

            current = window_end

        fixtures = list(
            fixtures_by_id.values()
        )

        fixtures.sort(
            key=lambda fixture:
                fixture.get(
                    "startTime",
                    "",
                )
        )

        with open(
            FIXTURES_CACHE,
            "w",
            encoding="utf-8",
        ) as file:

            json.dump(
                fixtures,
                file,
                ensure_ascii=False,
                indent=2,
            )

        self.stdout.write(
            f"Combined fixtures: "
            f"{len(fixtures)}"
        )

        return fixtures

    # =====================================================
    # HISTORICAL ODDS
    # =====================================================

    def get_history(
        self,
        fixture_id,
    ):

        HISTORY_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        cache_file = (
            HISTORY_DIR
            / f"{fixture_id}.json"
        )

        # ==========================================
        # CACHE
        # ==========================================

        if cache_file.exists():

            with open(
                cache_file,
                "r",
                encoding="utf-8",
            ) as file:
                cached = json.load(file)

            # Negative cache:
            # we already checked this fixture
            # and OddsPapi had no Pinnacle history.
            if (
                isinstance(cached, dict)
                and cached.get(
                    "_not_found"
                )
            ):
                return None

            return cached

        api_key = os.getenv(
            "ODDSPAPI_API_KEY"
        )

        if not api_key:
            raise RuntimeError(
                "ODDSPAPI_API_KEY missing"
            )

        # ==========================================
        # HISTORICAL ENDPOINT COOLDOWN
        # Must apply after ANY previous request,
        # including 404.
        # ==========================================

        if (
            self.last_historical_request
            is not None
        ):

            elapsed = (
                time.monotonic()
                - self.last_historical_request
            )

            remaining = (
                5.25 - elapsed
            )

            if remaining > 0:
                time.sleep(
                    remaining
                )

        # ==========================================
        # REQUEST
        # ==========================================

        max_attempts = 5

        for attempt in range(
            1,
            max_attempts + 1,
        ):

            response = requests.get(
                f"{BASE_URL}/historical-odds",
                params={
                    "apiKey":
                        api_key,

                    "fixtureId":
                        fixture_id,

                    "bookmakers":
                        BOOKMAKER,
                },
                timeout=120,
            )

            # CRITICAL:
            # update after EVERY network request,
            # regardless of response status.
            self.last_historical_request = (
                time.monotonic()
            )

            # ======================================
            # SUCCESS
            # ======================================

            if response.status_code == 200:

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
                    )

                return data

            # ======================================
            # NO HISTORICAL ODDS
            # ======================================

            if response.status_code == 404:

                try:
                    body = response.json()
                except Exception:
                    body = {}

                error = (
                    body.get("error")
                    or {}
                )

                if (
                    error.get("code")
                    == "NOT_FOUND"
                ):

                    # Negative cache so we never
                    # request this fixture again.
                    marker = {
                        "_not_found": True,
                        "fixtureId":
                            fixture_id,
                        "bookmaker":
                            BOOKMAKER,
                    }

                    with open(
                        cache_file,
                        "w",
                        encoding="utf-8",
                    ) as file:

                        json.dump(
                            marker,
                            file,
                            ensure_ascii=False,
                        )

                    return None

            # ======================================
            # RATE LIMIT
            # ======================================

            if response.status_code == 429:

                try:
                    body = response.json()
                except Exception:
                    body = {}

                error = (
                    body.get("error")
                    or body
                    or {}
                )

                retry_ms = (
                    error.get("retryMs")
                    or body.get("retryMs")
                    or 5250
                )

                wait_seconds = max(
                    5.25,
                    float(retry_ms)
                    / 1000.0
                    + 0.25,
                )

                self.stdout.write(
                    self.style.WARNING(
                        f"  historical 429 | "
                        f"attempt "
                        f"{attempt}/"
                        f"{max_attempts} | "
                        f"waiting "
                        f"{wait_seconds:.2f}s"
                    )
                )

                time.sleep(
                    wait_seconds
                )

                continue

            # ======================================
            # OTHER ERROR
            # ======================================

            try:
                body = response.json()
            except Exception:
                body = (
                    response.text[:1000]
                )

            raise RuntimeError(
                f"OddsPapi historical-odds "
                f"HTTP "
                f"{response.status_code}: "
                f"{body}"
            )

        raise RuntimeError(
            "historical-odds remained "
            "rate-limited after "
            f"{max_attempts} attempts"
        )

    # =====================================================
    # MATCHING
    # =====================================================

    def match_fixture(
        self,
        match,
        fixtures,
    ):

        best = None
        best_score = -1.0

        for fixture in fixtures:

            fixture_time = parse_datetime(
                fixture.get("startTime")
            )

            if fixture_time is None:
                continue

            hours = abs(
                (
                    fixture_time
                    - match.start_timestamp
                ).total_seconds()
            ) / 3600.0

            if hours > 6:
                continue

            home_similarity = (
                similarity(
                    match.home_team.name,
                    fixture.get(
                        "participant1Name"
                    ),
                )
            )

            away_similarity = (
                similarity(
                    match.away_team.name,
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

            sofa_id = providers.get(
                "sofascoreId"
            )

            exact_sofa = (
                sofa_id is not None
                and
                int(sofa_id)
                == match.sofascore_id
            )

            # Don't accept a weak fuzzy match.
            if (
                not exact_sofa
                and
                (
                    home_similarity < 0.50
                    or
                    away_similarity < 0.50
                )
            ):
                continue

            score = (
                home_similarity
                + away_similarity
                + max(
                    0.0,
                    1.0 - hours / 6.0,
                )
            )

            if exact_sofa:
                score += 10.0

            if score > best_score:
                best_score = score
                best = fixture

        return (
            best,
            best_score,
        )

    # =====================================================
    # HANDLE
    # =====================================================

    def handle(
        self,
        *args,
        **options,
    ):

        fixtures = (
            self.get_fixtures()
        )

        self.stdout.write(
            f"OddsPapi fixtures: "
            f"{len(fixtures)}"
        )

        matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    SOFASCORE_TOURNAMENT_ID
                ),
                season__sofascore_id=(
                    SOFASCORE_SEASON_ID
                ),
                status="finished",
                start_timestamp__gte=(
                    DATE_FROM
                ),
                start_timestamp__lte=(
                    DATE_TO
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
        )

        self.stdout.write(
            f"Local matches: "
            f"{len(matches)}"
        )

        predictor = PoissonPredictor(
            tournament_id=(
                SOFASCORE_TOURNAMENT_ID
            ),
            decay=1.0,
        )

        rows = []

        unmatched = 0
        no_history = 0
        no_market = 0
        no_closing = 0

        for index, match in enumerate(
            matches,
            start=1,
        ):

            fixture, match_score = (
                self.match_fixture(
                    match,
                    fixtures,
                )
            )

            if fixture is None:

                unmatched += 1

                self.stdout.write(
                    f"[{index}/{len(matches)}] "
                    f"UNMATCHED | "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name}"
                )

                continue

            fixture_id = (
                fixture["fixtureId"]
            )

            try:

                history = (
                    self.get_history(
                        fixture_id
                    )
                )

            except Exception as exc:

                self.stdout.write(
                    f"[{index}/{len(matches)}] "
                    f"HISTORY ERROR | "
                    f"{fixture_id} | "
                    f"{exc}"
                )

                continue

            if history is None:

                no_history += 1

                self.stdout.write(
                    f"[{index}/{len(matches)}] "
                    f"NO HISTORY | "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name}"
                )

                continue

            pinnacle = (
                history
                .get("bookmakers", {})
                .get(BOOKMAKER)
            )

            if not pinnacle:

                no_market += 1
                continue

            market = (
                pinnacle
                .get("markets", {})
                .get(MARKET_ID)
            )

            if not market:

                no_market += 1
                continue

            over_close = closing_snapshot(
                outcome_snapshots(
                    market,
                    OVER_OUTCOME_ID,
                ),
                match.start_timestamp,
            )

            under_close = closing_snapshot(
                outcome_snapshots(
                    market,
                    UNDER_OUTCOME_ID,
                ),
                match.start_timestamp,
            )

            if (
                over_close is None
                or
                under_close is None
            ):

                no_closing += 1
                continue

            over_odds = (
                over_close["price"]
            )

            under_odds = (
                under_close["price"]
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

            edge = (
                model_probability
                - fair_over
            )

            expected_value = (
                model_probability
                * over_odds
                - 1.0
            )

            actual = int(
                match.home_score >= 2
            )

            profit = (
                over_odds - 1.0
                if actual
                else -1.0
            )

            minutes_before = (
                (
                    match.start_timestamp
                    - over_close[
                        "created_at"
                    ]
                )
                .total_seconds()
                / 60.0
            )

            rows.append({
                "sofascore_id":
                    match.sofascore_id,

                "fixture_id":
                    fixture_id,

                "kickoff":
                    match.start_timestamp.isoformat(),

                "home":
                    match.home_team.name,

                "away":
                    match.away_team.name,

                "home_score":
                    match.home_score,

                "away_score":
                    match.away_score,

                "fixture_match_score":
                    round(
                        match_score,
                        4,
                    ),

                "lambda_home":
                    prediction[
                        "lambda_home"
                    ],

                "model_probability":
                    model_probability,

                "over_odds":
                    over_odds,

                "under_odds":
                    under_odds,

                "overround":
                    overround,

                "market_fair_probability":
                    fair_over,

                "edge":
                    edge,

                "expected_value":
                    expected_value,

                "actual":
                    actual,

                "unit_profit":
                    profit,

                "closing_minutes_before":
                    minutes_before,

                "pinnacle_limit":
                    over_close[
                        "limit"
                    ],
            })

            self.stdout.write(
                f"[{index}/{len(matches)}] "
                f"OK | "
                f"{match.home_team.name} - "
                f"{match.away_team.name} | "
                f"P={model_probability:.3f} "
                f"fair={fair_over:.3f} "
                f"EV={expected_value:+.3f}"
            )

        # =================================================
        # CSV
        # =================================================

        OUTPUT_FILE.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        if rows:

            with open(
                OUTPUT_FILE,
                "w",
                newline="",
                encoding="utf-8",
            ) as file:

                writer = csv.DictWriter(
                    file,
                    fieldnames=(
                        rows[0].keys()
                    ),
                )

                writer.writeheader()
                writer.writerows(
                    rows
                )

        self.stdout.write("")
        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            "COLLECTION FINISHED"
        )

        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            f"Local matches:     "
            f"{len(matches)}"
        )

        self.stdout.write(
            f"Matched with odds: "
            f"{len(rows)}"
        )

        self.stdout.write(
            f"Unmatched:         "
            f"{unmatched}"
        )

        self.stdout.write(
            f"No market:         "
            f"{no_market}"
        )

        self.stdout.write(
            f"No closing pair:   "
            f"{no_closing}"
        )

        self.stdout.write(
            f"Output:            "
            f"{OUTPUT_FILE}"
        )

        self.stdout.write(
            f"No history:        "
            f"{no_history}"
        )
