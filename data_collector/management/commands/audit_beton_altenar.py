"""Read-only BETON/Altenar normalization and fixture-match audit."""

from __future__ import annotations

import json

from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.db.models import Prefetch

from data_collector.beton_altenar import (
    BetonAccessStopped,
    BetonAltenarClient,
    BetonAltenarOddsProvider,
    BetonClientError,
    BetonFixtureMatcher,
    FixtureCandidate,
    MatchClassification,
    deduplicate_events,
)
from data_collector.beton_altenar.report import (
    combine_diagnostics,
    market_coverage,
    matching_summary,
    result_example,
)
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
)


SAMPLE_PATH = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "beton_altenar_sample.json"


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(f"Invalid --date value: {value}; expected YYYY-MM-DD") from exc


class Command(BaseCommand):
    help = "Audit BETON/Altenar prematch odds without writing to the database"

    def add_arguments(self, parser):
        parser.add_argument("--live-http", action="store_true", help="Explicitly allow anonymous BETON HTTP")
        parser.add_argument("--today", action="store_true", help="Fetch today's prematch coupon")
        parser.add_argument("--tomorrow", action="store_true", help="Fetch tomorrow's prematch coupon")
        parser.add_argument(
            "--date", action="append", type=parse_date, default=[], metavar="YYYY-MM-DD",
            help="Fetch one future local calendar date (repeatable, maximum 3)",
        )
        parser.add_argument("--examples", type=int, default=5, help="Examples per matching class")
        parser.add_argument("--no-cache", action="store_true", help="Bypass the 10-minute local HTTP cache")
        parser.add_argument(
            "--culture",
            default=BetonAltenarOddsProvider.DEFAULT_CULTURE,
            help="Altenar response culture (default: uk-UA)",
        )

    def _operations(self, options):
        dates = list(dict.fromkeys(options["date"]))
        if len(dates) > 3:
            raise CommandError("At most 3 explicit future dates are allowed per run")
        operations = []
        if options["today"]:
            operations.append(("today", None))
        if options["tomorrow"]:
            operations.append(("tomorrow", None))
        operations.extend(("date", value) for value in dates)
        if options["live_http"] and not operations:
            operations = [("today", None), ("tomorrow", None)]
        if len(operations) > BetonAltenarClient.HARD_REQUEST_LIMIT:
            raise CommandError("The absolute BETON request budget is 5")
        return operations

    def _load_api_fixtures(self, events, *, start=None, end=None):
        kickoffs = [event.kickoff for event in events if event.kickoff is not None]
        if not kickoffs and (start is None or end is None):
            return []
        lower = start if start is not None else min(kickoffs) - timedelta(minutes=20)
        upper = end if end is not None else max(kickoffs) + timedelta(minutes=20)
        time_filter = {
            "start_timestamp__gte": lower,
            ("start_timestamp__lt" if end is not None else "start_timestamp__lte"): upper,
        }
        api_ids = ExternalMatchId.objects.filter(provider=ExternalProvider.API_FOOTBALL)
        matches = list(
            Match.objects.filter(
                external_ids__provider=ExternalProvider.API_FOOTBALL,
                **time_filter,
            )
            .select_related("home_team", "away_team", "tournament")
            .prefetch_related(Prefetch("external_ids", queryset=api_ids, to_attr="api_football_ids"))
            .distinct()
            .order_by("start_timestamp", "pk")
        )
        result = []
        team_ids = {
            team_id: str(external_id)
            for team_id, external_id in ExternalTeamId.objects.filter(
                provider=ExternalProvider.API_FOOTBALL,
                team_id__in={
                    team_id
                    for match in matches
                    for team_id in (match.home_team_id, match.away_team_id)
                },
            ).values_list("team_id", "external_id")
        }
        tournament_ids = {
            tournament_id: str(external_id)
            for tournament_id, external_id in ExternalTournamentId.objects.filter(
                provider=ExternalProvider.API_FOOTBALL,
                tournament_id__in={match.tournament_id for match in matches},
            ).values_list("tournament_id", "external_id")
        }
        for match in matches:
            if not match.api_football_ids:
                continue
            api_raw = match.raw_data.get("api_football", {}) if isinstance(match.raw_data, dict) else {}
            teams = api_raw.get("teams", {}) if isinstance(api_raw, dict) else {}
            home_provider = teams.get("home", {}) if isinstance(teams, dict) else {}
            away_provider = teams.get("away", {}) if isinstance(teams, dict) else {}
            league = api_raw.get("league", {}) if isinstance(api_raw, dict) else {}
            result.append(FixtureCandidate(
                match_id=match.pk,
                api_football_fixture_id=str(match.api_football_ids[0].external_id),
                kickoff=match.start_timestamp,
                home_name=match.home_team.name,
                away_name=match.away_team.name,
                league_name=match.tournament.name,
                country_code=match.tournament.country_code or None,
                home_aliases=tuple(
                    str(value) for value in (match.home_team.short_name, home_provider.get("name")) if value
                ),
                away_aliases=tuple(
                    str(value) for value in (match.away_team.short_name, away_provider.get("name")) if value
                ),
                home_team_id=match.home_team_id,
                away_team_id=match.away_team_id,
                home_api_team_id=team_ids.get(match.home_team_id),
                away_api_team_id=team_ids.get(match.away_team_id),
                tournament_id=match.tournament_id,
                api_league_id=tournament_ids.get(match.tournament_id),
                league_aliases=tuple(
                    str(value) for value in (league.get("name"),) if value and value != match.tournament.name
                ),
                country_name=str(league.get("country")) if league.get("country") else None,
                api_season=league.get("season"),
                league_type=str(league.get("type")) if league.get("type") else None,
            ))
        return result

    def _section(self, title):
        self.stdout.write(f"\n{title}")

    def handle(self, *args, **options):
        if options["examples"] < 0 or options["examples"] > 20:
            raise CommandError("--examples must be between 0 and 20")
        operations = self._operations(options)
        live = options["live_http"]
        request_budget = len(operations) if live else 0

        self.stdout.write("=" * 70)
        self.stdout.write("BETON ALTENAR DRY RUN")
        self.stdout.write("=" * 70)
        self._section("MODE")
        self.stdout.write(f"live_http: {'yes' if live else 'no'}")
        self.stdout.write(f"cache: {'disabled' if options['no_cache'] else 'enabled'}")
        self.stdout.write(f"culture: {options['culture']}")
        self.stdout.write(f"request_budget: {request_budget}/{BetonAltenarClient.HARD_REQUEST_LIMIT}")

        fetches = []
        client = None
        provider = None
        if live:
            client = BetonAltenarClient(request_budget=request_budget, emit=self.stdout.write)
            provider = BetonAltenarOddsProvider(
                client,
                timezone_name=settings.TIME_ZONE,
                culture=options["culture"],
            )
            for operation, target_date in operations:
                try:
                    if operation == "today":
                        fetched = provider.fetch_today(use_cache=not options["no_cache"])
                    elif operation == "tomorrow":
                        fetched = provider.fetch_tomorrow(use_cache=not options["no_cache"])
                    else:
                        fetched = provider.fetch_date(target_date, use_cache=not options["no_cache"])
                    fetches.append(fetched)
                except BetonAccessStopped as exc:
                    self.stderr.write(self.style.ERROR(str(exc)))
                    break
                except BetonClientError as exc:
                    self.stderr.write(self.style.ERROR(f"BETON request stopped safely: {exc}"))
                    break
        else:
            try:
                payload = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CommandError(f"Cannot load local BETON sample: {SAMPLE_PATH}") from exc
            from data_collector.beton_altenar.types import FetchResult
            fetches.append(FetchResult("local_sample", payload, None, False, 0.0))
            provider = BetonAltenarOddsProvider(
                BetonAltenarClient(request_budget=1),
                timezone_name=settings.TIME_ZONE,
                culture=options["culture"],
            )
            self.stdout.write("Live HTTP is disabled; using the sanitized local sample fixture.")

        parsed = [provider.normalize_response(fetch.payload) for fetch in fetches]
        for fetch, result in zip(fetches, parsed):
            self._section(f"FETCH {fetch.endpoint_type}")
            self.stdout.write(f"source: {'CACHE HIT' if fetch.cache_hit else 'LIVE REQUEST' if live else 'LOCAL SAMPLE'}")
            self.stdout.write(f"http_status: {fetch.http_status if fetch.http_status is not None else 'n/a'}")
            self.stdout.write(f"events: {result.diagnostics.raw_events}")
            self.stdout.write(f"markets: {result.diagnostics.raw_markets}")
            self.stdout.write(f"odds: {result.diagnostics.raw_odds}")

        events, cross_response_duplicates = deduplicate_events([result.events for result in parsed])
        diagnostics = combine_diagnostics([result.diagnostics for result in parsed])
        self._section("DEDUP")
        self.stdout.write(f"raw events: {diagnostics['raw_events']}")
        self.stdout.write(f"unique events: {len(events)}")
        self.stdout.write(
            f"duplicates: {cross_response_duplicates + diagnostics['duplicate_event_ids']}"
        )

        matching_available = True
        try:
            fixtures = self._load_api_fixtures(events)
        except DatabaseError as exc:
            matching_available = False
            fixtures = []
            self.stderr.write(
                self.style.ERROR(
                    "API-Football fixture database is unavailable; matching was not performed "
                    f"({type(exc).__name__})."
                )
            )
        results = BetonFixtureMatcher().match_all(events, fixtures) if matching_available else []
        summary = matching_summary(results)
        coverage = market_coverage(results)
        self._section("MATCHING")
        self.stdout.write(f"fixture database readable: {'yes' if matching_available else 'no'}")
        self.stdout.write(f"high-confidence matched: {summary['high_confidence']}")
        self.stdout.write(f"ambiguous: {summary['ambiguous']}")
        self.stdout.write(f"unmatched: {summary['unmatched']}")
        self.stdout.write(f"coverage: {summary['coverage_pct']:.2f}%")

        self._section("MARKET COVERAGE ON MATCHED EVENTS")
        for key in ("1X2", "TOTAL", "OU_2.5", "BTTS", "DOUBLE_CHANCE", "DNB"):
            self.stdout.write(
                f"{key}: {coverage['counts'][key]} / {coverage['denominator']} "
                f"({coverage['percentages'][key]:.2f}%)"
            )
        self.stdout.write(
            "totals line distribution: "
            + json.dumps(coverage["totals_line_distribution"], sort_keys=True)
        )

        statuses = diagnostics["odd_status_values"]
        active = statuses.get("0", 0)
        inactive = sum(value for key, value in statuses.items() if key != "0")
        self._section("ODDS")
        self.stdout.write(f"active status=0: {active}")
        self.stdout.write(f"inactive/unknown non-zero or null: {inactive}")
        self.stdout.write(f"invalid prices: {diagnostics['invalid_prices']}")
        self.stdout.write("status values: " + json.dumps(statuses, sort_keys=True))

        self._section("UNKNOWN DATA AUDIT")
        for label, key in (
            ("unknown market typeIds", "unknown_market_type_ids"),
            ("unknown odd typeIds", "unknown_odd_type_ids"),
        ):
            self.stdout.write(f"{label}: {json.dumps(diagnostics[key], sort_keys=True)}")
        for key in (
            "events_not_two_competitors", "events_missing_kickoff", "events_missing_markets",
            "events_missing_competitor_metadata", "events_unverified_team_order",
            "missing_market_references", "missing_odd_references", "duplicate_market_ids",
            "duplicate_odd_ids",
        ):
            self.stdout.write(f"{key}: {diagnostics[key]}")

        for classification, title in (
            (MatchClassification.MATCHED_HIGH_CONFIDENCE, "MATCHED EXAMPLES"),
            (MatchClassification.AMBIGUOUS, "AMBIGUOUS EXAMPLES"),
            (MatchClassification.UNMATCHED, "UNMATCHED EXAMPLES"),
        ):
            self._section(title)
            examples = [result for result in results if result.classification == classification]
            if not examples or options["examples"] == 0:
                self.stdout.write("none")
                continue
            for result in examples[:options["examples"]]:
                self.stdout.write(json.dumps(result_example(result), ensure_ascii=False, default=str))

        if client is not None:
            self._section("HTTP REQUESTS")
            self.stdout.write(f"external requests: {client.request_count}")
            self.stdout.write(f"cache hits: {client.cache_hits}")
            for record in client.records:
                self.stdout.write(
                    f"request {record.request_number}: endpoint={record.endpoint_type} "
                    f"status={record.status if record.status is not None else 'network_error'} "
                    f"elapsed={record.elapsed_seconds:.2f}s"
                    + (f" Retry-After={record.retry_after}" if record.retry_after else "")
                )
        else:
            self._section("HTTP REQUESTS")
            self.stdout.write("external requests: 0")
            self.stdout.write("cache hits: 0")
