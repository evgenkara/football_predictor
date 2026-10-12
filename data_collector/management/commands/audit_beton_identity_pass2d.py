"""BETON Identity v1.2 Pass 2D.

Diagnostic only.

Goal:
    Find canonical API-Football fixtures for unresolved BETON odds events
    using team identity as the primary signal.

Important:
    - kickoff is NOT an identity gate here;
    - DIRECT and SWAPPED orientations are both tested;
    - competition is supporting evidence;
    - structural incompatibility is fail-closed;
    - no mapping is promoted;
    - no production resolver is changed.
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
from data_collector.beton_altenar.competition_resolution import (
    competition_structure_compatible,
    country_compatibility,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.team_resolution import compare_team_names
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.management.commands.audit_beton_primary_v1 import _events


HISTORY_ROOT = Path("cache/beton_altenar/history")
TARGET_DATE = "2026-10-01"

V11_RECOVERED = Path(
    "artifacts/odds_beton_identity_v1_1/recovered_safe.json"
)

# Frozen 21 new mappings from the completed v1.2 merged shadow audit.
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


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )


def _collect_event_ids(value, result: set[str]) -> None:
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


def _team_score(comparison) -> tuple[float, str]:
    """Diagnostic team-identity score using the actual compare_team_names scale.

    ordered_token_similarity and edit_similarity are 0..100.
    token_overlap is 0..1.

    This is shadow-only and intentionally does not promote aliases.
    """

    if not comparison.structural_compatible:
        return 0.0, "STRUCTURAL_MISMATCH"

    # Exact / deterministic identity evidence.
    if comparison.raw_exact:
        return 100.0, "RAW_EXACT"

    if comparison.casefold_exact:
        return 100.0, "CASEFOLD_EXACT"

    if comparison.unicode_exact:
        return 100.0, "UNICODE_EXACT"

    if comparison.designator_normalized_exact:
        return 99.0, "DESIGNATOR_NORMALIZED_EXACT"

    if comparison.diacritic_insensitive_exact:
        return 98.0, "DIACRITIC_INSENSITIVE_EXACT"

    if comparison.token_set_equal:
        return 97.0, "TOKEN_SET_EQUAL"

    if comparison.abbreviation_relationship:
        return 96.0, "ABBREVIATION_RELATIONSHIP"

    if comparison.safe_rule:
        return 95.0, str(comparison.safe_rule)

    # Fuzzy values are already percentages (0..100).
    base = max(
        float(comparison.ordered_token_similarity),
        float(comparison.edit_similarity),
    )

    overlap = float(comparison.token_overlap)

    if overlap >= 0.75:
        base += 2.0
    elif overlap >= 0.50:
        base += 1.0

    # Never allow fuzzy evidence to masquerade as deterministic identity.
    base = min(base, 94.0)

    if base >= 90.0:
        classification = "FUZZY_STRONG"
    elif base >= 80.0:
        classification = "FUZZY_GOOD"
    elif base >= 70.0:
        classification = "FUZZY_REVIEW"
    else:
        classification = "FUZZY_WEAK"

    return round(base, 3), classification


def _time_bucket(seconds: float) -> str:
    minutes = abs(seconds) / 60.0

    if minutes <= 5:
        return "0-5m"
    if minutes <= 30:
        return "5-30m"
    if minutes <= 60:
        return "30-60m"
    if minutes <= 120:
        return "1-2h"
    if minutes <= 360:
        return "2-6h"
    if minutes <= 720:
        return "6-12h"
    if minutes <= 1440:
        return "12-24h"
    return ">24h"


def _time_bonus(seconds: float) -> float:
    minutes = abs(seconds) / 60.0

    if minutes <= 5:
        return 2.0
    if minutes <= 60:
        return 1.5
    if minutes <= 120:
        return 1.0
    if minutes <= 360:
        return 0.5

    # Deliberately no hard rejection.
    return 0.0


def _comparison_payload(comparison, score: float, classification: str) -> dict:
    return {
        "score": score,
        "classification": classification,
        "raw_exact": comparison.raw_exact,
        "casefold_exact": comparison.casefold_exact,
        "unicode_exact": comparison.unicode_exact,
        "diacritic_insensitive_exact": comparison.diacritic_insensitive_exact,
        "designator_normalized_exact": comparison.designator_normalized_exact,
        "token_set_equal": comparison.token_set_equal,
        "token_overlap": round(comparison.token_overlap, 4),
        "ordered_token_similarity": round(
            comparison.ordered_token_similarity, 3
        ),
        "edit_similarity": round(comparison.edit_similarity, 3),
        "abbreviation_relationship": comparison.abbreviation_relationship,
        "structural_compatible": comparison.structural_compatible,
        "safe_rule": comparison.safe_rule,
    }


def _evaluate_pair(event, fixture, swapped: bool) -> dict | None:
    if swapped:
        home_cmp = compare_team_names(event.home_name, fixture.away_name)
        away_cmp = compare_team_names(event.away_name, fixture.home_name)
        orientation = "SWAPPED"
    else:
        home_cmp = compare_team_names(event.home_name, fixture.home_name)
        away_cmp = compare_team_names(event.away_name, fixture.away_name)
        orientation = "DIRECT"

    home_score, home_class = _team_score(home_cmp)
    away_score, away_class = _team_score(away_cmp)

    if not home_cmp.structural_compatible or not away_cmp.structural_compatible:
        return None

    kickoff_delta = (
        event.kickoff - fixture.kickoff
    ).total_seconds()

    competition = competition_structure_compatible(event, fixture)
    country = country_compatibility(event, fixture)

    # TEAM-FIRST identity score.
    #
    # Team identity is the primary signal.
    # Competition, country and kickoff are contextual evidence only.
    #
    # IMPORTANT:
    # A provider-level competition/country mismatch must NOT destroy
    # an otherwise strong team identity. BETON and API-Football may
    # legitimately use different competition labels and country scopes.
    #
    # Structural incompatibility is handled separately as a hard gate.
    pair_score = (
        home_score * 0.45
        + away_score * 0.45
        + (5.0 if competition is True else 0.0)
        + (2.0 if country is True else 0.0)
        + _time_bonus(kickoff_delta)
    )

    pair_min = min(home_score, away_score)

    # Pass 2D is intentionally TEAM-FIRST.
    #
    # Competition and country are contextual evidence, not identity gates.
    # Provider naming can legitimately differ between BETON and API-Football.
    #
    # Structural incompatibility remains a hard rejection above.
    pair_min = min(home_score, away_score)

    if pair_min >= 90:
        classification = "STRONG_SHADOW"
    elif pair_min >= 80:
        classification = "GOOD_SHADOW"
    elif pair_min >= 60:
        classification = "REVIEW_SHADOW"
    else:
        classification = "WEAK_SHADOW"

    return {
        "api_fixture_id": str(fixture.api_football_fixture_id),
        "api_match_id": fixture.match_id,
        "api_home": fixture.home_name,
        "api_away": fixture.away_name,
        "api_league": fixture.league_name,
        "api_country": fixture.country_name,
        "api_league_id": fixture.api_league_id,
        "api_season": fixture.api_season,
        "orientation": orientation,
        "kickoff_delta_seconds": round(kickoff_delta, 3),
        "kickoff_delta_hours": round(abs(kickoff_delta) / 3600.0, 3),
        "time_bucket": _time_bucket(kickoff_delta),
        "competition_compatible": competition,
        "country_compatible": country,
        "pair_score": round(pair_score, 3),
        "classification": classification,
        "home": _comparison_payload(
            home_cmp, home_score, home_class
        ),
        "away": _comparison_payload(
            away_cmp, away_score, away_class
        ),
    }


def _best_candidates(event, fixtures, limit: int) -> list[dict]:
    candidates = []

    for fixture in fixtures:
        direct = _evaluate_pair(event, fixture, False)
        swapped = _evaluate_pair(event, fixture, True)

        if direct is not None:
            candidates.append(direct)

        if swapped is not None:
            candidates.append(swapped)

    candidates.sort(
        key=lambda row: (
            -row["pair_score"],
            -min(row["home"]["score"], row["away"]["score"]),
            abs(row["kickoff_delta_seconds"]),
            row["api_match_id"],
        )
    )

    # Keep only the best orientation for each API fixture.
    unique = []
    seen = set()

    for row in candidates:
        fixture_id = row["api_fixture_id"]

        if fixture_id in seen:
            continue

        seen.add(fixture_id)
        unique.append(row)

        if len(unique) >= limit:
            break

    return unique


class Command(BaseCommand):
    help = "BETON Identity v1.2 Pass 2D team-pair diagnostic"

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
            default="artifacts/odds_beton_identity_v1_2/pass2d",
        )
        parser.add_argument(
            "--top",
            type=int,
            default=5,
        )

    def handle(self, *args, **options):
        history_root = options["history_root"]
        target_date = options["target_date"]
        output = Path(options["output_dir"])
        top = max(1, options["top"])

        snapshots = discover_snapshots(history_root)

        selected = [
            row
            for row in snapshots
            if row.local_date.isoformat() == target_date
        ]

        if not selected:
            raise CommandError(
                f"no immutable BETON snapshots for {target_date}"
            )

        selected.sort(key=lambda row: row.captured_at)
        late = selected[-1]

        context = load_snapshot_api_context(late)

        if context.status != ApiContextStatus.AVAILABLE_VALID:
            raise CommandError(
                f"late snapshot API context unavailable: {context.status}"
            )

        events = _events(late)
        fixtures = fixtures_from_api_context(context)

        if len(events) != 158:
            raise CommandError(
                f"expected 158 BETON events, got {len(events)}"
            )

        if len(fixtures) != 127:
            raise CommandError(
                f"expected 127 API fixtures, got {len(fixtures)}"
            )

        # ------------------------------------------------------------
        # Reconstruct V1 SAFE correctly.
        #
        # IMPORTANT:
        # safe_results is not the frozen 57-event SAFE cohort.
        # The authoritative V1 classification is in run.resolutions.
        # ------------------------------------------------------------
        v1_run = resolve_safe_fixtures(events, fixtures)

        v1_ids = {
            str(row.source_event_id)
            for row in v1_run.resolutions
            if row.classification
            == MatchClassification.MATCHED_HIGH_CONFIDENCE
        }

        if len(v1_ids) != 57:
            raise CommandError(
                f"expected 57 V1 SAFE events, got {len(v1_ids)}"
            )

        v11_ids = _artifact_event_ids(V11_RECOVERED)

        if len(v11_ids) != 8:
            raise CommandError(
                f"expected 8 V1.1 recovered events, got {len(v11_ids)}"
            )

        trusted_ids = v1_ids | v11_ids

        if len(trusted_ids) != 65:
            raise CommandError(
                f"expected 65 trusted events, got {len(trusted_ids)}"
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
        # Diagnose every unresolved BETON event.
        # ------------------------------------------------------------
        rows = []
        class_counts = Counter()
        time_buckets = Counter()
        orientation_counts = Counter()
        collision_targets = {}

        for event in unresolved:
            candidates = _best_candidates(
                event,
                fixtures,
                top,
            )

            best = candidates[0] if candidates else None
            runner_up = candidates[1] if len(candidates) > 1 else None

            margin = (
                best["pair_score"] - runner_up["pair_score"]
                if best and runner_up
                else None
            )

            row = {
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
                "candidate_count": len(candidates),
                "best_margin": (
                    round(margin, 3)
                    if margin is not None
                    else None
                ),
                "candidates": candidates,
            }

            if best:
                class_counts[best["classification"]] += 1
                time_buckets[best["time_bucket"]] += 1
                orientation_counts[best["orientation"]] += 1

                collision_targets.setdefault(
                    best["api_fixture_id"], []
                ).append(str(event.source_event_id))

            else:
                class_counts["NO_TEAM_PAIR_CANDIDATE"] += 1

            rows.append(row)

        # ------------------------------------------------------------
        # Shadow collision audit.
        # ------------------------------------------------------------
        collisions = {
            fixture_id: event_ids
            for fixture_id, event_ids in collision_targets.items()
            if len(event_ids) > 1
        }

        strong = [
            row
            for row in rows
            if row["candidates"]
            and row["candidates"][0]["classification"]
            == "STRONG_SHADOW"
        ]

        good = [
            row
            for row in rows
            if row["candidates"]
            and row["candidates"][0]["classification"]
            == "GOOD_SHADOW"
        ]

        report = {
            "schema_version": "odds_beton_identity_v1_2_pass2d",
            "target_date": target_date,
            "diagnostic_only": True,
            "promotion": False,
            "frozen_input": {
                "beton_events": len(events),
                "api_fixtures": len(fixtures),
                "v1_safe": len(v1_ids),
                "v1_1_recovered": len(v11_ids),
                "trusted": len(trusted_ids),
                "v1_2_new": len(V12_NEW_EVENT_IDS),
                "merged": len(merged_ids),
                "unresolved": len(unresolved),
            },
            "summary": {
                "strong_shadow": len(strong),
                "good_shadow": len(good),
                "review_shadow": class_counts["REVIEW_SHADOW"],
                "weak_shadow": class_counts["WEAK_SHADOW"],
                "no_team_pair_candidate": class_counts[
                    "NO_TEAM_PAIR_CANDIDATE"
                ],
                "direct": orientation_counts["DIRECT"],
                "swapped": orientation_counts["SWAPPED"],
                "colliding_best_targets": len(collisions),
                "time_buckets": dict(sorted(time_buckets.items())),
            },
            "collisions": collisions,
            "events": rows,
        }

        _dump(output / "pass2d_diagnostic.json", report)

        # ------------------------------------------------------------
        # Console report
        # ------------------------------------------------------------
        self.stdout.write("")
        self.stdout.write("=" * 100)
        self.stdout.write(
            "BETON IDENTITY v1.2 — PASS 2D TEAM-FIRST DIAGNOSTIC"
        )
        self.stdout.write("=" * 100)

        self.stdout.write(
            f"BETON events:             {len(events)}"
        )
        self.stdout.write(
            f"API fixtures:             {len(fixtures)}"
        )
        self.stdout.write(
            f"Trusted V1/V1.1:          {len(trusted_ids)}"
        )
        self.stdout.write(
            f"V1.2 new:                 {len(V12_NEW_EVENT_IDS)}"
        )
        self.stdout.write(
            f"Unresolved:               {len(unresolved)}"
        )

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write("PASS 2D SHADOW SUMMARY")
        self.stdout.write("-" * 100)

        for key in (
            "strong_shadow",
            "good_shadow",
            "review_shadow",
            "weak_shadow",
            "no_team_pair_candidate",
            "direct",
            "swapped",
            "colliding_best_targets",
        ):
            self.stdout.write(
                f"{key:30s}: {report['summary'][key]}"
            )

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write("TIME DELTA BUCKETS")
        self.stdout.write("-" * 100)

        for key, value in sorted(time_buckets.items()):
            self.stdout.write(f"{key:15s}: {value}")

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write(
            "STRONG / GOOD SHADOW CANDIDATES"
        )
        self.stdout.write("-" * 100)

        display = strong + good

        for row in display[: max(top * 3, 15)]:
            best = row["candidates"][0]

            self.stdout.write(
                f"{row['beton_event_id']} | "
                f"{row['beton_home']} — {row['beton_away']}"
            )

            self.stdout.write(
                f"    -> {best['api_fixture_id']} | "
                f"{best['api_home']} — {best['api_away']} | "
                f"{best['orientation']} | "
                f"PAIR={best['pair_score']} | "
                f"Δ={best['kickoff_delta_hours']}h | "
                f"{best['classification']}"
            )

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write(
            f"FULL REPORT: {output / 'pass2d_diagnostic.json'}"
        )
        self.stdout.write("-" * 100)
        self.stdout.write(
            "NO MAPPINGS PROMOTED. SHADOW ONLY."
        )
