from django.db.models import Q
from django.utils import timezone

from football.models import (
    Match,
    Season,
    Team,
    Tournament,
)

from data_collector.sofascore.client import SofaScoreClient


class TeamMatchHistory:

    def __init__(self, team):
        self.team = team

    def previous_matches(
        self,
        before,
        limit=10,
        competition=None,
        official_only=False,
    ):
        queryset = Match.objects.filter(
            Q(home_team=self.team)
            | Q(away_team=self.team),
            start_timestamp__lt=before,
            status="finished",
        )

        if competition is not None:
            queryset = queryset.filter(
                tournament=competition
            )

        if official_only:
            queryset = queryset.exclude(
                tournament__name="Club Friendly Games"
            )

        return list(
            queryset
            .select_related(
                "home_team",
                "away_team",
                "tournament",
                "season",
            )
            .order_by("-start_timestamp")[:limit]
        )

    def last_3(self, before):
        return self.previous_matches(
            before=before,
            limit=3,
        )

    def last_5(self, before):
        return self.previous_matches(
            before=before,
            limit=5,
        )

    def last_10(self, before):
        return self.previous_matches(
            before=before,
            limit=10,
        )


# =========================================================
# TEAM HISTORY COLLECTOR
# =========================================================

class TeamHistoryCollector:

    def __init__(
        self,
        client=None,
    ):
        self.client = client or SofaScoreClient()

    # =====================================================
    # PUBLIC
    # =====================================================

    def collect_team(
        self,
        team_id: int,
        max_pages: int = 1,
    ):
        """
        Collect historical matches using SofaScore
        team history endpoint.

        IMPORTANT:

        We use data directly from:

            /team/{team_id}/events/last/{page}

        Therefore we do NOT call:

            /event/{event_id}

        for every discovered match.

        Detailed match data will be collected separately.
        """

        if max_pages < 1:
            raise ValueError(
                "max_pages must be >= 1"
            )

        pages = 0
        discovered = 0
        already_in_db = 0
        collected = 0
        failed = 0

        seen_events = set()

        for page in range(max_pages):

            print(
                f"[HISTORY] Team {team_id} "
                f"page {page}"
            )

            try:
                data = (
                    self.client
                    .get_team_last_events(
                        team_id=team_id,
                        page=page,
                    )
                )

            except Exception as exc:
                print(
                    f"[ERROR] Team {team_id}, "
                    f"page {page}: {exc}"
                )

                failed += 1
                continue

            events = data.get(
                "events",
                [],
            )

            if not events:
                print(
                    f"[STOP] No events "
                    f"on page {page}"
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

                # ---------------------------------------------
                # Check whether match already exists.
                # ---------------------------------------------

                existing = (
                    Match.objects
                    .filter(
                        sofascore_id=event_id
                    )
                    .first()
                )

                if existing:
                    already_in_db += 1

                    print(
                        f"[SKIP] Event "
                        f"{event_id}"
                    )

                    continue

                # ---------------------------------------------
                # Save match directly from history event.
                # ---------------------------------------------

                try:
                    self._save_event(
                        event
                    )

                    collected += 1

                    print(
                        f"[OK] Event "
                        f"{event_id}"
                    )

                except Exception as exc:
                    failed += 1

                    print(
                        f"[FAILED] Event "
                        f"{event_id}: {exc}"
                    )

        return {
            "pages": pages,
            "discovered": discovered,
            "already_in_db": already_in_db,
            "collected": collected,
            "failed": failed,
            "requests": self.client.request_count,
        }

    # =====================================================
    # SAVE EVENT
    # =====================================================

    def _save_event(self, event):

        event_id = event["id"]

        # -------------------------------------------------
        # Teams
        # -------------------------------------------------

        home_team_data = event.get(
            "homeTeam"
        )

        away_team_data = event.get(
            "awayTeam"
        )

        if not home_team_data:
            raise ValueError(
                f"Event {event_id}: "
                f"missing homeTeam"
            )

        if not away_team_data:
            raise ValueError(
                f"Event {event_id}: "
                f"missing awayTeam"
            )

        home_team = (
            self._get_or_create_team(
                home_team_data
            )
        )

        away_team = (
            self._get_or_create_team(
                away_team_data
            )
        )

        # -------------------------------------------------
        # Tournament
        # -------------------------------------------------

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

        # -------------------------------------------------
        # Season
        # -------------------------------------------------

        season = None

        season_data = event.get(
            "season"
        )

        if (
            season_data
            and tournament is not None
        ):
            season = (
                self._get_or_create_season(
                    tournament,
                    season_data,
                )
            )

        # -------------------------------------------------
        # Timestamp
        # -------------------------------------------------

        start_timestamp = event.get(
            "startTimestamp"
        )

        if start_timestamp is None:
            raise ValueError(
                f"Event {event_id}: "
                f"missing startTimestamp"
            )

        start_datetime = (
            timezone.datetime.fromtimestamp(
                start_timestamp,
                tz=timezone.UTC,
            )
        )

        # -------------------------------------------------
        # Scores
        # -------------------------------------------------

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

        # -------------------------------------------------
        # Status
        # -------------------------------------------------

        status = (
            event
            .get("status", {})
            .get("type", "")
        )

        # -------------------------------------------------
        # Match
        # -------------------------------------------------

        Match.objects.update_or_create(
            sofascore_id=event_id,
            defaults={
                "home_team": home_team,
                "away_team": away_team,
                "tournament": tournament,
                "season": season,
                "start_timestamp": start_datetime,
                "status": status,
                "home_score": home_score,
                "away_score": away_score,
                "raw_data": event,
            },
        )

    # =====================================================
    # TEAM
    # =====================================================

    @staticmethod
    def _get_or_create_team(data):

        sofascore_id = data["id"]

        defaults = {
            "name": data.get(
                "name",
                "",
            ),

            "slug": data.get(
                "slug",
                "",
            ),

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
        }

        team, _ = (
            Team.objects.update_or_create(
                sofascore_id=sofascore_id,
                defaults=defaults,
            )
        )

        return team

    # =====================================================
    # TOURNAMENT
    # =====================================================

    @staticmethod
    def _get_or_create_tournament(data):

        sofascore_id = data["id"]

        defaults = {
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
        }

        tournament, _ = (
            Tournament.objects.update_or_create(
                sofascore_id=sofascore_id,
                defaults=defaults,
            )
        )

        return tournament

    # =====================================================
    # SEASON
    # =====================================================

    @staticmethod
    def _get_or_create_season(
        tournament,
        data,
    ):

        sofascore_id = data["id"]

        season, _ = (
            Season.objects.update_or_create(
                sofascore_id=sofascore_id,
                defaults={
                    "tournament": tournament,
                    "name": data.get(
                        "name",
                        "",
                    ),
                    "raw_data": data,
                },
            )
        )

        return season