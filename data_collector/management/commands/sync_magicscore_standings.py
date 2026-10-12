from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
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

            # Product priority:
            # 1. nearest upcoming matches
            # 2. recently finished matches
            #
            # This makes standings useful primarily where
            # users need them before kickoff.
            priority = (
                0 if seconds >= 0 else 1,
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

            if (
                not explicit_ids
                and current is not None
                and current.fetched_at >= cutoff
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

                has_rows = bool(
                    isinstance(response, list)
                    and response
                )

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

                if has_rows:
                    saved += 1
                else:
                    empty += 1

                self.stdout.write(
                    (
                        f"{tournament.name}: "
                        f"{'OK' if has_rows else 'EMPTY'}"
                    )
                )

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
