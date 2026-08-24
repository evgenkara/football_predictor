import random
import time

from curl_cffi import requests

from .cache import FileCache
from .exceptions import (
    SofaScoreChallenge,
    SofaScoreForbidden,
    SofaScoreNotFound,
    SofaScoreRequestError,
)


class SofaScoreClient:

    BASE_URL = "https://api.sofascore.com/api/v1"

    def __init__(
        self,
        cache=None,
        min_request_interval=1.0,
        max_retries=3,
        retry_delay=5.0,
    ):
        self.cache = cache or FileCache()

        self.min_request_interval = min_request_interval
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.challenge_blocked = False
        self._last_request_time = 0.0
        self.request_count = 0

        self._create_session()

    # ======================================================
    # SESSION
    # ======================================================

    def _create_session(self):
        self.session = requests.Session(
            impersonate="chrome"
        )

    def _reset_session(self):
        try:
            self.session.close()
        except Exception:
            pass

        self._create_session()

        # После создания новой сессии не делаем мгновенный запрос.
        self._last_request_time = time.monotonic()

    # ======================================================
    # RATE LIMIT
    # ======================================================

    def _wait(self):
        elapsed = (
            time.monotonic()
            - self._last_request_time
        )

        if elapsed < self.min_request_interval:
            time.sleep(
                self.min_request_interval - elapsed
            )

        # Небольшая случайная добавка.
        jitter = random.uniform(0.2, 0.8)
        time.sleep(jitter)

    # ======================================================
    # GET
    # ======================================================

    def get(
        self,
        endpoint: str,
        use_cache=True,
    ) -> dict:

        if not endpoint.startswith("/"):
            endpoint = f"/{endpoint}"

        url = self.BASE_URL + endpoint

        # --------------------------------------------------
        # CACHE
        # --------------------------------------------------

        if use_cache:
            cached = self.cache.get(url)

            if cached is not None:
                return cached

        if self.challenge_blocked:
            raise SofaScoreChallenge(
                f"SofaScore challenge active: {url}"
            )

        # --------------------------------------------------
        # REQUEST / RETRIES
        # --------------------------------------------------

        last_exception = None

        for attempt in range(
            self.max_retries + 1
        ):

            self._wait()

            try:

                self.request_count += 1

                response = self.session.get(
                    url,
                    timeout=20,
                )

                self._last_request_time = (
                    time.monotonic()
                )

                # ------------------------------------------
                # 403
                # ------------------------------------------

                if response.status_code == 403:
                    reason = None

                    try:
                        payload = response.json()

                        reason = (
                            payload
                            .get("error", {})
                            .get("reason")
                        )

                    except (ValueError, AttributeError):
                        pass


                    if reason == "challenge":

                        self.challenge_blocked = True

                        print(
                            f"[CHALLENGE] SofaScore blocked "
                            f"network requests: {url}"
                        )

                        raise SofaScoreChallenge(
                            f"403 challenge: {url}"
                        )

                    last_exception = (
                        SofaScoreForbidden(
                            f"403 Forbidden: {url}"
                        )
                    )

                    print(
                        f"[403] attempt "
                        f"{attempt + 1}/"
                        f"{self.max_retries + 1}: "
                        f"{url}"
                    )

                    if attempt >= self.max_retries:
                        raise last_exception

                    # После 403 меняем сессию.
                    self._reset_session()

                    # Экспоненциальная пауза
                    # + небольшой random.
                    delay = (
                        self.retry_delay
                        * (2 ** attempt)
                        + random.uniform(1, 3)
                    )

                    print(
                        f"[RETRY] sleeping "
                        f"{delay:.1f}s"
                    )

                    time.sleep(delay)

                    continue

                # ------------------------------------------
                # 404
                # ------------------------------------------

                if response.status_code == 404:
                    raise SofaScoreNotFound(
                        f"404 Not Found: {url}"
                    )

                # ------------------------------------------
                # 5xx
                # ------------------------------------------

                if response.status_code >= 500:

                    last_exception = (
                        SofaScoreRequestError(
                            f"{response.status_code}: "
                            f"{url}"
                        )
                    )

                    if attempt >= self.max_retries:
                        raise last_exception

                    delay = (
                        self.retry_delay
                        * (2 ** attempt)
                    )

                    print(
                        f"[SERVER ERROR] "
                        f"{response.status_code}, "
                        f"retry in {delay:.1f}s"
                    )

                    time.sleep(delay)

                    continue

                # ------------------------------------------
                # Other HTTP errors
                # ------------------------------------------

                response.raise_for_status()

                # ------------------------------------------
                # JSON
                # ------------------------------------------

                try:
                    data = response.json()

                except ValueError as exc:
                    raise SofaScoreRequestError(
                        f"Invalid JSON: {url}"
                    ) from exc

                # ------------------------------------------
                # SAVE CACHE
                # ------------------------------------------

                if use_cache:
                    self.cache.set(
                        url,
                        data,
                    )

                return data

            except (
                SofaScoreForbidden,
                SofaScoreNotFound,
            ):
                raise

            except Exception as exc:

                last_exception = (
                    SofaScoreRequestError(
                        f"Request failed: {url}"
                    )
                )

                if attempt >= self.max_retries:
                    raise last_exception from exc

                delay = (
                    self.retry_delay
                    * (2 ** attempt)
                )

                print(
                    f"[REQUEST ERROR] "
                    f"retry in {delay:.1f}s"
                )

                time.sleep(delay)

        raise last_exception

    # ======================================================
    # CLOSE
    # ======================================================

    def close(self):
        self.session.close()

    # ======================================================
    # COUNTER
    # ======================================================

    def reset_request_count(self):
        self.request_count = 0

    # ======================================================
    # TEAM
    # ======================================================

    def get_team(
        self,
        team_id: int,
    ):
        return self.get(
            f"/team/{team_id}"
        )

    def get_team_last_events(
        self,
        team_id: int,
        page: int = 0,
    ):
        return self.get(
            f"/team/{team_id}/events/last/{page}"
        )

    def get_team_next_events(
        self,
        team_id: int,
        page: int = 0,
    ):
        return self.get(
            f"/team/{team_id}/events/next/{page}"
        )

    # ======================================================
    # EVENT
    # ======================================================

    def get_event(
        self,
        event_id: int,
    ):
        return self.get(
            f"/event/{event_id}"
        )

    def get_event_statistics(
        self,
        event_id: int,
    ):
        return self.get(
            f"/event/{event_id}/statistics"
        )

    def get_event_lineups(
        self,
        event_id: int,
    ):
        return self.get(
            f"/event/{event_id}/lineups"
        )

    def get_event_incidents(
        self,
        event_id: int,
    ):
        return self.get(
            f"/event/{event_id}/incidents"
        )

    def get_tournament_season_last_events(
        self,
        tournament_id: int,
        season_id: int,
        page: int = 0,
    ):
        return self.get(
            f"/unique-tournament/"
            f"{tournament_id}/season/"
            f"{season_id}/events/last/{page}"
        )

    def get_unique_tournament_season_last_events(
        self,
        unique_tournament_id: int,
        season_id: int,
        page: int = 0,
    ):
        return self.get(
            f"/unique-tournament/"
            f"{unique_tournament_id}/"
            f"season/{season_id}/"
            f"events/last/{page}"
        )


    def get_unique_tournament_season_next_events(
        self,
        unique_tournament_id: int,
        season_id: int,
        page: int = 0,
    ):
        return self.get(
            f"/unique-tournament/"
            f"{unique_tournament_id}/"
            f"season/{season_id}/"
            f"events/next/{page}"
    )