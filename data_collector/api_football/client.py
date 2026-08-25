import hashlib
import json
import os
import time

from pathlib import Path

import requests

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
        min_request_interval=6.5,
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
            min_request_interval
        )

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

    # ================================================
    # REQUEST
    # ================================================

    def get(
        self,
        endpoint,
        params=None,
        use_cache=True,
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

            self._wait()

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

            self.request_count += 1

            # ----------------------------------------
            # RATE LIMIT
            # ----------------------------------------

            if (
                response.status_code
                == 429
            ):

                if (
                    attempt
                    >= self.max_retries
                ):
                    raise ApiFootballError(
                        "HTTP 429 after "
                        "maximum retries"
                    )

                time.sleep(65)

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
