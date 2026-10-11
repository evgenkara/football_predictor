"""Offline safety lab for cross-source shadow identity proposals."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.longitudinal_coverage import canonical_daily_snapshots
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.target_coverage import local_day_bounds
from data_collector.identity.cross_source_shadow import evaluate_cross_source_identity
from data_collector.identity.rule_validation import (
    NameRecord,
    RuleClassification,
    validate_rule_proposals,
)
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand
from data_collector.management.commands.audit_unresolved_odds_coverage import (
    ODDSPAPI_BOOKMAKER,
    SNAPSHOT_LABEL,
    _api_coverage,
    _beton_coverage,
    _fixture_manifest_row,
    _oddspapi_coverage,
    load_oddspapi_capture_evidence,
    parse_date,
)
from football.models import ExternalTeamId, Match, Team
from predictions.management.commands.validate_oddspapi_fallback import extract_fixtures
from predictions.models import ApiFootballOddsSnapshot, CanonicalOddsQuote, OddsPapiOddsSnapshot


HISTORY_ROOT = Path("cache/beton_altenar/history")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _shadow_run(snapshot, *, allow_legacy_current_db: bool):
    target_date = snapshot.local_date
    context = load_snapshot_api_context(snapshot)
    if context.status == ApiContextStatus.AVAILABLE_VALID:
        fixtures = fixtures_from_api_context(context)
        context_kind = "PROSPECTIVE"
    elif context.status == ApiContextStatus.MISSING_LEGACY and allow_legacy_current_db:
        start, end = local_day_bounds(target_date, settings.TIME_ZONE)
        fixtures = BetonAuditCommand()._load_api_fixtures([], start=start, end=end)
        context_kind = "LEGACY"
    else:
        return {
            "date": target_date,
            "context_status": context.status.value,
            "context_kind": None,
            "fixtures": [],
            "results": [],
            "safe_name_records": [],
            "covered": 0,
            "skipped": True,
        }

    zone = ZoneInfo(settings.TIME_ZONE)
    events = [
        event for event in BetonAltenarParser().normalize_response(snapshot.payload).events
        if event.kickoff is None or event.kickoff.astimezone(zone).date() == target_date
    ]
    resolution = resolve_safe_fixtures(events, fixtures)
    fixture_ids = [fixture.match_id for fixture in fixtures]
    manifest_rows = {
        fixture.match_id: _fixture_manifest_row(context, fixture) for fixture in fixtures
    }
    api_rows = list(ApiFootballOddsSnapshot.objects.filter(
        match_id__in=fixture_ids, snapshot_label=SNAPSHOT_LABEL,
    ).order_by("match_id", "-captured_at", "-pk"))
    api_by_match = {}
    for row in api_rows:
        api_by_match.setdefault(row.match_id, row)
    odds_rows = list(OddsPapiOddsSnapshot.objects.filter(
        match_id__in=fixture_ids,
        bookmaker__iexact=ODDSPAPI_BOOKMAKER,
        snapshot_label=SNAPSHOT_LABEL,
    ).order_by("match_id", "-captured_at", "-pk"))
    odds_by_match = {}
    for row in odds_rows:
        odds_by_match.setdefault(row.match_id, row)
    quotes = list(CanonicalOddsQuote.objects.filter(
        oddspapi_snapshot__in=list(odds_by_match.values()),
        provider="oddspapi",
        bookmaker__iexact=ODDSPAPI_BOOKMAKER,
        snapshot_label=SNAPSHOT_LABEL,
    ).select_related("oddspapi_snapshot").order_by("match_id", "pk"))

    api = _api_coverage(fixtures, api_by_match, manifest_rows)
    odds = _oddspapi_coverage(
        fixtures, odds_by_match, quotes, load_oddspapi_capture_evidence(target_date),
    )
    beton = _beton_coverage(fixtures, events, resolution, snapshot.captured_at)
    unresolved = [
        fixture for fixture in fixtures
        if not (
            api[fixture.match_id]["usable"]
            or odds[fixture.match_id]["usable"]
            or beton[fixture.match_id]["usable"]
        )
    ]
    results = [
        evaluate_cross_source_identity(
            fixture,
            beton[fixture.match_id].get("primary_candidate"),
            odds[fixture.match_id].get("primary_candidate"),
            observation_date=target_date.isoformat(),
        )
        for fixture in unresolved
    ]
    fixture_by_id = {fixture.match_id: fixture for fixture in fixtures}
    observations = []
    for result in results:
        fixture = fixture_by_id[result.match_id]
        for proposal in result.suggested_rules:
            source = proposal["source"]
            side = proposal["side"].casefold()
            observations.append({
                **proposal,
                "canonical_entity": f"team:{getattr(fixture, f'{side}_team_id')}",
                "context_kind": context_kind,
                "shadow_classification": result.classification.value,
                "exact_kickoff": result.kickoff[source]["state"] == "EXACT",
                "competition_confirmed": result.competition[source]["compatible"],
                "orientation_confirmed": result.orientation[source] in {"SAME", "SAME_CORROBORATED"},
                "conflicts": result.conflicts,
                "semantic_conflict": not (
                    "NO_SEMANTIC_TEAM_CONFLICT" in result.passed_gates
                    and "NO_NATIONAL_TEAM_AMBIGUITY" in result.passed_gates
                ),
            })

    safe_records = []
    for row in resolution.safe_results:
        if not row.fixture or not row.event:
            continue
        safe_records.extend((
            NameRecord(
                row.event.home_name, f"team:{row.fixture.home_team_id}", "BETON_SAFE",
                country=row.event.source_category_name,
                competition=row.event.source_champ_name,
                observed_date=target_date.isoformat(), fixture_id=row.event.source_event_id,
            ),
            NameRecord(
                row.event.away_name, f"team:{row.fixture.away_team_id}", "BETON_SAFE",
                country=row.event.source_category_name,
                competition=row.event.source_champ_name,
                observed_date=target_date.isoformat(), fixture_id=row.event.source_event_id,
            ),
        ))
    return {
        "date": target_date,
        "context_status": context.status.value,
        "context_kind": context_kind,
        "fixtures": fixtures,
        "results": results,
        "observations": observations,
        "safe_name_records": safe_records,
        "covered": len(fixtures) - len(unresolved),
        "skipped": False,
    }


def _name_universe(history, runs) -> list[NameRecord]:
    records = []
    external_sources = defaultdict(set)
    for team_id, provider in ExternalTeamId.objects.values_list("team_id", "provider"):
        external_sources[team_id].add(provider)
    for team in Team.objects.all().only("pk", "name", "short_name", "country_code", "raw_data"):
        sources = {"CANONICAL", *(f"EXTERNAL_ID:{value}" for value in external_sources[team.pk])}
        for name in {team.name, team.short_name} - {""}:
            for source in sources:
                records.append(NameRecord(
                    name, f"team:{team.pk}", source, country=team.country_code or None,
                ))

    for match in Match.objects.select_related("tournament").only(
        "pk", "home_team_id", "away_team_id", "start_timestamp", "raw_data",
        "tournament__name", "tournament__country_code",
    ):
        raw = match.raw_data if isinstance(match.raw_data, dict) else {}
        api = raw.get("api_football") if isinstance(raw.get("api_football"), dict) else {}
        teams = api.get("teams") if isinstance(api.get("teams"), dict) else {}
        for side, team_id in (("home", match.home_team_id), ("away", match.away_team_id)):
            value = teams.get(side) if isinstance(teams.get(side), dict) else {}
            if value.get("name"):
                records.append(NameRecord(
                    str(value["name"]), f"team:{team_id}", "API_FOOTBALL_CAPTURE",
                    country=match.tournament.country_code or None,
                    competition=match.tournament.name,
                    observed_date=match.start_timestamp.date().isoformat(), fixture_id=match.pk,
                ))

    parser = BetonAltenarParser()
    for snapshot in history:
        for event in parser.normalize_response(snapshot.payload).events:
            for side, competitor_id in (
                ("home", event.home_source_competitor_id),
                ("away", event.away_source_competitor_id),
            ):
                name = event.home_name if side == "home" else event.away_name
                records.append(NameRecord(
                    name,
                    f"beton:{competitor_id or name.casefold()}",
                    "BETON_HISTORY",
                    country=event.source_category_name,
                    competition=event.source_champ_name,
                    observed_date=snapshot.local_date.isoformat(),
                    fixture_id=event.source_event_id,
                ))

    odds_root = Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi" / "shadow"
    for path in sorted(odds_root.glob("*/1xbet/T24/fixture_board.json")):
        observed_date = path.parents[2].name
        for row in extract_fixtures(_read_json(path)):
            if not isinstance(row, dict):
                continue
            for index in (1, 2):
                name = row.get(f"participant{index}Name")
                participant_id = row.get(f"participant{index}Id")
                if name:
                    records.append(NameRecord(
                        str(name), f"oddspapi:{participant_id or str(name).casefold()}",
                        "ODDSPAPI_HISTORY", country=row.get("categoryName"),
                        competition=row.get("tournamentName"), observed_date=observed_date,
                        fixture_id=row.get("fixtureId"),
                    ))
    for run in runs:
        records.extend(run["safe_name_records"])
    return records


def _write_result(stdout, result, *, examples):
    scan = result.collision_scan
    stdout.write(
        f"\nfamily={result.family} transformation={result.transformation} "
        f"classification={result.classification.value}"
    )
    stdout.write(
        f"observations={result.observations} distinct_fixtures={result.distinct_fixtures} "
        f"distinct_dates={result.distinct_dates} semantic_conflicts={result.semantic_conflicts}"
    )
    stdout.write(
        f"total_names_evaluated={scan['total_names_evaluated']} "
        f"distinct_entities={scan['distinct_entities']} "
        f"normalized_values={scan['normalized_values']} "
        f"collision_count={scan['collision_count']} "
        f"cross_country_collisions={scan['cross_country_collisions']} "
        f"same_competition_collisions={scan['same_competition_collisions']} "
        f"same_date_fixture_collisions={scan['same_date_fixture_collisions']}"
    )
    for example in scan["collision_examples"][:examples]:
        stdout.write(
            f"collision_example normalized={example['normalized']} "
            f"entities={example['entities']} names={example['names']} sources={example['sources']}"
        )
    stdout.write(
        f"prospective_observations={result.prospective_observations} "
        f"distinct_prospective_dates={result.distinct_prospective_dates} "
        f"legacy_observations={result.legacy_observations} conflicts={result.conflicts}"
    )
    stdout.write(f"promotion_readiness={result.promotion_readiness.value}")
    for entity in result.entity_evidence:
        stdout.write(
            f"entity={entity['canonical_entity']} names={entity['canonical_names']} "
            f"source_names={entity['source_names']} sources={entity['sources_confirming']} "
            f"fixtures={entity['distinct_fixtures']} dates={entity['distinct_dates']} "
            f"exact_kickoff={entity['exact_kickoff_confirmations']} "
            f"competition={entity['competition_confirmations']} "
            f"orientation={entity['orientation_confirmations']} "
            f"conflicts={entity['conflicts']} status={entity['status']}"
        )


class Command(BaseCommand):
    help = "Validate shadow identity-rule proposals against local collision evidence"

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=parse_date, metavar="YYYY-MM-DD")
        parser.add_argument("--all-history", action="store_true")
        parser.add_argument("--allow-legacy-current-db", action="store_true")
        parser.add_argument("--examples", type=int, default=10)

    def handle(self, *args, **options):
        target_date = options["date"]
        if isinstance(target_date, str):
            target_date = parse_date(target_date)
        if not 0 <= options["examples"] <= 1000:
            raise CommandError("--examples must be between 0 and 1000")

        self.stdout.write("IDENTITY RULE SAFETY LAB v1")
        self.stdout.write("mode: RESEARCH / SHADOW ONLY / STRICTLY OFFLINE / READ-ONLY")
        self.stdout.write(f"target_date: {target_date.isoformat()}")
        self.stdout.write(f"all_history: {options['all_history']}")
        history = canonical_daily_snapshots(discover_snapshots(HISTORY_ROOT))
        selected = (
            list(history) if options["all_history"]
            else [snapshot for snapshot in history if snapshot.local_date == target_date]
        )
        if not selected:
            self.stdout.write("status: BETON_SNAPSHOT_MISSING (fail-closed)")
            return
        runs = [
            _shadow_run(snapshot, allow_legacy_current_db=options["allow_legacy_current_db"])
            for snapshot in selected
        ]
        for run in runs:
            self.stdout.write(
                f"context date={run['date']} status={run['context_status']} "
                f"evidence={run['context_kind'] or 'SKIPPED'}"
            )
        observations = [row for run in runs for row in run.get("observations", [])]
        universe = _name_universe(history, runs)
        results = validate_rule_proposals(observations, universe)

        family_rows = defaultdict(list)
        for result in results:
            family_rows[result.family].append(result)
        self.stdout.write("\nRULE FAMILY SUMMARY")
        self.stdout.write(
            "family | observations | distinct fixtures | distinct dates | "
            "generic collision count | semantic conflicts | classification"
        )
        for family, rows in sorted(family_rows.items()):
            classifications = ",".join(sorted({row.classification.value for row in rows}))
            self.stdout.write(
                f"{family} | {sum(row.observations for row in rows)} | "
                f"{sum(row.distinct_fixtures for row in rows)} | "
                f"{sum(row.distinct_dates for row in rows)} | "
                f"{sum(row.collision_scan['collision_count'] for row in rows)} | "
                f"{sum(row.semantic_conflicts for row in rows)} | {classifications}"
            )

        sections = (
            ("GENERIC RULE CANDIDATES", {RuleClassification.GENERIC_CANDIDATE}),
            ("ENTITY MAPPING CANDIDATES", {RuleClassification.ENTITY_MAPPING_CANDIDATE}),
            ("COLLISION RISKS", {
                RuleClassification.COLLISION_RISK,
                RuleClassification.SEMANTICALLY_UNSAFE,
                RuleClassification.NEEDS_MORE_EVIDENCE,
            }),
            ("CONFLICTS", {RuleClassification.CONFLICTING}),
        )
        for title, classifications in sections:
            self.stdout.write(f"\n{title}")
            rows = [row for row in results if row.classification in classifications]
            if not rows:
                self.stdout.write("NONE")
            for result in rows:
                _write_result(self.stdout, result, examples=options["examples"])

        current_run = next((run for run in runs if run["date"] == target_date), None)
        coverage = current_run["covered"] if current_run and not current_run["skipped"] else "NOT_AVAILABLE"
        self.stdout.write("\nSAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("aliases persisted: 0")
        self.stdout.write("team mappings persisted: 0")
        self.stdout.write("canonical safe resolution changes: 0")
        self.stdout.write(f"production coverage delta: 0 (current={coverage})")
        self.stdout.write("production rule promotions: 0")
