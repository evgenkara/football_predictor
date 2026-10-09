from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from provider_data.identity import touch_provider_identifier
from provider_data.models import (
    Provider,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderMatchLink,
    ResolutionDecision,
    ResolutionMethod,
)


DEFAULT_PLAN = (
    "data/plans/goal_api/"
    "historical_enrichment_plan_v2.json"
)


def parse_dt(value):
    if not value:
        return None

    dt = parse_datetime(str(value))

    if dt is None:
        return None

    return dt


class Command(BaseCommand):
    help = (
        "Import exact GOAL historical rescue mappings "
        "from enrichment planner into Provider Foundation."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--plan",
            default=DEFAULT_PLAN,
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def handle(self, *args, **options):
        path = Path(options["plan"])

        if not path.exists():
            raise CommandError(
                f"Plan not found: {path}"
            )

        rows = json.loads(
            path.read_text()
        )

        rescue = [
            row
            for row in rows
            if row.get("stats_missing")
            and row.get("lineups_missing")
        ]

        # Safety: one GOAL fixture and one canonical Match per rescue row.
        match_counter = Counter(
            row["match_id"]
            for row in rescue
        )

        fixture_counter = Counter(
            row["goal_fixture_id"]
            for row in rescue
        )

        duplicate_matches = [
            k for k, n in match_counter.items()
            if n != 1
        ]

        duplicate_fixtures = [
            k for k, n in fixture_counter.items()
            if n != 1
        ]

        if duplicate_matches:
            raise CommandError(
                "Rescue plan contains duplicate canonical "
                f"matches: {duplicate_matches[:20]}"
            )

        if duplicate_fixtures:
            raise CommandError(
                "Rescue plan contains duplicate GOAL "
                f"fixtures: {duplicate_fixtures[:20]}"
            )

        provider = Provider.objects.get(
            slug="goal_api"
        )

        # Load only source files referenced by rescue rows.
        wanted_by_file = defaultdict(set)

        for row in rescue:
            wanted_by_file[
                row["source_file"]
            ].add(
                str(row["goal_fixture_id"])
            )

        raw_fixture = {}

        for filename, wanted_ids in wanted_by_file.items():
            source = Path(filename)

            if not source.exists():
                raise CommandError(
                    f"Raw source missing: {source}"
                )

            data = json.loads(
                source.read_text()
            )

            for item in data:
                if not isinstance(item, dict):
                    continue

                fid = str(
                    item.get("id") or ""
                )

                if fid in wanted_ids:
                    raw_fixture[fid] = item

        missing_raw = [
            row["goal_fixture_id"]
            for row in rescue
            if str(
                row["goal_fixture_id"]
            ) not in raw_fixture
        ]

        if missing_raw:
            raise CommandError(
                "Could not find raw GOAL fixture rows: "
                f"{missing_raw[:20]}"
            )

        print("=" * 110)
        print("GOAL RESCUE PLAN IMPORT")
        print("=" * 110)
        print("rescue rows:", len(rescue))
        print(
            "unique canonical matches:",
            len(match_counter),
        )
        print(
            "unique GOAL fixtures:",
            len(fixture_counter),
        )
        print(
            "raw fixtures recovered:",
            len(raw_fixture),
        )
        print(
            "dry run:",
            options["dry_run"],
        )

        if options["dry_run"]:
            return

        counters = Counter()
        now = timezone.now()

        for plan_row in rescue:
            fid = str(
                plan_row["goal_fixture_id"]
            )

            raw = raw_fixture[fid]

            try:
                match = (
                    Match.objects
                    .select_related(
                        "home_team",
                        "away_team",
                        "tournament",
                        "season",
                    )
                    .get(
                        pk=plan_row["match_id"]
                    )
                )
            except Match.DoesNotExist:
                counters["MATCH_MISSING"] += 1
                continue

            kickoff = parse_dt(
                raw.get("kickoffUtc")
                or plan_row.get("kickoff")
            )

            # -------------------------------------------------
            # Match entity
            # -------------------------------------------------

            match_entity, _ = (
                ProviderEntityLink.objects
                .get_or_create(
                    provider=provider,
                    entity_type=ProviderEntityType.MATCH,
                    external_id=fid,
                    defaults={
                        "external_name": (
                            f"{raw.get('homeTeamName') or ''} - "
                            f"{raw.get('awayTeamName') or ''}"
                        ).strip(" -"),
                        "parent_external_id": str(
                            raw.get("leagueId") or ""
                        ),
                        "canonical_object": match,
                        "decision": (
                            ResolutionDecision.ACCEPTED
                        ),
                        "resolution_method": (
                            ResolutionMethod.EXACT
                        ),
                        "confidence": 1.0,
                        "is_verified": False,
                        "evidence": {
                            "apiId": raw.get("apiId"),
                            "matchDate": raw.get("matchDate"),
                            "leagueYear": raw.get("leagueYear"),
                            "source": (
                                "historical_enrichment_plan_v2"
                            ),
                        },
                        "first_seen_at": now,
                        "last_seen_at": now,
                    },
                )
            )

            # Do not silently remap an existing identity.
            if (
                match_entity.canonical_object_id
                and match_entity.canonical_object_id
                != match.pk
            ):
                counters["ENTITY_CONFLICT"] += 1
                print(
                    "ENTITY CONFLICT",
                    fid,
                    match_entity.canonical_object_id,
                    "!=",
                    match.pk,
                )
                continue

            match_entity.canonical_object = match
            match_entity.decision = (
                ResolutionDecision.ACCEPTED
            )
            match_entity.resolution_method = (
                ResolutionMethod.EXACT
            )
            match_entity.confidence = 1.0
            match_entity.last_seen_at = now
            match_entity.evidence = {
                **(match_entity.evidence or {}),
                "apiId": raw.get("apiId"),
                "matchDate": raw.get("matchDate"),
                "leagueYear": raw.get("leagueYear"),
                "source": (
                    "historical_enrichment_plan_v2"
                ),
            }
            match_entity.save()

            touch_provider_identifier(
                match_entity,
                "goal_internal_id",
                fid,
                is_primary=True,
                seen_at=now,
                metadata={
                    "source": "goal_rescue_plan_v2",
                },
            )

            if raw.get("apiId") not in (
                None,
                "",
            ):
                result = touch_provider_identifier(
                    match_entity,
                    "api_id",
                    raw.get("apiId"),
                    seen_at=now,
                    metadata={
                        "source": (
                            "goal_rescue_plan_v2"
                        ),
                    },
                )

                if result.status == "collision":
                    counters[
                        "IDENTIFIER_COLLISION"
                    ] += 1
                    continue

            # -------------------------------------------------
            # Match link
            # -------------------------------------------------

            existing = (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    external_match_id=fid,
                )
                .first()
            )

            if (
                existing is not None
                and existing.match_id != match.pk
            ):
                counters["MATCH_LINK_CONFLICT"] += 1

                print(
                    "MATCH LINK CONFLICT",
                    fid,
                    existing.match_id,
                    "!=",
                    match.pk,
                )
                continue

            evidence = {
                "apiId": raw.get("apiId"),
                "leagueId": raw.get("leagueId"),
                "leagueName": raw.get("leagueName"),
                "leagueYear": raw.get("leagueYear"),
                "matchDate": raw.get("matchDate"),
                "resolver_version": (
                    "historical_planner_v2_exact"
                ),
                "rescue_target": True,
                "rescue_reason": "missing_stats_and_lineups",
                "source_file": plan_row.get(
                    "source_file"
                ),
            }

            defaults = {
                "match": match,
                "external_home_team_id": str(
                    raw.get("homeTeamId") or ""
                ),
                "external_away_team_id": str(
                    raw.get("awayTeamId") or ""
                ),
                "external_tournament_id": str(
                    raw.get("leagueId") or ""
                ),
                "external_home_name": str(
                    raw.get("homeTeamName") or ""
                ),
                "external_away_name": str(
                    raw.get("awayTeamName") or ""
                ),
                "source_kickoff": kickoff,
                "resolution_method": (
                    ResolutionMethod.EXACT
                ),
                "confidence": 1.0,
                "direct_score": 1.0,
                "reverse_score": 0.0,
                "margin": 1.0,
                "kickoff_delta_seconds": 0,
                "is_safe": True,
                "is_verified": False,
                "evidence": evidence,
                "last_seen_at": now,
            }

            if existing is None:
                ProviderMatchLink.objects.create(
                    provider=provider,
                    external_match_id=fid,
                    first_seen_at=now,
                    **defaults,
                )
                counters["LINK_CREATED"] += 1

            else:
                for field, value in defaults.items():
                    setattr(
                        existing,
                        field,
                        value,
                    )

                existing.save()
                counters["LINK_UPDATED"] += 1

            counters["IMPORTED"] += 1

        print()
        print("=" * 110)
        print("RESULT")
        print("=" * 110)

        for key in sorted(counters):
            print(
                f"{key:30} "
                f"{counters[key]}"
            )
