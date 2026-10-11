import hashlib
import json
import os
import time

from pathlib import Path

import requests

from data_collector.api_football.quota import DailyQuota, QuotaPaused

from dotenv import load_dotenv


load_dotenv(".env")


class ApiFootballError(Exception):
    pass


class ApiFootballClient:

    BASE_URL = (
        "https://v3.football.api-sports.io"
    )

    def __init__(
        self,
        api_key=None,
        cache_dir="cache/api_football_client",
        min_request_interval=None,
        max_retries=3,
    ):

        self.api_key = (
            api_key
            or os.getenv(
                "API_FOOTBALL_API_KEY"
            )
        )

        if not self.api_key:
            raise RuntimeError(
                "API_FOOTBALL_API_KEY "
                "not found"
            )

        self.cache_dir = Path(
            cache_dir
        )

        self.cache_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.min_request_interval = (
            float(
                min_request_interval
                if min_request_interval is not None
                else os.getenv(
                    "API_FOOTBALL_REQUEST_INTERVAL",
                    "0.35",
                )
            )
        )

        self.daily_limit = int(
            os.getenv(
                "API_FOOTBALL_DAILY_LIMIT",
                "7500",
            )
        )

        self.daily_reserve = int(
            os.getenv(
                "API_FOOTBALL_DAILY_RESERVE",
                "100",
            )
        )

        self.minute_limit = int(
            os.getenv(
                "API_FOOTBALL_MINUTE_LIMIT",
                "200",
            )
        )

        self.quota = DailyQuota.from_environment()
        self.daily_remaining = None
        if self.quota is not None:
            with self.quota.state() as state:
                self.daily_remaining = state["remaining"]
        self.minute_remaining = None
        self.daily_limit_from_api = None
        self.minute_limit_from_api = None

        self.max_retries = (
            max_retries
        )

        self._last_request_time = 0.0

        self.request_count = 0
        self.cache_hits = 0

        self.session = (
            requests.Session()
        )

        self.session.headers.update({
            "x-apisports-key":
                self.api_key,
        })
        # P36.11B: append-only HTTP response observation, two flags required.
        # Intentionally installed LAST in __init__, after session and quota exist.
        if (
            os.environ.get('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE') == '1'
            and os.environ.get('MAGICSCORE_P36_HTTP_OBSERVER') == '1'
        ):
            if self.quota is None or self.quota.consumer != 'match_center':
                raise RuntimeError('P36.11B requires match_center quota consumer')
            from pathlib import Path as _P3611Path
            from data_collector.api_football.immutable_http_observer import (
                install_response_observer as _p3611_install_observer,
            )
            _p3611_install_observer(
                self,
                _P3611Path(__file__).resolve().parents[2]
                / 'artifacts' / 'provider_audits'
                / 'p36_11_api_football_main_http_observations',
            )

    def get_fixtures_by_ids(
        self,
        fixture_ids,
        use_cache=True,
    ):

        fixture_ids = [
            str(fixture_id)
            for fixture_id
            in fixture_ids
        ]

        if not fixture_ids:

            return {
                "response": [],
                "results": 0,
            }

        if len(fixture_ids) > 20:

            raise ValueError(
                "Maximum 20 fixture IDs "
                "per API-Football batch"
            )

        return self.get(
            "fixtures",
            {
                "ids":
                    "-".join(
                        fixture_ids
                    )
            },
            use_cache=use_cache,
        )

    # ================================================
    # CACHE
    # ================================================

    def _cache_key(
        self,
        endpoint,
        params,
    ):

        payload = json.dumps(
            {
                "endpoint":
                    endpoint,

                "params":
                    params or {},
            },
            sort_keys=True,
            separators=(
                ",",
                ":",
            ),
        )

        return hashlib.sha256(
            payload.encode(
                "utf-8"
            )
        ).hexdigest()

    def _cache_path(
        self,
        endpoint,
        params,
    ):

        return (
            self.cache_dir
            / (
                self._cache_key(
                    endpoint,
                    params,
                )
                + ".json"
            )
        )

    def _cache_get(
        self,
        endpoint,
        params,
    ):

        path = self._cache_path(
            endpoint,
            params,
        )

        if not path.exists():
            return None

        try:

            with path.open(
                "r",
                encoding="utf-8",
            ) as file:

                payload = json.load(
                    file
                )

            self.cache_hits += 1

            return payload[
                "data"
            ]

        except (
            json.JSONDecodeError,
            KeyError,
            OSError,
        ):

            return None

    def _cache_set(
        self,
        endpoint,
        params,
        data,
    ):

        path = self._cache_path(
            endpoint,
            params,
        )

        payload = {
            "timestamp":
                time.time(),

            "endpoint":
                endpoint,

            "params":
                params or {},

            "data":
                data,
        }

        with path.open(
            "w",
            encoding="utf-8",
        ) as file:

            json.dump(
                payload,
                file,
                ensure_ascii=False,
            )

    # ================================================
    # RATE LIMIT
    # ================================================

    def _wait(self):

        elapsed = (
            time.monotonic()
            - self._last_request_time
        )

        if (
            self._last_request_time
            and
            elapsed
            < self.min_request_interval
        ):

            time.sleep(
                self.min_request_interval
                - elapsed
            )

    def _update_rate_limits(
        self,
        response,
    ):
        def parse_int(value):
            try:
                return int(value)
            except (
                TypeError,
                ValueError,
            ):
                return None

        self.daily_remaining = parse_int(
            response.headers.get(
                "x-ratelimit-requests-remaining"
            )
        )

        self.minute_remaining = parse_int(
            response.headers.get(
                "X-RateLimit-Remaining"
            )
        )
    # ================================================
    # REQUEST
    # ================================================

    def get(
        self,
        endpoint,
        params=None,
        use_cache=True,
        before_request=None,
    ):

        endpoint = (
            endpoint.lstrip("/")
        )

        params = params or {}

        if use_cache:

            cached = (
                self._cache_get(
                    endpoint,
                    params,
                )
            )

            if cached is not None:
                return cached

        url = (
            f"{self.BASE_URL}/"
            f"{endpoint}"
        )

        for attempt in range(
            self.max_retries + 1
        ):
            if before_request is not None:
                before_request()

            if (
                self.daily_remaining
                is not None
                and self.daily_remaining
                <= self.daily_reserve
            ):
                if self.quota is not None:
                    raise QuotaPaused("daily_reserve", self.daily_remaining)
                raise ApiFootballError(
                    "Daily API reserve reached: "
                    f"{self.daily_remaining} "
                    "requests remaining"
                )
            self._wait()
            # Pacing may cross the prospective boundary; recheck before debit/transport.
            if before_request is not None:
                before_request()

            quota_day = None
            if self.quota is not None:
                try:
                    quota_day, self.daily_remaining = self.quota.charge(self.daily_reserve)
                except QuotaPaused as exc:
                    self.daily_remaining = exc.remaining
                    raise

            self.request_count += 1
            response = (
                self.session.get(
                    url,
                    params=params,
                    timeout=60,
                )
            )

            self._last_request_time = (
                time.monotonic()
            )

            def to_int(value):
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return None


            self.daily_limit_from_api = to_int(
                response.headers.get(
                    "x-ratelimit-requests-limit"
                )
            )

            self.daily_remaining = to_int(
                response.headers.get(
                    "x-ratelimit-requests-remaining"
                )
            )

            self.minute_limit_from_api = to_int(
                response.headers.get(
                    "X-RateLimit-Limit"
                )
            )

            self.minute_remaining = to_int(
                response.headers.get(
                    "X-RateLimit-Remaining"
                )
            )
            self._update_rate_limits(
                response
            )

            if self.quota is not None:
                self.daily_remaining = self.quota.observe(quota_day, self.daily_remaining)

            # ----------------------------------------
            # RATE LIMIT
            # ----------------------------------------

            if (
                response.status_code
                == 429
            ):

                if attempt >= self.max_retries:
                    raise ApiFootballError(
                        "HTTP 429 after maximum retries"
                    )

                retry_after = (
                    response.headers.get(
                        "Retry-After"
                    )
                )

                try:
                    sleep_for = float(
                        retry_after
                    )
                except (
                    TypeError,
                    ValueError,
                ):
                    sleep_for = 5.0

                time.sleep(
                    max(
                        sleep_for,
                        1.0,
                    )
                )

                continue



            if (
                response.status_code
                != 200
            ):

                raise ApiFootballError(
                    f"HTTP "
                    f"{response.status_code}: "
                    f"{response.text[:1000]}"
                )

            try:

                data = (
                    response.json()
                )

            except ValueError as exc:

                raise ApiFootballError(
                    "Invalid JSON response"
                ) from exc

            errors = (
                data.get("errors")
            )

            if errors:

                raise ApiFootballError(
                    f"API error: "
                    f"{errors}"
                )

            if use_cache:

                self._cache_set(
                    endpoint,
                    params,
                    data,
                )

            return data

        raise ApiFootballError(
            "Request failed"
        )

    # ================================================
    # FOOTBALL METHODS
    # ================================================
    def get_fixtures_by_ids(
        self,
        fixture_ids,
        use_cache=True,
    ):
        fixture_ids = [
            str(fixture_id)
            for fixture_id in fixture_ids
        ]

        if not fixture_ids:
            return {
                "response": [],
                "results": 0,
            }

        if len(fixture_ids) > 20:
            raise ValueError(
                "API-Football accepts "
                "maximum 20 fixture IDs"
            )

        return self.get(
            "fixtures",
            {
                "ids":
                    "-".join(
                        fixture_ids
                    ),
            },
            use_cache=use_cache,
        )

    def get_league(
        self,
        league_id,
        season,
    ):

        return self.get(
            "leagues",
            {
                "id":
                    league_id,

                "season":
                    season,
            },
        )

    def get_fixtures(
        self,
        league_id,
        season,
        status=None,
    ):

        params = {
            "league":
                league_id,

            "season":
                season,
        }

        if status:
            params["status"] = (
                status
            )

        return self.get(
            "fixtures",
            params,
        )

    def get_fixture_statistics(
        self,
        fixture_id,
    ):

        return self.get(
            "fixtures/statistics",
            {
                "fixture":
                    fixture_id,
            },
        )

    def get_fixture_lineups(
        self,
        fixture_id,
    ):

        return self.get(
            "fixtures/lineups",
            {
                "fixture":
                    fixture_id,
            },
        )

    def get_fixture_events(
        self,
        fixture_id,
    ):

        return self.get(
            "fixtures/events",
            {
                "fixture":
                    fixture_id,
            },
        )

    def close(self):
        self.session.close()
