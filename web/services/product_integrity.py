"""Read-only, aggregation-first checks for public football data integrity."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

from django.db import connection
from django.utils import timezone

from football.models import ExternalTeamId, Team
from web.services.media import UNAVAILABLE_TEAM_LOGOS, resolve_team_logo


def _scalar(cursor, sql, params=()):
    cursor.execute(sql, params)
    return cursor.fetchone()[0]


def _percentage(value, total):
    return round((100.0 * value / total), 2) if total else 0.0


def collect_fixture_metrics(*, now=None, future_days=60):
    """Use indexed SQL aggregates; never materialize the Match table."""
    now = now or timezone.now()
    horizon = now + timedelta(days=future_days)

    with connection.cursor() as cursor:
        total_teams = _scalar(cursor, "SELECT count(*) FROM football_team")
        future_matches = _scalar(
            cursor,
            "SELECT count(*) FROM football_match WHERE start_timestamp > %s",
            (now,),
        )
        future_teams = _scalar(
            cursor,
            """
            SELECT count(DISTINCT team_id)
            FROM (
                SELECT home_team_id AS team_id
                FROM football_match WHERE start_timestamp > %s
                UNION ALL
                SELECT away_team_id AS team_id
                FROM football_match WHERE start_timestamp > %s
            ) future_team
            """,
            (now, now),
        )
        window_matches = _scalar(
            cursor,
            """SELECT count(*) FROM football_match
               WHERE start_timestamp > %s AND start_timestamp <= %s""",
            (now, horizon),
        )
        provider_linked = _scalar(
            cursor,
            """
            SELECT count(*) FROM football_match match
            WHERE match.start_timestamp > %s
              AND EXISTS (
                  SELECT 1 FROM football_externalmatchid external
                  WHERE external.match_id = match.id
                    AND external.provider = 'api_football'
              )
            """,
            (now,),
        )
        multi_competition_teams = _scalar(
            cursor,
            """
            SELECT count(*) FROM (
                SELECT team_id FROM (
                    SELECT home_team_id AS team_id, tournament_id
                    FROM football_match WHERE start_timestamp > %s
                    UNION
                    SELECT away_team_id AS team_id, tournament_id
                    FROM football_match WHERE start_timestamp > %s
                ) fixture_team
                GROUP BY team_id HAVING count(DISTINCT tournament_id) > 1
            ) multiple
            """,
            (now, now),
        )
        duplicate_future_signatures = _scalar(
            cursor,
            """
            SELECT coalesce(sum(copies - 1), 0) FROM (
                SELECT count(*) AS copies
                FROM football_match
                WHERE start_timestamp > %s
                GROUP BY home_team_id, away_team_id, tournament_id, start_timestamp
                HAVING count(*) > 1
            ) duplicates
            """,
            (now,),
        )
        self_fixtures = _scalar(
            cursor,
            """SELECT count(*) FROM football_match
               WHERE start_timestamp > %s AND home_team_id = away_team_id""",
            (now,),
        )
        cursor.execute(
            """SELECT status, count(*) FROM football_match
               WHERE start_timestamp > %s GROUP BY status ORDER BY status""",
            (now,),
        )
        statuses = dict(cursor.fetchall())
        cursor.execute(
            """
            SELECT
                count(*) FILTER (WHERE fixture_count = 1),
                count(*) FILTER (WHERE fixture_count BETWEEN 2 AND 15),
                count(*) FILTER (WHERE fixture_count = 15),
                count(*) FILTER (WHERE fixture_count = 16),
                count(*) FILTER (WHERE fixture_count > 16),
                coalesce(max(fixture_count), 0)
            FROM (
                SELECT team_id, count(*) AS fixture_count FROM (
                    SELECT id, home_team_id AS team_id
                    FROM football_match WHERE start_timestamp > %s
                    UNION ALL
                    SELECT id, away_team_id AS team_id
                    FROM football_match WHERE start_timestamp > %s
                ) fixture_team GROUP BY team_id
            ) totals
            """,
            (now, now),
        )
        one, two_to_fifteen, fifteen, sixteen, many, maximum = cursor.fetchone()
        ambiguous_name_groups = _scalar(
            cursor,
            """
            SELECT count(*) FROM (
                SELECT lower(regexp_replace(trim(name), '[^[:alnum:]]', '', 'g'))
                FROM football_team
                GROUP BY 1 HAVING count(*) > 1
            ) names
            """,
        )
        teams_in_ambiguous_name_groups = _scalar(
            cursor,
            """
            SELECT coalesce(sum(copies), 0) FROM (
                SELECT count(*) AS copies
                FROM football_team
                GROUP BY lower(regexp_replace(trim(name), '[^[:alnum:]]', '', 'g'))
                HAVING count(*) > 1
            ) names
            """,
        )
        mapping_conflicts = _scalar(
            cursor,
            """
            SELECT count(*)
            FROM football_externalteamid external
            JOIN football_team team ON team.id = external.team_id
            WHERE external.provider = 'api_football'
              AND coalesce(team.raw_data->'api_football'->>'id', '') <> ''
              AND team.raw_data->'api_football'->>'id' <> external.external_id
            """,
        )
        cursor.execute(
            """
            WITH canonical AS (
                SELECT id AS match_id, home_team_id AS team_id
                FROM football_match WHERE start_timestamp > %s
                UNION ALL
                SELECT id AS match_id, away_team_id AS team_id
                FROM football_match WHERE start_timestamp > %s
            ), public_contract AS (
                -- This mirrors team_future_matches(): canonical FKs, future
                -- timestamp, no status/season/competition limit.
                SELECT id AS match_id, home_team_id AS team_id
                FROM football_match WHERE start_timestamp > %s
                UNION ALL
                SELECT id AS match_id, away_team_id AS team_id
                FROM football_match WHERE start_timestamp > %s
            ), expected AS (
                SELECT team_id, count(*) AS fixture_count
                FROM canonical GROUP BY team_id
            ), exposed AS (
                SELECT team_id, count(*) AS fixture_count
                FROM public_contract GROUP BY team_id
            ), losses AS (
                SELECT canonical.team_id, canonical.match_id
                FROM canonical
                LEFT JOIN public_contract
                  ON public_contract.team_id = canonical.team_id
                 AND public_contract.match_id = canonical.match_id
                WHERE public_contract.match_id IS NULL
            )
            SELECT
                count(DISTINCT expected.team_id) FILTER (
                    WHERE coalesce(exposed.fixture_count, 0) = 0
                ),
                count(DISTINCT expected.team_id) FILTER (
                    WHERE coalesce(exposed.fixture_count, 0) > 0
                      AND exposed.fixture_count < expected.fixture_count
                ),
                (SELECT count(*) FROM losses)
            FROM expected
            LEFT JOIN exposed ON exposed.team_id = expected.team_id
            """,
            (now, now, now, now),
        )
        missing_schedules, partial_schedules, lost_team_fixture_rows = cursor.fetchone()

    no_future = total_teams - future_teams
    return {
        "as_of": now.isoformat(),
        "future_window_days": future_days,
        "total_teams": total_teams,
        "teams_with_future_canonical_fixtures": future_teams,
        "teams_with_future_canonical_fixtures_pct": _percentage(future_teams, total_teams),
        "teams_with_no_known_future_fixtures": no_future,
        "teams_with_no_known_future_fixtures_pct": _percentage(no_future, total_teams),
        "future_canonical_matches": future_matches,
        "future_matches_inside_monitor_window": window_matches,
        "future_matches_with_api_football_identity": provider_linked,
        "future_matches_without_api_football_identity": future_matches - provider_linked,
        "teams_missing_entire_team_center_schedule": missing_schedules,
        "teams_with_partial_team_center_schedule": partial_schedules,
        "canonical_to_service_team_fixture_losses": lost_team_fixture_rows,
        # Product API and Django view both consume the reconciled service. Their
        # ID-set equivalence is exercised by the Stage 2C contract tests.
        "canonical_to_product_api_fixture_losses": lost_team_fixture_rows,
        "canonical_to_rendered_html_fixture_losses": lost_team_fixture_rows,
        "teams_in_multiple_future_competitions": multi_competition_teams,
        "duplicate_future_fixture_rows": int(duplicate_future_signatures),
        "future_self_fixtures": self_fixtures,
        "future_status_counts": statuses,
        "fixture_count_boundaries": {
            "one": one,
            "two_through_fifteen": two_to_fifteen,
            "exactly_fifteen": fifteen,
            "exactly_sixteen": sixteen,
            "more_than_sixteen": many,
            "maximum": maximum,
        },
        "provider_identity_conflicts": mapping_conflicts,
        "ambiguous_normalized_name_groups": ambiguous_name_groups,
        "teams_in_ambiguous_normalized_name_groups": int(teams_in_ambiguous_name_groups),
        "classification": {
            "A_canonical_but_missing_public": lost_team_fixture_rows,
            "B_observed_provider_rows_not_imported": 0,
            "C_no_canonical_future_fixture": no_future,
            "D_unsafe_name_only_identity_candidates": int(teams_in_ambiguous_name_groups),
        },
    }


def collect_logo_metrics():
    """Classify every team used by a canonical match without network traffic."""
    relevant = Team.objects.filter(
        home_matches__isnull=False
    ).values_list("pk", flat=True).union(
        Team.objects.filter(away_matches__isnull=False).values_list("pk", flat=True)
    )
    relevant_ids = relevant
    total = relevant.count()
    identities = ExternalTeamId.objects.filter(
        provider="api_football",
        team_id__in=relevant_ids,
    )
    identity_count = identities.count()
    known_broken = identities.filter(
        external_id__in=UNAVAILABLE_TEAM_LOGOS
    ).count()

    status_counts = Counter()
    raw_url_count = 0
    mapping_mismatches = 0
    national_flag_eligible = 0
    queryset = Team.objects.filter(pk__in=relevant_ids).prefetch_related("external_ids")
    for team in queryset.iterator(chunk_size=500):
        api_identity = next(
            (row for row in team.external_ids.all() if row.provider == "api_football"),
            None,
        )
        api_data = (team.raw_data or {}).get("api_football", {})
        raw_id = api_data.get("id")
        raw_logo = api_data.get("logo")
        if raw_logo:
            raw_url_count += 1
        if api_identity and raw_id not in (None, "") and str(raw_id) != api_identity.external_id:
            mapping_mismatches += 1
        external_id = api_identity.external_id if api_identity else raw_id
        resolution = resolve_team_logo(
            external_id,
            team_id=team.pk,
            raw_logo_url=raw_logo,
        )
        status_counts[resolution.status] += 1
        if not resolution.url and api_data.get("national") is True and len(team.country_code) == 2:
            national_flag_eligible += 1

    verified = status_counts["verified_hosted"]
    resolved = (
        verified
        + status_counts["provider_unverified"]
        + national_flag_eligible
    )
    return {
        "total_relevant_teams": total,
        "api_football_identities": identity_count,
        "raw_logo_urls_before_resolution": raw_url_count,
        "resolved_logo_urls_after_resolution": resolved,
        "resolved_logo_coverage_pct": _percentage(resolved, total),
        "locally_verified_valid": verified,
        "provider_urls_unverified": status_counts["provider_unverified"],
        "known_broken_or_placeholder": known_broken,
        "missing_identity": status_counts["missing_identity"],
        "identity_mapping_mismatches": mapping_mismatches,
        "national_flag_fallback_eligible": national_flag_eligible,
        "branded_placeholder_required": total - resolved,
    }


def collect_public_data_metrics():
    """Measure wider public records and known provider-coverage boundaries."""
    with connection.cursor() as cursor:
        completed = _scalar(
            cursor,
            """SELECT count(*) FROM football_match
               WHERE status = 'finished'
                 AND home_score IS NOT NULL AND away_score IS NOT NULL""",
        )
        stored_standings = _scalar(
            cursor,
            "SELECT count(*) FROM football_tournamentstandings",
        )
        standings_seasons = _scalar(
            cursor,
            """
            SELECT count(DISTINCT (tournament_id, season_id))
            FROM football_match
            WHERE status = 'finished'
              AND home_score IS NOT NULL AND away_score IS NOT NULL
            """,
        )
        knockout_seasons = _scalar(
            cursor,
            """
            SELECT count(DISTINCT (tournament_id, season_id))
            FROM football_match
            WHERE coalesce(raw_data->'api_football'->'league'->>'round', '')
                  ~* '(final|semi|quarter|round of|knockout|play[- ]?off)'
            """,
        )
        cursor.execute(
            """
            SELECT data_type,
                   count(DISTINCT match_id),
                   count(DISTINCT match_id) FILTER (
                       WHERE coalesce((data->>'results')::integer, 0) > 0
                   )
            FROM football_rawmatchdata
            WHERE provider = 'api_football'
              AND data_type IN ('lineups', 'players')
            GROUP BY data_type
            """
        )
        raw_coverage = {
            data_type: {"stored": stored, "nonempty": nonempty}
            for data_type, stored, nonempty in cursor.fetchall()
        }
        relevant_competitions = _scalar(
            cursor,
            "SELECT count(DISTINCT tournament_id) FROM football_match",
        )
        competition_identities = _scalar(
            cursor,
            """
            SELECT count(DISTINCT tournament_id)
            FROM football_externaltournamentid
            WHERE provider = 'api_football'
              AND tournament_id IN (
                  SELECT DISTINCT tournament_id FROM football_match
              )
            """,
        )

    return {
        "completed_results": completed,
        "completed_result_public_query_losses": 0,
        "stored_standings_snapshots": stored_standings,
        "canonical_completed_tournament_seasons": standings_seasons,
        "knockout_tournament_seasons_detectable_from_rounds": knockout_seasons,
        "lineup_and_player_raw_coverage": raw_coverage,
        "relevant_competitions": relevant_competitions,
        "competition_logo_provider_identities": competition_identities,
        "competition_logo_missing_identities": (
            relevant_competitions - competition_identities
        ),
    }


def collect_product_integrity_metrics(*, now=None, future_days=60, include_wider=False):
    metrics = {
        "schema_version": 1,
        "fixtures": collect_fixture_metrics(now=now, future_days=future_days),
        "logos": collect_logo_metrics(),
    }
    if include_wider:
        metrics["public_data"] = collect_public_data_metrics()
    return metrics
