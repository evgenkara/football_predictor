from data_collector.sofascore.exceptions import (
    SofaScoreNotFound,
    SofaScoreForbidden,
)
from django.db import transaction
from django.utils import timezone

from data_collector.sofascore.client import SofaScoreClient

from football.models import (
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
)



class HistoricalCollector:

    REQUIRED_DATA_TYPES = {
        RawMatchData.DataType.EVENT,
        RawMatchData.DataType.STATISTICS,
        RawMatchData.DataType.LINEUPS,
        RawMatchData.DataType.INCIDENTS,
    }

    def __init__(self, client=None):
        self.client = client or SofaScoreClient()

    @transaction.atomic
    def collect_event(
        self,
        event_id: int,
        force: bool = False,
    ) -> Match:
        """
        Download one match and save all required raw data.

        If the match already exists and all required raw datasets
        are present, no request to SofaScore is made.

        force=True forces refreshing all raw datasets.
        """

        # ==================================================
        # 1. Check existing match
        # ==================================================

        match = (
            Match.objects
            .select_related(
                "home_team",
                "away_team",
                "tournament",
                "season",
            )
            .filter(sofascore_id=event_id)
            .first()
        )

        if match and not force:

            existing_types = set(
                match.raw_data_items.values_list(
                    "data_type",
                    flat=True,
                )
            )

            if (
                self.REQUIRED_DATA_TYPES
                .issubset(existing_types)
            ):
                print(
                    f"[SKIP] Event {event_id} "
                    f"already fully collected"
                )

                return match

        # ==================================================
        # 2. Event data
        # ==================================================

        event_raw = None

        if match and not force:

            existing_event = (
                match.raw_data_items
                .filter(
                    data_type=RawMatchData.DataType.EVENT
                )
                .first()
            )

            if existing_event:
                event_raw = existing_event.data

        if event_raw is None or force:

            event_raw = self.client.get_event(
                event_id
            )

        event = event_raw["event"]

        # ==================================================
        # 3. Teams
        # ==================================================

        home_team_data = event["homeTeam"]
        away_team_data = event["awayTeam"]

        home_team = self._get_or_create_team(
            home_team_data
        )

        away_team = self._get_or_create_team(
            away_team_data
        )

        # ==================================================
        # 4. Tournament
        # ==================================================

        tournament_data = (
            event.get("tournament")
            or event.get("uniqueTournament")
        )

        if not tournament_data:
            raise ValueError(
                f"Event {event_id} has no tournament"
            )

        tournament = self._get_or_create_tournament(
            tournament_data
        )

        # ==================================================
        # 5. Season
        # ==================================================

        season_data = event.get("season")

        season = None

        if season_data:
            season = self._get_or_create_season(
                tournament,
                season_data,
            )

        # ==================================================
        # 6. Match
        # ==================================================

        start_timestamp = event.get(
            "startTimestamp"
        )

        if start_timestamp is None:
            raise ValueError(
                f"Event {event_id} has no startTimestamp"
            )

        start_datetime = timezone.datetime.fromtimestamp(
            start_timestamp,
            tz=timezone.UTC,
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

        match, created = Match.objects.update_or_create(
            sofascore_id=event_id,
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
                "raw_data": event_raw,
            },
        )

        # ==================================================
        # 7. Event raw data
        # ==================================================

        self._save_raw_data(
            match=match,
            data_type=RawMatchData.DataType.EVENT,
            data=event_raw,
        )

        # ==================================================
        # 8. Statistics
        # ==================================================

        try:
            statistics = self.client.get_event_statistics(
        event_id
    )

            self._save_raw_data(
        match=match,
        data_type=RawMatchData.DataType.STATISTICS,
        data=statistics,
    )

        except SofaScoreNotFound:
            print(
        f"[NO STATISTICS] Event {event_id}"
    )

        # ==================================================
        # 9. Lineups
        # ==================================================

        try:
            lineups = self.client.get_event_lineups(
        event_id
    )

            self._save_raw_data(
        match=match,
        data_type=RawMatchData.DataType.LINEUPS,
        data=lineups,
    )

        except SofaScoreNotFound:
            print(
        f"[NO LINEUPS] Event {event_id}"
    )

        # ==================================================
        # 10. Incidents
        # ==================================================

        try:
            incidents = self.client.get_event_incidents(
        event_id
    )

            self._save_raw_data(
        match=match,
        data_type=RawMatchData.DataType.INCIDENTS,
        data=incidents,
    )

        except SofaScoreNotFound:
            print(
        f"[NO INCIDENTS] Event {event_id}"
    )
        return match
    # ======================================================
    # Helpers
    # ======================================================

    @staticmethod
    def _has_raw_data(
        match,
        data_type,
    ):

        return (
            RawMatchData.objects
            .filter(
                match=match,
                data_type=data_type,
            )
            .exists()
        )

    def _get_or_create_team(self, data):

        sofascore_id = data["id"]

        defaults = {
            "name": data.get("name", ""),
            "slug": data.get("slug", ""),
            "short_name": data.get("shortName", ""),
            "country_code": (
                data
                .get("country", {})
                .get("alpha2", "")
            ),
            "gender": data.get("gender", ""),
            "raw_data": data,
        }

        team, _ = Team.objects.update_or_create(
            sofascore_id=sofascore_id,
            defaults=defaults,
        )

        return team

    def _get_or_create_tournament(self, data):

        sofascore_id = data["id"]

        defaults = {
            "name": data.get("name", ""),
            "slug": data.get("slug", ""),
            "country_code": (
                data
                .get("category", {})
                .get("country", {})
                .get("alpha2", "")
            ),
            "raw_data": data,
        }

        tournament, _ = (
            Tournament.objects.update_or_create(
                sofascore_id=sofascore_id,
                defaults=defaults,
            )
        )

        return tournament

    def _get_or_create_season(
        self,
        tournament,
        data,
    ):

        sofascore_id = data["id"]

        season, _ = Season.objects.update_or_create(
            sofascore_id=sofascore_id,
            defaults={
                "tournament": tournament,
                "name": data.get("name", ""),
                "raw_data": data,
            },
        )

        return season

    @staticmethod
    def _save_raw_data(
        match,
        data_type,
        data,
    ):

        RawMatchData.objects.update_or_create(
            match=match,
            data_type=data_type,
            defaults={
                "data": data,
            },
        )