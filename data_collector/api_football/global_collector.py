from datetime import timedelta

from data_collector.api_football.quota import QuotaPaused
from data_collector.api_football.archive_policy import completion_blockers

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from data_collector.api_football.client import (
    ApiFootballClient,
    ApiFootballError,
)

from data_collector.models import (
    ApiFootballHistoricalCursor,
)

from football.models import (
    Team,
    Tournament,
    Season,
    Match,
    RawMatchData,
    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    ExternalSeasonId,
    ExternalMatchId,
)


PROVIDER = ExternalProvider.API_FOOTBALL


FINISHED_STATUSES = {
    "FT",
    "AET",
    "PEN",
}


STATUS_MAP = {
    # A provider TBD fixture can carry a provisional timestamp, but it is not
    # a confirmed scheduled kickoff.  Keep that distinction all the way to
    # public product surfaces.
    "TBD": "tbd",
    "NS": "scheduled",

    "1H": "live",
    "HT": "live",
    "2H": "live",
    "ET": "live",
    "BT": "live",
    "P": "live",
    "INT": "interrupted",
    "SUSP": "suspended",

    "FT": "finished",
    "AET": "finished",
    "PEN": "finished",

    "PST": "postponed",
    "CANC": "cancelled",
    "ABD": "abandoned",
    "AWD": "awarded",
    "WO": "walkover",
}


class HistoricalBackfillPaused(Exception):
    """Internal signal for a normal quota pause."""


