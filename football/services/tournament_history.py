from django.db import transaction
from django.utils import timezone

from data_collector.sofascore.client import SofaScoreClient
from data_collector.sofascore.exceptions import (
    SofaScoreForbidden,
    SofaScoreNotFound,
    SofaScoreRequestError,
)

from football.models import (
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
)


class TournamentSeasonCollector:

    REQUIRED_DATA_TYPES = {
        RawMatchData.DataType.EVENT,
        RawMatchData.DataType.STATISTICS,
        RawMatchData.DataType.LINEUPS,
        RawMatchData.DataType.INCIDENTS,
    }

    def __init__(self, client=None):
        self.client = client or SofaScoreClient()
        self.details_paused = False

    def collect_season(
        self,
        unique_tournament_id: int,
        season_id: int,
        max_pages: int | None = None,
    ):
        """
        Collect all historical events for one tournament season.

        Example:

            unique_tournament_id=8
            season_id=52376

        means LaLiga 23/24.
        """

        page = 0

        pages = 0
        discovered = 0
        existing = 0
        collected = 0
        failed = 0

        seen_events = set()

        while True:

            if (
                max_pages is not None
                and page >= max_pages
            ):
                break

            print(
                f"[SEASON] Tournament "
                f"{unique_tournament_id}, "
                f"season {season_id}, "
                f"page {page}"
            )

            try:
                data = (
                    self.client
                    .get_unique_tournament_season_last_events(
                        unique_tournament_id=unique_tournament_id,
                        season_id=season_id,
                        page=page,
                    )
                )

            except Exception as exc:
                print(
                    f"[ERROR] Page {page}: {exc}"
                )
                failed += 1
                break

            events = data.get("events", [])

            if not events:
                print(
                    f"[STOP] No events on page {page}"
                )
                break

            pages += 1

            for event in events:

                event_id = event.get("id")

                if not event_id:
                    continue

                if event_id in seen_events:
                    continue

                seen_events.add(event_id)

                discovered += 1

                try:

                    match = Match.objects.filter(
                        sofascore_id=event_id
                    ).first()

                    if match:

                        existing_types = set(
                            match.raw_data_items.values_list(
                                "data_type",
                                flat=True,
                            )
                        )

                        if self.REQUIRED_DATA_TYPES.issubset(
                            existing_types
                        ):
                            existing += 1

                            print(
                                f"[SKIP] Event {event_id}"
                            )

                            continue

                    self._save_event(
                        event=event,
                    )

                    match = Match.objects.get(
                        sofascore_id=event_id
                    )

                    results = self._collect_raw_data(
                        match=match,
                        event_id=event_id,
                    )

                    collected += 1

                    partial_statuses = {
                        "forbidden",
                        "paused",
                        "request_error",
                    }

                    if any(
                        status in partial_statuses
                        for status in results.values()
                    ):
                        print(
                            f"[PARTIAL] Event {event_id} "
                            f"{results}"
                        )
                    else:
                        print(
                            f"[OK] Event {event_id}"
                        )

                except Exception as exc:

                    failed += 1

                    print(
                        f"[FAILED] Event "
                        f"{event_id}: {exc}"
                    )

            if not data.get(
                "hasNextPage",
                False,
            ):
                print(
                    "[STOP] Last page reached"
                )
                break

            page += 1

        return {
            "pages": pages,
            "discovered": discovered,
            "existing": existing,
            "collected": collected,
            "failed": failed,
            "requests": self.client.request_count,
        }

    @transaction.atomic
    def _save_event(self, event):

        home_team = self._get_or_create_team(
            event["homeTeam"]
        )

        away_team = self._get_or_create_team(
            event["awayTeam"]
        )

        tournament_data = (
            event.get("tournament")
            or event.get("uniqueTournament")
        )

        tournament = None

        if tournament_data:

            tournament = (
                self._get_or_create_tournament(
                    tournament_data
                )
            )

        season_data = event.get("season")

        season = None

        if season_data and tournament:

            season = self._get_or_create_season(
                tournament,
                season_data,
            )

        timestamp = event.get(
            "startTimestamp"
        )

        if timestamp is None:
            raise ValueError(
                f"Event {event['id']} "
                "has no startTimestamp"
            )

        start_datetime = (
            timezone.datetime.fromtimestamp(
                timestamp,
                tz=timezone.UTC,
            )
        )

        home_score = (
            event
            .get("homeScore", {})
            .get("current")
        )

        away_score = (
            event
            .get("awayScore", {})
            .get("current")
        )

        match, _ = Match.objects.update_or_create(
            sofascore_id=event["id"],
            defaults={
                "home_team": home_team,
                "away_team": away_team,
                "tournament": tournament,
                "season": season,
                "start_timestamp": start_datetime,
                "status": (
                    event
                    .get("status", {})
                    .get("type", "")
                ),
                "home_score": home_score,
                "away_score": away_score,
                "raw_data": {
                    "event": event,
                },
            },
        )

        RawMatchData.objects.update_or_create(
            match=match,
            data_type=RawMatchData.DataType.EVENT,
            defaults={
                "data": {
                    "event": event,
                },
            },
        )

        return match

    def _collect_raw_data(
        self,
        match,
        event_id,
    ):

        results = {}

        results["statistics"] = self._collect_one(
            match=match,
            event_id=event_id,
            data_type=RawMatchData.DataType.STATISTICS,
            getter=self.client.get_event_statistics,
        )

        results["lineups"] = self._collect_one(
            match=match,
            event_id=event_id,
            data_type=RawMatchData.DataType.LINEUPS,
            getter=self.client.get_event_lineups,
        )

        results["incidents"] = self._collect_one(
            match=match,
            event_id=event_id,
            data_type=RawMatchData.DataType.INCIDENTS,
            getter=self.client.get_event_incidents,
        )

        return results

    def _collect_one(
        self,
        match,
        event_id,
        data_type,
        getter,
    ):

        # Уже собрано
        if RawMatchData.objects.filter(
            match=match,
            data_type=data_type,
        ).exists():
            return "exists"

        # После глобального 403 не долбим SofaScore
        # оставшуюся часть текущего запуска.
        if self.details_paused:

            print(
                f"[SKIP {data_type.upper()}] "
                f"Event {event_id} "
                f"(details paused)"
            )

            return "paused"

        try:

            data = getter(event_id)

            RawMatchData.objects.update_or_create(
                match=match,
                data_type=data_type,
                defaults={
                    "data": data,
                },
            )

            return "ok"

        except SofaScoreNotFound:

            print(
                f"[NO {data_type.upper()}] "
                f"Event {event_id}"
            )

            return "not_found"

        except SofaScoreForbidden:

            print(
                f"[403 {data_type.upper()}] "
                f"Event {event_id}"
            )

            print(
                "[DETAILS PAUSED] "
                "SofaScore detail requests are paused "
                "until the next collector run."
            )

            self.details_paused = True

            return "forbidden"

        except SofaScoreRequestError as exc:

            print(
                f"[REQUEST ERROR {data_type.upper()}] "
                f"Event {event_id}: {exc}"
            )

            return "request_error"

    @staticmethod
    def _get_or_create_team(data):

        team, _ = Team.objects.update_or_create(
            sofascore_id=data["id"],
            defaults={
                "name": data.get("name", ""),
                "slug": data.get("slug", ""),
                "short_name": data.get(
                    "shortName",
                    "",
                ),
                "country_code": (
                    data
                    .get("country", {})
                    .get("alpha2", "")
                ),
                "gender": data.get(
                    "gender",
                    "",
                ),
                "raw_data": data,
            },
        )

        return team

    @staticmethod
    def _get_or_create_tournament(data):

        tournament, _ = (
            Tournament.objects.update_or_create(
                sofascore_id=data["id"],
                defaults={
                    "name": data.get(
                        "name",
                        "",
                    ),
                    "slug": data.get(
                        "slug",
                        "",
                    ),
                    "country_code": (
                        data
                        .get("category", {})
                        .get("country", {})
                        .get("alpha2", "")
                    ),
                    "raw_data": data,
                },
            )
        )

        return tournament

    @staticmethod
    def _get_or_create_season(
        tournament,
        data,
    ):

        season, _ = Season.objects.update_or_create(
            sofascore_id=data["id"],
            defaults={
                "tournament": tournament,
                "name": data.get(
                    "name",
                    "",
                ),
                "raw_data": data,
            },
        )

        return season