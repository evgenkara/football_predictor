from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
    HistoricalBackfillPaused,
)
from data_collector.api_football.quota import QuotaPaused
from football.models import (
    ExternalProvider,
    ExternalSeasonId,
    ExternalTournamentId,
    Match,
    TournamentStandings,
)



def _api_integer(value, *, field_name):
    """
    Convert a provider mapping value to an API integer.

    API-Football season mappings may be stored canonically
    as "<league_id>:<season_year>", e.g. "140:2026".
    The standings endpoint expects only the integer season year.
    """
    if value is None:
        raise ValueError(
            f"{field_name} is missing"
        )

    text = str(value).strip()

    if field_name == "season" and ":" in text:
        text = text.rsplit(":", 1)[-1].strip()

    try:
        return int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid API-Football {field_name}: {value!r}"
        ) from exc



class Command(BaseCommand):
    help = (
        "Fetch API-Football standings for canonical "
        "tournament/season pairs. Preview by default."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
        )

        parser.add_argument(
            "--match-id",
            action="append",
            type=int,
            default=[],
        )

        parser.add_argument(
            "--past-days",
            type=int,
            default=1,
        )

        parser.add_argument(
            "--future-days",
            type=int,
            default=7,
        )

        parser.add_argument(
            "--postmatch-hours",
            type=int,
            default=0,
            help="Prioritize just-finished leagues (0 disables finish trigger).",
        )
        parser.add_argument(
            "--postmatch-retry-minutes",
            type=int,
            default=15,
            help="Poll postmatch standings again if provider was late.",
        )
        parser.add_argument(
            "--max-tables",
            type=int,
            default=50,
        )

        parser.add_argument(
            "--max-age-minutes",
            type=int,
            default=360,
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=60,
        )

        parser.add_argument(
            "--daily-reserve",
            type=int,
            default=1200,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.25,
        )

    def handle(self, *args, **options):
        now = timezone.now()
        postmatch_hours = options["postmatch_hours"]
        postmatch_retry = options["postmatch_retry_minutes"]
        if not 0 <= postmatch_hours <= 8 or not 10 <= postmatch_retry <= 120:
            raise CommandError("Invalid postmatch standings bounds")

        explicit_ids = list(
            dict.fromkeys(
                options["match_id"]
            )
        )

        matches = (
            Match.objects
            .select_related(
                "tournament",
                "season",
            )
        )

        if explicit_ids:
            matches = matches.filter(
                pk__in=explicit_ids
            )
        else:
            matches = matches.filter(
                start_timestamp__gte=(
                    now
                    - timedelta(
                        days=options["past_days"]
                    )
                ),
                start_timestamp__lt=(
                    now
                    + timedelta(
                        days=options["future_days"]
                    )
                ),
            )

        pairs = {}
        pair_priority = {}
        postmatch_pairs = set()

        for match in matches:
            key = (
                match.tournament_id,
                match.season_id,
            )

            pairs[key] = (
                match.tournament,
                match.season,
            )

            seconds = (
                match.start_timestamp
                - now
            ).total_seconds()

            # A finished fixture invalidates the previous table even when
            # the normal six-hour TTL has not expired. Prefer these leagues
            # over ordinary prematch refreshes. A short retry window handles
            # providers which publish tables after reporting FT.
            postmatch = (
                postmatch_hours > 0
                and match.status == "finished"
                and type(match.home_score) is int
                and type(match.away_score) is int
                and -postmatch_hours * 3600 <= seconds <= 0
                and match.updated_at >= now - timedelta(hours=2)
            )
            if postmatch:
                postmatch_pairs.add(key)
            priority = (
                0 if postmatch else (1 if seconds >= 0 else 2),
                abs(seconds),
            )

            current_priority = (
                pair_priority.get(key)
            )

            if (
                current_priority is None
                or priority < current_priority
            ):
                pair_priority[key] = priority

        tournament_ids = {
            key[0]
            for key in pairs
        }

        season_ids = {
            key[1]
            for key in pairs
        }

        league_ids = dict(
            ExternalTournamentId.objects
            .filter(
                provider=(
                    ExternalProvider.API_FOOTBALL
                ),
                tournament_id__in=tournament_ids,
            )
            .values_list(
                "tournament_id",
                "external_id",
            )
        )

        season_external_ids = dict(
            ExternalSeasonId.objects
            .filter(
                provider=(
                    ExternalProvider.API_FOOTBALL
                ),
                season_id__in=season_ids,
            )
            .values_list(
                "season_id",
                "external_id",
            )
        )

        existing = {
            (
                row.tournament_id,
                row.season_id,
            ): row
            for row in (
                TournamentStandings.objects
                .filter(
                    provider=(
                        ExternalProvider.API_FOOTBALL
                    ),
                    tournament_id__in=tournament_ids,
                    season_id__in=season_ids,
                )
            )
        }

        cutoff = (
            now
            - timedelta(
                minutes=options[
                    "max_age_minutes"
                ]
            )
        )

        candidates = []
        missing_mapping = 0
        fresh = 0

        for key, pair in pairs.items():
            tournament_id, season_id = key

            league_mapping = league_ids.get(
                tournament_id
            )

            season_mapping = (
                season_external_ids.get(
                    season_id
                )
            )

            if (
                league_mapping is None
                or season_mapping is None
            ):
                missing_mapping += 1
                continue

            try:
                league_id = _api_integer(
                    league_mapping,
                    field_name="league",
                )

                season_year = _api_integer(
                    season_mapping,
                    field_name="season",
                )

            except ValueError as exc:
                self.stderr.write(
                    str(exc)
                )
                missing_mapping += 1
                continue

            current = existing.get(key)

            # Finish-triggered refresh uses a shorter TTL for at most
            # two hours after FT, then returns to the normal six-hour TTL.
            # Explicit match IDs always bypass the TTL for operator repair.
            fresh_cutoff = (
                now - timedelta(minutes=postmatch_retry)
                if key in postmatch_pairs else cutoff
            )
            if (
                not explicit_ids
                and current is not None
                and current.fetched_at >= fresh_cutoff
            ):
                fresh += 1
                continue

            tournament, season = pair

            candidates.append(
                (
                    tournament,
                    season,
                    league_id,
                    season_year,
                )
            )

        candidates.sort(
            key=lambda item: (
                pair_priority.get(
                    (
                        item[0].id,
                        item[1].id,
                    ),
                    (2, float("inf")),
                ),
                item[0].name,
                item[1].name,
            )
        )

        candidates = candidates[
            :max(
                1,
                options["max_tables"],
            )
        ]

        mode = (
            "COMMIT"
            if options["commit"]
            else "PREVIEW"
        )

        self.stdout.write(
            f"mode: {mode}"
        )

        self.stdout.write(
            f"pairs: {len(pairs)}"
        )

        self.stdout.write(
            f"due: {len(candidates)}"
        )

        self.stdout.write(
            f"fresh: {fresh}"
        )

        self.stdout.write(
            f"missing_mapping: {missing_mapping}"
        )

        for (
            tournament,
            season,
            league_id,
            season_year,
        ) in candidates:
            self.stdout.write(
                (
                    f"tournament={tournament.id} "
                    f"season={season.id} "
                    f"league={league_id} "
                    f"api_season={season_year} "
                    f"{tournament.name} / "
                    f"{season.name}"
                )
            )

        if not options["commit"]:
            return

        if not candidates:
            self.stdout.write(
                "Nothing due."
            )
            return

        collector = GlobalApiFootballCollector(
            cursor=None,
            max_requests=options[
                "max_requests"
            ],
            request_interval=options[
                "request_interval"
            ],
            daily_reserve=options[
                "daily_reserve"
            ],
            logger=self.stdout.write,
        )

        saved = 0
        empty = 0

        try:
            for (
                tournament,
                season,
                league_id,
                season_year,
            ) in candidates:

                if not collector.quota_available():
                    break

                data = collector._request(
                    "standings",
                    {
                        "league": league_id,
                        "season": season_year,
                    },
                    use_cache=False,
                )

                response = (
                    data.get("response")
                    if isinstance(data, dict)
                    else None
                )

                # HTTP 200 with an empty/partial provider response is NOT
                # a refreshed table. Keep the last valid published snapshot
                # and retry later instead of wiping all ranks and points.
                has_rows = bool(
                    isinstance(response, list)
                    and any(
                        isinstance(item, dict)
                        and isinstance(item.get("league"), dict)
                        and isinstance(item["league"].get("standings"), list)
                        and any(
                            isinstance(group, list)
                            and any(
                                isinstance(row, dict)
                                and isinstance(row.get("team"), dict)
                                and row["team"].get("id") is not None
                                and type(row.get("rank")) is int
                                for row in group
                            )
                            for group in item["league"]["standings"]
                        )
                        for item in response
                    )
                )

                if not has_rows:
                    empty += 1
                    self.stdout.write(f"{tournament.name}: EMPTY (retained previous)")
                    continue

                TournamentStandings.objects.update_or_create(
                    tournament=tournament,
                    season=season,
                    provider=(
                        ExternalProvider.API_FOOTBALL
                    ),
                    defaults={
                        "league_external_id":
                            str(league_id),
                        "season_external_id":
                            str(season_year),
                        "data": data,
                        "fetched_at":
                            timezone.now(),
                    },
                )

                saved += 1
                self.stdout.write(f"{tournament.name}: OK")

        except (
            HistoricalBackfillPaused,
            QuotaPaused,
        ):
            self.stdout.write(
                "Standings sync stopped by quota guard."
            )

        finally:
            requests = (
                collector.client.request_count
            )

            remaining = getattr(
                collector.client,
                "daily_remaining",
                None,
            )

            collector.client.close()

        self.stdout.write("")
        self.stdout.write(
            "=" * 72
        )
        self.stdout.write(
            "MAGICSCORE STANDINGS RESULT"
        )
        self.stdout.write(
            "=" * 72
        )
        self.stdout.write(
            f"Saved:            {saved}"
        )
        self.stdout.write(
            f"Empty:            {empty}"
        )
        self.stdout.write(
            f"API requests:     {requests}"
        )
        self.stdout.write(
            f"Daily remaining:  {remaining}"
        )
