"""BETON Identity v1.2 Pass 2C diagnostic.

Purpose:
    Diagnose the remaining BETON -> API-Football identity gap without using
    kickoff as a hard identity gate.

This is diagnostic/shadow-only. It does not promote mappings.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.canonical_fixture_resolver import (
    CanonicalFixtureResolver,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.management.commands.audit_beton_primary_v1 import _events


HISTORY_ROOT = Path("cache/beton_altenar/history")
TARGET_DATE = "2026-10-01"

V11_RECOVERED = Path(
    "artifacts/odds_beton_identity_v1_1/recovered_safe.json"
)

# Exact 21 matches from the completed v1.2 merged shadow audit.
V12_NEW_EVENT_IDS = {
    "17708312",
    "17759062",
    "17759190",
    "17759194",
    "17787608",
    "17788591",
    "17805441",
    "17823217",
    "17823225",
    "17823228",
    "17823231",
    "17823232",
    "17828743",
    "17833315",
    "17839913",
    "17841645",
    "17843065",
    "17849463",
    "17851797",
    "17883316",
    "17888965",
}

MIN_WEAKEST = 68.0
MIN_AVERAGE = 78.0
STRONG_MARGIN = 8.0


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _collect_event_ids(value, result: set[str]) -> None:
    """Recursively collect beton_event_id values from an artifact."""
    if isinstance(value, dict):
        if value.get("beton_event_id") is not None:
            result.add(str(value["beton_event_id"]))
        for child in value.values():
            _collect_event_ids(child, result)
    elif isinstance(value, list):
        for child in value:
            _collect_event_ids(child, result)


def _artifact_event_ids(path: Path) -> set[str]:
    if not path.exists():
        raise CommandError(f"required artifact missing: {path}")

    payload = json.loads(path.read_text(encoding="utf-8"))
    result: set[str] = set()
    _collect_event_ids(payload, result)
    return result


def _time_bucket(delta_seconds: int) -> str:
    value = abs(delta_seconds)

    if value <= 20 * 60:
        return "T<=20M"
    if value <= 60 * 60:
        return "20M<T<=1H"
    if value <= 2 * 3600:
        return "1H<T<=2H"
    if value <= 4 * 3600:
        return "2H<T<=4H"
    if value <= 6 * 3600:
        return "4H<T<=6H"
    return "T>6H"


def _strong(candidate) -> bool:
    return (
        candidate.weakest_team_score >= MIN_WEAKEST
        and candidate.average_team_score >= MIN_AVERAGE
    )


def _candidate_dict(candidate) -> dict:
    fixture = candidate.fixture
    return {
        "api_fixture_id": str(fixture.api_football_fixture_id),
        "api_match_id": fixture.match_id,
        "api_home": fixture.home_name,
        "api_away": fixture.away_name,
        "api_league_id": fixture.api_league_id,
        "api_league": fixture.league_name,
        "api_country": fixture.country_name,
        "api_kickoff": fixture.kickoff.isoformat(),
        "orientation": candidate.orientation.value,
        "kickoff_delta_seconds": candidate.kickoff_delta_seconds,
        "kickoff_delta_minutes": round(
            candidate.kickoff_delta_seconds / 60.0, 1
        ),
        "kickoff_bucket": _time_bucket(candidate.kickoff_delta_seconds),
        "home_team_score": candidate.source_home_score,
        "away_team_score": candidate.source_away_score,
        "weakest_team_score": candidate.weakest_team_score,
        "average_team_score": candidate.average_team_score,
        "competition_name_score": candidate.competition_name_score,
        "country_compatible": candidate.country_compatible,
        "competition_structure_compatible": (
            candidate.competition_structure_compatible
        ),
        "competition_registry_verified": (
            candidate.competition_registry_verified
        ),
        "score": candidate.score,
        "eligible": candidate.eligible,
        "blockers": list(candidate.blockers),
        "provenance": list(candidate.provenance),
    }


def _classify(candidates: list) -> str:
    strong = [row for row in candidates if _strong(row)]

    if not strong:
        return "NO_STRONG_TEAM_PAIR"

    if len(strong) >= 2:
        margin = strong[0].score - strong[1].score
        if margin < STRONG_MARGIN:
            return "AMBIGUOUS_STRONG_PAIR"

    best = strong[0]

    if (
        best.source_home_score >= 99.0
        and best.source_away_score >= 99.0
    ):
        base = "EXACT_TEAM_PAIR"
    elif (
        best.source_home_score >= 97.0
        and best.source_away_score >= 97.0
    ):
        base = "NORMALIZED_TEAM_PAIR"
    else:
        base = "STRONG_TEAM_PAIR"

    if abs(best.kickoff_delta_seconds) > 20 * 60:
        return base + "_TIME_OFFSET"

    return base


class Command(BaseCommand):
    help = (
        "Diagnose remaining BETON identity mappings against all API fixtures "
        "without using kickoff as a hard identity gate."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--history-root",
            default=str(HISTORY_ROOT),
        )
        parser.add_argument(
            "--target-date",
            default=TARGET_DATE,
        )
        parser.add_argument(
            "--output-dir",
            default="artifacts/odds_beton_identity_v1_2_pass2c",
        )
        parser.add_argument(
            "--top",
            type=int,
            default=5,
            help="Number of API candidates retained per unresolved BETON event.",
        )

    def handle(self, *args, **options):
        history_root = Path(options["history_root"])
        target_date = options["target_date"]
        output = Path(options["output_dir"])
        top_n = max(1, options["top"])

        # ------------------------------------------------------------
        # 1. Frozen BETON input
        # ------------------------------------------------------------
        snapshots = [
            row
            for row in discover_snapshots(history_root)
            if row.local_date.isoformat() == target_date
        ]

        if not snapshots:
            raise CommandError(
                f"no immutable BETON snapshots for {target_date}"
            )

        snapshots.sort(key=lambda row: row.captured_at)
        late = snapshots[-1]

        events = _events(late)

        if len(events) != 158:
            raise CommandError(
                f"expected 158 BETON events, got {len(events)}"
            )

        # ------------------------------------------------------------
        # 2. Frozen API context
        # ------------------------------------------------------------
        context = load_snapshot_api_context(late)

        if context.status != ApiContextStatus.AVAILABLE_VALID:
            raise CommandError(
                f"API context unavailable: {context.status}"
            )

        fixtures = fixtures_from_api_context(context)

        if len(fixtures) != 127:
            raise CommandError(
                f"expected 127 API fixtures, got {len(fixtures)}"
            )

        # ------------------------------------------------------------
        # 3. Reconstruct trusted 65 + known v1.2 21
        #
        # IMPORTANT:
        # case_2026_10_01/recovered.json contains only SAFE_RULE
        # rows, not the complete V1 SAFE population.
        #
        # The frozen V1 SAFE cohort is therefore reconstructed by
        # running the exact V1 safe resolver against the frozen
        # 158 BETON / 127 API input.
        # ------------------------------------------------------------
        v1_run = resolve_safe_fixtures(events, fixtures)

        v1_ids = {
            str(row.event.source_event_id)
            for row in v1_run.safe_results
            if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
        }

        v11_ids = _artifact_event_ids(V11_RECOVERED)

        if len(v1_ids) != 57:
            raise CommandError(
                f"expected 57 v1 safe events, got {len(v1_ids)}"
            )

        if len(v11_ids) != 8:
            raise CommandError(
                f"expected 8 v1.1 recovered events, got {len(v11_ids)}"
            )

        trusted_ids = v1_ids | v11_ids

        if len(trusted_ids) != 65:
            raise CommandError(
                f"expected 65 trusted events, got {len(trusted_ids)}"
            )

        if trusted_ids & V12_NEW_EVENT_IDS:
            raise CommandError(
                "v1.2 new-event list overlaps trusted v1/v1.1 events"
            )

        merged_ids = trusted_ids | V12_NEW_EVENT_IDS

        if len(merged_ids) != 86:
            raise CommandError(
                f"expected 86 merged events, got {len(merged_ids)}"
            )

        event_by_id = {
            str(event.source_event_id): event
            for event in events
        }

        unresolved = [
            event
            for event in events
            if str(event.source_event_id) not in merged_ids
        ]

        if len(unresolved) != 72:
            raise CommandError(
                f"expected 72 unresolved events, got {len(unresolved)}"
            )

        # ------------------------------------------------------------
        # 4. Evaluate every unresolved BETON event against ALL
        #    127 API fixtures. No time candidate gate.
        # ------------------------------------------------------------
        resolver = CanonicalFixtureResolver()

        rows = []
        category_counts = Counter()
        time_buckets = Counter()

        for event in sorted(
            unresolved,
            key=lambda row: (
                row.kickoff.isoformat() if row.kickoff else "",
                str(row.source_event_id),
            ),
        ):
            evaluated = []

            for fixture in fixtures:
                candidate = resolver._evaluate_fixture(event, fixture)
                evaluated.append(candidate)

            evaluated.sort(
                key=lambda row: (
                    -row.score,
                    -row.weakest_team_score,
                    -row.average_team_score,
                    abs(row.kickoff_delta_seconds),
                    str(row.fixture.api_football_fixture_id),
                )
            )

            strong = [
                row for row in evaluated
                if _strong(row)
            ]

            category = _classify(evaluated)

            if strong:
                best_strong = strong[0]
                time_buckets[
                    _time_bucket(best_strong.kickoff_delta_seconds)
                ] += 1

            category_counts[category] += 1

            rows.append(
                {
                    "beton_event_id": str(event.source_event_id),
                    "beton_home": event.home_name,
                    "beton_away": event.away_name,
                    "beton_competition": event.source_champ_name,
                    "beton_category": event.source_category_name,
                    "beton_kickoff": (
                        event.kickoff.isoformat()
                        if event.kickoff
                        else None
                    ),
                    "diagnostic_classification": category,
                    "strong_candidate_count": len(strong),
                    "candidates": [
                        _candidate_dict(candidate)
                        for candidate in evaluated[:top_n]
                    ],
                }
            )

        # ------------------------------------------------------------
        # 5. Summary
        # ------------------------------------------------------------
        summary = {
            "schema_version": "beton_identity_v1_2_pass2c",
            "target_date": target_date,
            "beton_events": len(events),
            "api_fixtures": len(fixtures),
            "trusted_v1_v1_1": len(trusted_ids),
            "v1_2_new": len(V12_NEW_EVENT_IDS),
            "merged_events": len(merged_ids),
            "unresolved_events": len(unresolved),
            "classification_counts": dict(
                sorted(category_counts.items())
            ),
            "strong_candidate_time_buckets": dict(
                sorted(time_buckets.items())
            ),
            "v1_recovered_count": len(v1_ids),
            "v1_1_recovered_count": len(v11_ids),
            "v1_2_new_event_ids": sorted(V12_NEW_EVENT_IDS),
        }

        report = {
            "summary": summary,
            "events": rows,
        }

        _dump(output / "pass2c_diagnostic.json", report)

        # ------------------------------------------------------------
        # 6. Human-readable console report
        # ------------------------------------------------------------
        self.stdout.write("")
        self.stdout.write("=" * 96)
        self.stdout.write(
            "BETON IDENTITY v1.2 — PASS 2C TIME/TEAM DIAGNOSTIC"
        )
        self.stdout.write("=" * 96)

        self.stdout.write(
            f"BETON events:          {len(events)}"
        )
        self.stdout.write(
            f"API fixtures:          {len(fixtures)}"
        )
        self.stdout.write(
            f"Trusted v1/v1.1:       {len(trusted_ids)}"
        )
        self.stdout.write(
            f"v1.2 new:              {len(V12_NEW_EVENT_IDS)}"
        )
        self.stdout.write(
            f"Merged:                {len(merged_ids)}"
        )
        self.stdout.write(
            f"Unresolved:            {len(unresolved)}"
        )

        self.stdout.write("")
        self.stdout.write("CLASSIFICATION")
        self.stdout.write("-" * 96)

        for key, value in sorted(category_counts.items()):
            self.stdout.write(f"{key:<42} {value:>4}")

        self.stdout.write("")
        self.stdout.write("STRONG CANDIDATE TIME OFFSETS")
        self.stdout.write("-" * 96)

        for key, value in sorted(time_buckets.items()):
            self.stdout.write(f"{key:<20} {value:>4}")

        self.stdout.write("")
        self.stdout.write("UNRESOLVED EVENTS")
        self.stdout.write("-" * 96)

        for row in rows:
            best = row["candidates"][0] if row["candidates"] else None

            if best:
                self.stdout.write(
                    f'{row["beton_event_id"]} | '
                    f'{row["beton_home"]} — {row["beton_away"]} | '
                    f'{row["diagnostic_classification"]} | '
                    f'BEST={best["api_fixture_id"]} | '
                    f'{best["api_home"]} — {best["api_away"]} | '
                    f'Δt={best["kickoff_delta_minutes"]:+.1f}m | '
                    f'WT={best["weakest_team_score"]:.1f} | '
                    f'AVG={best["average_team_score"]:.1f} | '
                    f'SCORE={best["score"]:.1f}'
                )
            else:
                self.stdout.write(
                    f'{row["beton_event_id"]} | '
                    f'{row["beton_home"]} — {row["beton_away"]} | '
                    f'NO CANDIDATE'
                )

        self.stdout.write("")
        self.stdout.write(
            f"JSON: {output / 'pass2c_diagnostic.json'}"
        )
        self.stdout.write(
            self.style.SUCCESS("PASS 2C DIAGNOSTIC COMPLETE")
        )