class GlobalApiFootballCollector:
    """
    Global historical API-Football collector.

    Workflow:

        discovery by UTC date
            ->
        canonical entities
            ->
        fixture IDs
            ->
        batches of max 20
            ->
        fixture/events/statistics/lineups/players
            ->
        PostgreSQL

    The cursor is persistent.

    A date is advanced only when every discovered
    fixture for that date has a stored FIXTURE raw block.

    Therefore the process can be killed and restarted
    safely at any moment.
    """

    BATCH_SIZE = 20

    def __init__(
        self,
        cursor=None,
        max_requests=6500,
        request_interval=0.25,
        daily_reserve=100,
        logger=None,
        client=None,
    ):
        self.cursor = cursor
        self.max_requests = max_requests
        self.daily_reserve = daily_reserve

        self.client = client or ApiFootballClient(
            min_request_interval=(
                request_interval
            ),
        )

        # Keep the client's retry-level guard aligned with
        # this historical run's configured reserve. Other
        # collectors retain their own configuration.
        self.client.daily_reserve = daily_reserve

        self.logger = logger or print

        self.stop_reason = None
        self._reserve_message_logged = False
        self._max_requests_message_logged = False

        self._team_cache = {}
        self._tournament_cache = {}
        self._season_cache = {}

        self.matches_created = 0
        self.matches_existing = 0

    # =====================================================
    # PUBLIC
    # =====================================================

    def run(self):

        if self.cursor is None:
            raise RuntimeError(
                "Historical run requires a cursor"
            )

        if self.cursor.phase == ApiFootballHistoricalCursor.Phase.COMPLETE:
            blockers = completion_blockers(self.cursor)
            self.client.close()
            if blockers:
                raise RuntimeError('Invalid complete archive: ' + ', '.join(blockers))
            self.stop_reason = 'completed'
            return self.summary()
        self.cursor.last_run_at = (
            timezone.now()
        )

        self.cursor.last_error = ""

        self.cursor.save(
            update_fields=[
                "last_run_at",
                "last_error",
                "updated_at",
            ]
        )

        try:

            while True:

                if (
                    self.cursor.phase
                    ==
                    ApiFootballHistoricalCursor
                    .Phase
                    .COMPLETE
                ):
                    break

                if (
                    self.cursor.next_date
                    <
                    self.cursor.start_date
                ):
                    self._mark_complete()
                    break

                if (
                    self.cursor.phase
                    ==
                    ApiFootballHistoricalCursor
                    .Phase
                    .DISCOVERY
                ):
                    self._discover_current_date()

                if (
                    self.cursor.phase
                    ==
                    ApiFootballHistoricalCursor
                    .Phase
                    .DETAILS
                ):

                    completed = (
                        self._collect_current_date_details()
                    )

                    if not completed:
                        break

        except QuotaPaused as exc:
            self.stop_reason = exc.reason

        except HistoricalBackfillPaused:

            # Reaching either quota boundary is an expected,
            # restartable pause. The cursor deliberately stays
            # at the first unrequested unit of work.
            pass

        except Exception as exc:

            self.cursor.last_error = (
                f"{type(exc).__name__}: "
                f"{exc}"
            )

            self.cursor.save(
                update_fields=[
                    "last_error",
                    "updated_at",
                ]
            )

            raise

        finally:

            self.cursor.api_requests_used += (
                self.client.request_count
            )

            self.cursor.last_run_at = (
                timezone.now()
            )

            self.cursor.save(
                update_fields=[
                    "api_requests_used",
                    "last_run_at",
                    "updated_at",
                ]
            )

            self.client.close()

        if (
            self.cursor.phase
            ==
            ApiFootballHistoricalCursor
            .Phase
            .COMPLETE
        ):
            self.stop_reason = "completed"

        return self.summary()

    # =====================================================
    # DISCOVERY
    # =====================================================

    def _discover_current_date(self):

        current_date = (
            self.cursor.next_date
        )

        self._log("")
        self._log(
            "=" * 100
        )

        self._log(
            f"DISCOVERY {current_date}"
        )

        data = self._request(
            "fixtures",
            {
                "date":
                    current_date.isoformat(),

                "timezone":
                    "UTC",
            },
            use_cache=False,
        )

        paging = (
            data.get("paging")
            or {}
        )

        total_pages = (
            paging.get("total", 1)
        )

        if (
            total_pages
            not in (
                None,
                0,
                1,
            )
        ):
            raise ApiFootballError(
                "Unexpected fixtures pagination: "
                f"{paging}"
            )

        rows = (
            data.get("response")
            or []
        )

        fixture_ids = []

        with transaction.atomic():

            for row in rows:

                fixture_id = (
                    self._upsert_fixture(
                        row
                    )
                )

                fixture_ids.append(
                    fixture_id
                )

        self.cursor.current_fixture_ids = (
            fixture_ids
        )

        self.cursor.fixtures_discovered += (
            len(fixture_ids)
        )

        self.cursor.phase = (
            ApiFootballHistoricalCursor
            .Phase
            .DETAILS
        )

        self.cursor.save(
            update_fields=[
                "current_fixture_ids",
                "fixtures_discovered",
                "phase",
                "updated_at",
            ]
        )

        self._log(
            f"Fixtures discovered: "
            f"{len(fixture_ids)}"
        )

        self._log(
            f"API requests this run: "
            f"{self.client.request_count}/"
            f"{self.max_requests}"
        )

    # =====================================================
    # DETAILS
    # =====================================================

    def _collect_current_date_details(
        self,
    ):

        fixture_ids = [
            str(fixture_id)
            for fixture_id
            in (
                self.cursor
                .current_fixture_ids
                or []
            )
        ]

        pending = (
            self._pending_fixture_ids(
                fixture_ids
            )
        )

        self._log(
            f"Details pending: "
            f"{len(pending)}/"
            f"{len(fixture_ids)}"
        )

        if not pending:

            self._complete_current_date()

            return True

        for offset in range(
            0,
            len(pending),
            self.BATCH_SIZE,
        ):

            batch = pending[
                offset:
                offset + self.BATCH_SIZE
            ]

            data = self._request(
                "fixtures",
                {
                    "ids":
                        "-".join(
                            batch
                        )
                },
                use_cache=False,
            )

            saved = (
                self._store_detail_batch(
                    requested_ids=batch,
                    data=data,
                )
            )

            self.cursor.detail_batches_completed += 1

            self.cursor.detailed_fixtures_saved += (
                saved
            )

            self.cursor.save(
                update_fields=[
                    "detail_batches_completed",
                    "detailed_fixtures_saved",
                    "updated_at",
                ]
            )

            self._log(
                f"Batch: {len(batch):2d} | "
                f"saved: {saved:2d} | "
                f"requests: "
                f"{self.client.request_count}/"
                f"{self.max_requests}"
            )

        # Recheck database instead of trusting memory.

        pending_after = (
            self._pending_fixture_ids(
                fixture_ids
            )
        )

        if pending_after:

            raise RuntimeError(
                "Date details incomplete after "
                "batch processing: "
                f"{len(pending_after)} pending"
            )

        self._complete_current_date()

        return True

    # =====================================================
    # DETAIL STORAGE
    # =====================================================

    def _store_detail_batch(
        self,
        requested_ids,
        data,
    ):

        rows = (
            data.get("response")
            or []
        )

        row_map = {}

        for row in rows:

            fixture_id = str(
                row.get(
                    "fixture",
                    {}
                ).get("id")
            )

            row_map[
                fixture_id
            ] = row

        missing = [
            fixture_id
            for fixture_id
            in requested_ids
            if fixture_id
            not in row_map
        ]

        if missing:

            raise ApiFootballError(
                "Batch response missing fixture IDs: "
                + ", ".join(missing)
            )

        links = {
            link.external_id:
                link.match
            for link in (
                ExternalMatchId.objects
                .filter(
                    provider=PROVIDER,
                    external_id__in=(
                        requested_ids
                    ),
                )
                .select_related(
                    "match"
                )
            )
        }

        saved = 0

        with transaction.atomic():

            for fixture_id in (
                requested_ids
            ):

                row = (
                    row_map[
                        fixture_id
                    ]
                )

                match = (
                    links.get(
                        fixture_id
                    )
                )

                if match is None:

                    raise RuntimeError(
                        "ExternalMatchId missing "
                        f"for fixture "
                        f"{fixture_id}"
                    )

                self._refresh_match(
                    match,
                    row,
                )

                self._store_detail_rows(
                    match=match,
                    fixture_id=fixture_id,
                    row=row,
                )

                saved += 1

        return saved

    def _store_detail_rows(
        self,
        match,
        fixture_id,
        row,
    ):

        base_fixture = {
            key:
                value
            for key, value
            in row.items()
            if key
            not in {
                "events",
                "lineups",
                "statistics",
                "players",
            }
        }

        self._store_raw(
            match,
            RawMatchData.DataType.FIXTURE,
            {
                "get":
                    "fixtures",

                "parameters": {
                    "id":
                        fixture_id,
                },

                "errors": [],

                "results": 1,

                "response": [
                    base_fixture
                ],
            },
        )

        # Bulk LIVE snapshots generally omit timeline/detail keys. Never
        # synthesize empty subresources from absence of those keys.
        for key, data_type, endpoint in (
            ("events", RawMatchData.DataType.EVENT, "fixtures/events"),
            ("statistics", RawMatchData.DataType.STATISTICS, "fixtures/statistics"),
            ("lineups", RawMatchData.DataType.LINEUPS, "fixtures/lineups"),
            ("players", RawMatchData.DataType.PLAYERS, "fixtures/players"),
        ):
            if key not in row or not isinstance(row[key], list):
                continue
            response = row[key]
            if not response and data_type != RawMatchData.DataType.EVENT:
                continue
            self._store_raw(
                match, data_type,
                self._subresource_envelope(
                    endpoint=endpoint, fixture_id=fixture_id, response=response,
                ),
            )

    @staticmethod
    def _subresource_envelope(
        endpoint,
        fixture_id,
        response,
    ):

        return {
            "get":
                endpoint,

            "parameters": {
                "fixture":
                    fixture_id,
            },

            "errors": [],

            "results":
                len(response),

            "response":
                response,
        }

    @staticmethod
    def _store_raw(match, data_type, data):
        from django.db import transaction

        if data_type in (RawMatchData.DataType.EVENT, RawMatchData.DataType.LINEUPS):
            new_rows = data.get("response") if isinstance(data, dict) else None
            if isinstance(new_rows, list) and not new_rows:
                existing = RawMatchData.objects.filter(
                    match=match, provider=PROVIDER, data_type=data_type,
                ).values_list("data", flat=True).first()
                old_rows = existing.get("response") if isinstance(existing, dict) else None
                if isinstance(old_rows, list) and old_rows:
                    # A transient empty reply must not erase events or lineups.
                    return

        if data_type != RawMatchData.DataType.STATISTICS:
            RawMatchData.objects.update_or_create(
                match=match,
                provider=PROVIDER,
                data_type=data_type,
                defaults={"data": data},
            )
            return

        def usable_fields(payload):
            if not isinstance(payload, dict):
                return None
            blocks = payload.get("response")
            if not isinstance(blocks, list) or len(blocks) != 2:
                return None

            result = {}
            for block in blocks:
                if not isinstance(block, dict):
                    return None
                team = block.get("team") or {}
                team_id = team.get("id")
                if team_id is None or str(team_id) in result:
                    return None

                stats = block.get("statistics") or []
                fields = {
                    str(item["type"])
                    for item in stats
                    if isinstance(item, dict)
                    and item.get("type")
                    and item.get("value") is not None
                    and item.get("value") != ""
                }
                if not fields:
                    return None

                result[str(team_id)] = fields

            return result

        with transaction.atomic():
            raw, created = (
                RawMatchData.objects.select_for_update()
                .get_or_create(
                    match=match,
                    provider=PROVIDER,
                    data_type=data_type,
                    defaults={"data": data},
                )
            )

            if created or raw.data == data:
                return

            old_fields = usable_fields(raw.data)
            new_fields = usable_fields(data)

            if not new_fields:
                return

            old_blocks = (raw.data or {}).get("response") or []
            old_ids = {
                str(b["team"]["id"])
                for b in old_blocks
                if isinstance(b, dict)
                and isinstance(b.get("team"), dict)
                and b["team"].get("id") is not None
            }

            if len(old_ids) == 2 and old_ids != set(new_fields):
                return

            if old_fields:
                if set(old_fields) != set(new_fields):
                    return
                if any(
                    not fields.issubset(new_fields[team_id])
                    for team_id, fields in old_fields.items()
                ):
                    return

            raw.data = data
            raw.normalization_status = (
                RawMatchData.NormalizationStatus.PENDING
            )
            raw.normalization_attempts = 0
            raw.normalization_error = ""
            raw.normalized_at = None

            raw.save(update_fields=[
                "data",
                "normalization_status",
                "normalization_attempts",
                "normalization_error",
                "normalized_at",
                "fetched_at",
                "updated_at",
            ])

    # =====================================================
    # PENDING DETAILS
    # =====================================================

    def _pending_fixture_ids(
        self,
        fixture_ids,
    ):

        if not fixture_ids:
            return []

        links = list(
            ExternalMatchId.objects
            .filter(
                provider=PROVIDER,
                external_id__in=(
                    fixture_ids
                ),
            )
            .values_list(
                "external_id",
                "match_id",
            )
        )

        link_map = {
            external_id:
                match_id
            for (
                external_id,
                match_id,
            )
            in links
        }

        missing_links = [
            fixture_id
            for fixture_id
            in fixture_ids
            if fixture_id
            not in link_map
        ]

        if missing_links:

            raise RuntimeError(
                "Missing ExternalMatchId after "
                "discovery: "
                + ", ".join(
                    missing_links[:20]
                )
            )

        match_ids = list(
            link_map.values()
        )

        completed_match_ids = set(
            RawMatchData.objects
            .filter(
                provider=PROVIDER,
                data_type=(
                    RawMatchData
                    .DataType
                    .FIXTURE
                ),
                match_id__in=(
                    match_ids
                ),
            )
            .values_list(
                "match_id",
                flat=True,
            )
        )

        return [
            fixture_id
            for fixture_id
            in fixture_ids
            if (
                link_map[
                    fixture_id
                ]
                not in
                completed_match_ids
            )
        ]

    # =====================================================
    # CANONICAL FIXTURE
    # =====================================================

    def _upsert_fixture(
        self,
        row,
    ):

        fixture = (
            row.get("fixture")
            or {}
        )

        fixture_id = str(
            fixture.get("id")
        )

        if (
            not fixture_id
            or fixture_id == "None"
        ):
            raise ValueError(
                "Fixture without ID"
            )

        existing = (
            ExternalMatchId.objects
            .filter(
                provider=PROVIDER,
                external_id=fixture_id,
            )
            .select_related(
                "match"
            )
            .first()
        )

        if existing:

            self._refresh_match(
                existing.match,
                row,
            )

            self.matches_existing += 1

            return fixture_id

        league_data = (
            row.get("league")
            or {}
        )

        teams_data = (
            row.get("teams")
            or {}
        )

        home_data = (
            teams_data.get("home")
            or {}
        )

        away_data = (
            teams_data.get("away")
            or {}
        )

        home_team = (
            self._get_or_create_team(
                home_data
            )
        )

        away_team = (
            self._get_or_create_team(
                away_data
            )
        )

        tournament = (
            self._get_or_create_tournament(
                league_data
            )
        )

        season = (
            self._get_or_create_season(
                tournament=tournament,
                league_data=league_data,
            )
        )

        kickoff = parse_datetime(
            fixture.get("date")
        )

        if kickoff is None:

            raise ValueError(
                f"Invalid fixture date: "
                f"{fixture.get('date')}"
            )

        goals = (
            row.get("goals")
            or {}
        )

        match = Match.objects.create(

            home_team=home_team,
            away_team=away_team,

            tournament=tournament,
            season=season,

            start_timestamp=kickoff,

            status=self._canonical_status(
                fixture
            ),

            home_score=(
                goals.get("home")
            ),

            away_score=(
                goals.get("away")
            ),

            raw_data={
                "api_football":
                    self._base_fixture(
                        row
                    )
            },
        )

        ExternalMatchId.objects.create(
            match=match,
            provider=PROVIDER,
            external_id=fixture_id,
        )

        self.matches_created += 1

        return fixture_id

    # =====================================================
    # MATCH REFRESH
    # =====================================================

    def _refresh_match(
        self,
        match,
        row,
    ):

        fixture = (
            row.get("fixture")
            or {}
        )

        goals = (
            row.get("goals")
            or {}
        )

        match.status = (
            self._canonical_status(
                fixture
            )
        )

        match.home_score = (
            goals.get("home")
        )

        match.away_score = (
            goals.get("away")
        )

        # API-Football is the authoritative runtime fixture
        # source. Historical replay stability is provided by
        # immutable capture context, not by retired provider IDs.

        kickoff = (
            parse_datetime(
                fixture.get("date")
            )
        )

        if kickoff is not None:

            match.start_timestamp = (
                kickoff
            )

        raw_data = dict(
            match.raw_data
            or {}
        )

        raw_data[
            "api_football"
        ] = self._base_fixture(
            row
        )

        match.raw_data = (
            raw_data
        )

        match.save(
            update_fields=[
                "status",
                "home_score",
                "away_score",
                "start_timestamp",
                "raw_data",
                "updated_at",
            ]
        )

    # =====================================================
    # TEAM
    # =====================================================

    def _get_or_create_team(
        self,
        data,
    ):

        external_id = str(
            data.get("id")
        )

        if (
            not external_id
            or external_id == "None"
        ):
            raise ValueError(
                "Team without API ID"
            )

        cached = (
            self._team_cache.get(
                external_id
            )
        )

        if cached:
            return cached

        link = (
            ExternalTeamId.objects
            .filter(
                provider=PROVIDER,
                external_id=external_id,
            )
            .select_related(
                "team"
            )
            .first()
        )

        if link:

            self._team_cache[
                external_id
            ] = link.team

            return link.team

        # Intentional:
        # do NOT fuzzy-link globally by name.
        # False provider merge is worse than
        # creating a duplicate canonical team.

        team = Team.objects.create(

            name=(
                data.get("name")
                or
                f"API Team {external_id}"
            ),

            raw_data={
                "api_football":
                    data,
            },
        )

        ExternalTeamId.objects.create(
            team=team,
            provider=PROVIDER,
            external_id=external_id,
        )

        self._team_cache[
            external_id
        ] = team

        return team

    # =====================================================
    # TOURNAMENT
    # =====================================================

    def _get_or_create_tournament(
        self,
        data,
    ):

        external_id = str(
            data.get("id")
        )

        if (
            not external_id
            or external_id == "None"
        ):
            raise ValueError(
                "League without API ID"
            )

        cached = (
            self._tournament_cache.get(
                external_id
            )
        )

        if cached:
            return cached

        link = (
            ExternalTournamentId.objects
            .filter(
                provider=PROVIDER,
                external_id=external_id,
            )
            .select_related(
                "tournament"
            )
            .first()
        )

        if link:

            self._tournament_cache[
                external_id
            ] = link.tournament

            return link.tournament

        tournament = (
            Tournament.objects.create(

                name=(
                    data.get("name")
                    or
                    f"API League "
                    f"{external_id}"
                ),

                raw_data={
                    "api_football":
                        data,
                },
            )
        )

        ExternalTournamentId.objects.create(
            tournament=tournament,
            provider=PROVIDER,
            external_id=external_id,
        )

        self._tournament_cache[
            external_id
        ] = tournament

        return tournament

    # =====================================================
    # SEASON
    # =====================================================

    def _get_or_create_season(
        self,
        tournament,
        league_data,
    ):

        league_id = str(
            league_data.get("id")
        )

        season_year = (
            league_data.get("season")
        )

        external_id = (
            f"{league_id}:"
            f"{season_year}"
        )

        cached = (
            self._season_cache.get(
                external_id
            )
        )

        if cached:
            return cached

        link = (
            ExternalSeasonId.objects
            .filter(
                provider=PROVIDER,
                external_id=external_id,
            )
            .select_related(
                "season"
            )
            .first()
        )

        if link:

            self._season_cache[
                external_id
            ] = link.season

            return link.season

        season = (
            Season.objects.create(

                tournament=tournament,

                name=str(
                    season_year
                ),

                raw_data={
                    "api_football": {
                        "league_id":
                            league_id,

                        "season":
                            season_year,
                    }
                },
            )
        )

        ExternalSeasonId.objects.create(
            season=season,
            provider=PROVIDER,
            external_id=external_id,
        )

        self._season_cache[
            external_id
        ] = season

        return season

    # =====================================================
    # DATE ADVANCE
    # =====================================================

    def _complete_current_date(
        self,
    ):

        completed_date = (
            self.cursor.next_date
        )

        self.cursor.dates_completed += 1

        self.cursor.next_date = (
            self.cursor.next_date
            -
            timedelta(days=1)
        )

        self.cursor.phase = (
            ApiFootballHistoricalCursor
            .Phase
            .DISCOVERY
        )

        self.cursor.current_fixture_ids = []

        self.cursor.last_error = ""

        self.cursor.save(
            update_fields=[
                "dates_completed",
                "next_date",
                "phase",
                "current_fixture_ids",
                "last_error",
                "updated_at",
            ]
        )

        self._log(
            f"DATE COMPLETE: "
            f"{completed_date}"
        )

        if (
            self.cursor.next_date
            <
            self.cursor.start_date
        ):
            self._mark_complete()

    def _mark_complete(self):

        if (self.cursor.next_date != self.cursor.start_date - timedelta(days=1)
                or self.cursor.dates_completed != (self.cursor.end_date - self.cursor.start_date).days + 1
                or self.cursor.current_fixture_ids):
            raise RuntimeError('Cannot complete archive with an invalid boundary or unfinished block')

        self.cursor.phase = (
            ApiFootballHistoricalCursor
            .Phase
            .COMPLETE
        )

        self.cursor.completed_at = (
            timezone.now()
        )

        self.cursor.current_fixture_ids = []

        self.cursor.save(
            update_fields=[
                "phase",
                "completed_at",
                "current_fixture_ids",
                "updated_at",
            ]
        )

        self._log(
            "GLOBAL HISTORICAL "
            "BACKFILL COMPLETE"
        )

    # =====================================================
    # HELPERS
    # =====================================================

    def quota_available(self):

        if (
            self.client.request_count
            >= self.max_requests
        ):
            self.stop_reason = (
                "max_requests"
            )

            if not self._max_requests_message_logged:
                self._log(
                    "Maximum request cap reached: "
                    f"requests_used="
                    f"{self.client.request_count}, "
                    f"max_requests="
                    f"{self.max_requests}. "
                    "Historical backfill paused safely."
                )
                self._max_requests_message_logged = True

            return False

        remaining = getattr(
            self.client,
            "daily_remaining",
            None,
        )

        if (
            remaining is not None
            and remaining
            <= self.daily_reserve
        ):

            self.stop_reason = (
                "daily_reserve"
            )

            if not self._reserve_message_logged:
                self._log(
                    "Daily quota reserve reached: "
                    f"remaining={remaining}, "
                    f"reserve={self.daily_reserve}. "
                    "Historical backfill paused safely."
                )
                self._reserve_message_logged = True

            return False

        return True

    def _ensure_request_available(self):

        if not self.quota_available():
            raise HistoricalBackfillPaused()

    def _request(
        self,
        endpoint,
        params=None,
        use_cache=False,
    ):

        return self.client.get(
            endpoint,
            params,
            use_cache=use_cache,
            before_request=(
                self._ensure_request_available
            ),
        )

    @staticmethod
    def _canonical_status(
        fixture,
    ):

        short = (
            fixture.get(
                "status",
                {}
            ).get("short")
            or ""
        )

        return (
            STATUS_MAP.get(
                short,
                short.lower(),
            )
        )

    @staticmethod
    def _base_fixture(
        row,
    ):

        return {
            key:
                value
            for key, value
            in row.items()
            if key
            not in {
                "events",
                "lineups",
                "statistics",
                "players",
            }
        }

    def _log(
        self,
        message,
    ):

        self.logger(
            str(message)
        )

    def summary(self):

        return {
            "cursor_key":
                self.cursor.key,

            "start_date":
                self.cursor.start_date,

            "end_date":
                self.cursor.end_date,

            "next_date":
                self.cursor.next_date,

            "phase":
                self.cursor.phase,

            "requests_this_run":
                self.client.request_count,

            "requests_total":
                self.cursor.api_requests_used,

            "daily_remaining":
                getattr(
                    self.client,
                    "daily_remaining",
                    None,
                ),

            "daily_reserve":
                self.daily_reserve,

            "stop_reason":
                self.stop_reason
                or "completed",

            "dates_completed":
                self.cursor.dates_completed,

            "fixtures_discovered":
                self.cursor.fixtures_discovered,

            "detail_batches":
                self.cursor.detail_batches_completed,

            "detailed_saved":
                self.cursor.detailed_fixtures_saved,

            "matches_created_this_run":
                self.matches_created,

            "matches_existing_this_run":
                self.matches_existing,
        }
