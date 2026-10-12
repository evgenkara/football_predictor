"""
BETON Identity v1.2 Pass 2F.

Global one-to-one identity shadow audit.

Purpose
-------
Test whether the remaining unresolved BETON events can be recovered by a
global assignment layer over the 41 API fixtures that remain after the
trusted + V1.2 control universe is reserved.

This command is SHADOW ONLY.

It does NOT:
    - modify canonical_fixture_resolver.py
    - modify any resolver
    - modify registries
    - write database state
    - promote mappings

Evidence layers
---------------
1. Current BETON team names.
2. Historical BETON competitor-name variants.
3. Current kickoff.
4. Historical kickoff observations.
5. Team structural compatibility.
6. Competition-name similarity.
7. Competition-structure compatibility.
8. Country compatibility as SOFT evidence.
9. DIRECT / SWAPPED orientation.
10. Global one-to-one assignment.

The current canonical resolver is used ONLY to reconstruct the frozen
V1.2 control universe. It is not changed and is not used to score Pass 2F.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from datetime import datetime

import numpy as np
from django.core.management.base import BaseCommand, CommandError
from scipy.optimize import linear_sum_assignment

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.competition_resolution import (
    competition_name_similarity,
    competition_structure_compatible,
    country_compatibility,
)
from data_collector.beton_altenar.canonical_fixture_resolver import (
    CanonicalFixtureResolver,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.team_resolution import compare_team_names
from data_collector.management.commands.audit_beton_primary_v1 import _events
from data_collector.management.commands.audit_beton_identity_pass2e1 import (
    _build_longitudinal_index,
    _trusted_mappings,
)


TARGET_DATE = "2026-10-01"

HISTORY_ROOT = Path("cache/beton_altenar/history")

OUTPUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/pass2f"
)

EXPECTED_BETON_EVENTS = 158
EXPECTED_API_FIXTURES = 127
EXPECTED_TRUSTED = 65
EXPECTED_CONTROL = 21
EXPECTED_UNRESOLVED = 72
EXPECTED_AVAILABLE_FIXTURES = 41

MIN_EDGE_SCORE = 35.0
MAX_TIME_DELTA_SECONDS = 24 * 3600


def _event_id(event) -> str:
    return str(event.source_event_id)


def _fixture_id(fixture) -> str:
    return str(fixture.api_football_fixture_id)


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _comparison_score(comparison) -> float:
    if not comparison.structural_compatible:
        return 0.0

    if (
        comparison.raw_exact
        or comparison.casefold_exact
        or comparison.unicode_exact
    ):
        return 100.0

    if (
        comparison.designator_normalized_exact
        or comparison.diacritic_insensitive_exact
    ):
        return 99.0

    if comparison.token_set_equal:
        return 97.0

    return max(
        comparison.ordered_token_similarity,
        comparison.edit_similarity,
        comparison.token_overlap * 100.0,
    )


def _best_name(
    source_name: str | None,
    fixture_name: str | None,
    historical_names: set[str],
) -> dict:
    candidates = {
        source_name or "",
        *(name for name in historical_names if name),
    }

    best = None

    for name in sorted(candidates):
        comparison = compare_team_names(
            name,
            fixture_name or "",
        )

        score = _comparison_score(comparison)

        row = {
            "score": round(score, 3),
            "matched_variant": name,
            "current_name": source_name,
            "structural_compatible": bool(
                comparison.structural_compatible
            ),
            "safe_rule": comparison.safe_rule,
        }

        if best is None or score > best["score"]:
            best = row

    if best is None:
        return {
            "score": 0.0,
            "matched_variant": source_name,
            "current_name": source_name,
            "structural_compatible": False,
            "safe_rule": None,
        }

    return best


def _time_score(seconds: float | None) -> float:
    if seconds is None:
        return 0.0

    delta = abs(seconds)

    if delta <= 5 * 60:
        return 100.0
    if delta <= 30 * 60:
        return 92.0
    if delta <= 60 * 60:
        return 84.0
    if delta <= 2 * 3600:
        return 74.0
    if delta <= 6 * 3600:
        return 60.0
    if delta <= 12 * 3600:
        return 35.0
    if delta <= 24 * 3600:
        return 15.0

    return 0.0


def _history_best_delta(
    fixture,
    event_history: list[dict],
) -> float | None:
    if fixture.kickoff is None:
        return None

    values = []

    for row in event_history:
        try:
            observed = datetime.fromisoformat(
                row["kickoff"]
            )
        except Exception:
            continue

        values.append(
            abs(
                (
                    observed - fixture.kickoff
                ).total_seconds()
            )
        )

    return min(values) if values else None


def _orientation_candidate(
    event,
    fixture,
    competitor_names,
    orientation: str,
    event_history: list[dict],
):
    if orientation == "DIRECT":
        home_target = fixture.home_name
        away_target = fixture.away_name
    else:
        home_target = fixture.away_name
        away_target = fixture.home_name

    home_id = (
        str(event.home_source_competitor_id)
        if event.home_source_competitor_id is not None
        else None
    )

    away_id = (
        str(event.away_source_competitor_id)
        if event.away_source_competitor_id is not None
        else None
    )

    home_variants = competitor_names.get(
        home_id,
        set(),
    )

    away_variants = competitor_names.get(
        away_id,
        set(),
    )

    home = _best_name(
        event.home_name,
        home_target,
        home_variants,
    )

    away = _best_name(
        event.away_name,
        away_target,
        away_variants,
    )

    if not (
        home["structural_compatible"]
        and away["structural_compatible"]
    ):
        return None

    weak = min(
        home["score"],
        away["score"],
    )

    average = (
        home["score"] + away["score"]
    ) / 2.0

    current_pair = (
        min(
            _comparison_score(
                compare_team_names(
                    event.home_name or "",
                    home_target or "",
                )
            ),
            _comparison_score(
                compare_team_names(
                    event.away_name or "",
                    away_target or "",
                )
            ),
        )
    )

    history_pair = min(
        home["score"],
        away["score"],
    )

    history_name_gain = max(
        0.0,
        history_pair - current_pair,
    )

    raw_delta = None

    if event.kickoff and fixture.kickoff:
        raw_delta = abs(
            (
                event.kickoff - fixture.kickoff
            ).total_seconds()
        )

    history_delta = _history_best_delta(
        fixture,
        event_history,
    )

    effective_delta = raw_delta

    if history_delta is not None:
        if effective_delta is None:
            effective_delta = history_delta
        else:
            effective_delta = min(
                effective_delta,
                history_delta,
            )

    if (
        effective_delta is not None
        and effective_delta > MAX_TIME_DELTA_SECONDS
    ):
        return None

    time_score = _time_score(
        effective_delta
    )

    competition_score = competition_name_similarity(
        event.source_champ_name,
        fixture.league_name,
    )

    competition_structure = (
        competition_structure_compatible(
            event,
            fixture,
        )
    )

    country = country_compatibility(
        event,
        fixture,
    )

    country_score = {
        True: 100.0,
        None: 50.0,
        False: 0.0,
    }[country]

    score = (
        weak * 0.50
        + average * 0.20
        + time_score * 0.15
        + competition_score * 0.10
        + country_score * 0.05
    )

    # Competition structure is contextual evidence, not an identity gate.
    if not competition_structure:
        score -= 8.0

    # Historical variants are evidence, but capped so that one historical
    # spelling cannot dominate the identity decision.
    score += min(
        5.0,
        history_name_gain * 0.20,
    )

    return {
        "api_fixture_id": _fixture_id(fixture),
        "api_match_id": fixture.match_id,
        "api_home": fixture.home_name,
        "api_away": fixture.away_name,
        "api_league": fixture.league_name,
        "api_country": fixture.country_name,
        "orientation": orientation,
        "kickoff_delta_seconds": (
            int(
                (
                    event.kickoff - fixture.kickoff
                ).total_seconds()
            )
            if event.kickoff and fixture.kickoff
            else None
        ),
        "effective_time_delta_seconds": (
            round(effective_delta, 3)
            if effective_delta is not None
            else None
        ),
        "history_best_delta_seconds": (
            round(history_delta, 3)
            if history_delta is not None
            else None
        ),
        "home_score": round(home["score"], 3),
        "away_score": round(away["score"], 3),
        "weak_team_score": round(weak, 3),
        "average_team_score": round(average, 3),
        "current_pair_score": round(current_pair, 3),
        "history_pair_score": round(history_pair, 3),
        "history_name_gain": round(
            history_name_gain,
            3,
        ),
        "time_score": round(time_score, 3),
        "competition_name_score": round(
            competition_score,
            3,
        ),
        "competition_structure_compatible": bool(
            competition_structure
        ),
        "country_compatible": country,
        "score": round(
            max(0.0, min(100.0, score)),
            3,
        ),
        "home_evidence": home,
        "away_evidence": away,
    }


def _candidate(
    event,
    fixture,
    competitor_names,
    event_history,
):
    direct = _orientation_candidate(
        event,
        fixture,
        competitor_names,
        "DIRECT",
        event_history,
    )

    swapped = _orientation_candidate(
        event,
        fixture,
        competitor_names,
        "SWAPPED",
        event_history,
    )

    candidates = [
        row
        for row in (direct, swapped)
        if row is not None
    ]

    if not candidates:
        return None

    candidates.sort(
        key=lambda row: (
            -row["score"],
            -row["weak_team_score"],
            -row["average_team_score"],
            abs(
                row["kickoff_delta_seconds"]
                or 0
            ),
            row["orientation"],
        )
    )

    best = candidates[0]
    second = (
        candidates[1]
        if len(candidates) > 1
        else None
    )

    orientation_margin = (
        best["score"] - second["score"]
        if second is not None
        else None
    )

    orientation_ambiguous = bool(
        second is not None
        and best["weak_team_score"] >= 75.0
        and second["weak_team_score"] >= 75.0
        and orientation_margin is not None
        and orientation_margin < 5.0
    )

    best = dict(best)
    best["orientation_margin"] = (
        round(orientation_margin, 3)
        if orientation_margin is not None
        else None
    )
    best["orientation_ambiguous"] = orientation_ambiguous

    return best


def _classification(
    score: float,
    margin: float | None,
    orientation_ambiguous: bool,
) -> str:
    if orientation_ambiguous:
        return "REVIEW_ORIENTATION"

    if score >= 85.0 and (
        margin is None or margin >= 8.0
    ):
        return "STRONG"

    if score >= 75.0 and (
        margin is None or margin >= 5.0
    ):
        return "LIKELY"

    if score >= 65.0:
        return "REVIEW"

    return "WEAK"


class Command(BaseCommand):
    help = (
        "BETON Identity v1.2 Pass 2F global one-to-one "
        "shadow identity audit"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--history-root",
            default=str(HISTORY_ROOT),
        )
        parser.add_argument(
            "--output-dir",
            default=str(OUTPUT_DIR),
        )

    def handle(self, *args, **options):
        history_root = Path(
            options["history_root"]
        )
        output_dir = Path(
            options["output_dir"]
        )

        snapshots = discover_snapshots(
            history_root
        )

        if not snapshots:
            raise CommandError(
                "No BETON snapshots discovered."
            )

        valid = []

        for snapshot in snapshots:
            context = load_snapshot_api_context(
                snapshot
            )

            if (
                context.status
                == ApiContextStatus.AVAILABLE_VALID
            ):
                valid.append(
                    (snapshot, context)
                )

        if not valid:
            raise CommandError(
                "No AVAILABLE_VALID API context found."
            )

        late, context = max(
            valid,
            key=lambda item: item[0].captured_at,
        )

        events = _events(late)
        fixtures = fixtures_from_api_context(
            context
        )

        if len(events) != EXPECTED_BETON_EVENTS:
            raise CommandError(
                f"expected {EXPECTED_BETON_EVENTS} BETON events, "
                f"got {len(events)}"
            )

        if len(fixtures) != EXPECTED_API_FIXTURES:
            raise CommandError(
                f"expected {EXPECTED_API_FIXTURES} API fixtures, "
                f"got {len(fixtures)}"
            )

        # --------------------------------------------------------
        # Frozen trusted foundation
        # --------------------------------------------------------

        trusted = _trusted_mappings(
            events,
            fixtures,
        )

        if len(trusted) != EXPECTED_TRUSTED:
            raise CommandError(
                f"expected {EXPECTED_TRUSTED} trusted mappings, "
                f"got {len(trusted)}"
            )

        # --------------------------------------------------------
        # V1.2 control only.
        #
        # CanonicalFixtureResolver is READ-ONLY here. We do not
        # modify it and we do not use its scoring in Pass 2F.
        # --------------------------------------------------------

        control_results = (
            CanonicalFixtureResolver().resolve_all(
                events,
                fixtures,
            )
        )

        control = {}

        for row in control_results:
            if row.status.value != "MATCHED":
                continue

            event_id = str(
                row.source_event_id
            )

            if event_id in trusted:
                # Frozen regression assertion:
                # if canonical still matches a trusted event,
                # it must not change its old target.
                if (
                    row.canonical_fixture_id
                    != trusted[event_id]
                ):
                    raise CommandError(
                        "Trusted target changed unexpectedly: "
                        f"{event_id}: "
                        f"{trusted[event_id]} -> "
                        f"{row.canonical_fixture_id}"
                    )
                continue

            control[event_id] = str(
                row.canonical_fixture_id
            )

        if len(control) != EXPECTED_CONTROL:
            raise CommandError(
                f"expected {EXPECTED_CONTROL} control mappings, "
                f"got {len(control)}"
            )

        trusted_fixture_ids = set(
            trusted.values()
        )

        control_fixture_ids = set(
            control.values()
        )

        overlap = (
            trusted_fixture_ids
            & control_fixture_ids
        )

        if overlap:
            raise CommandError(
                "Trusted/control fixture collision: "
                + ", ".join(sorted(overlap))
            )

        reserved = dict(trusted)
        reserved.update(control)

        if len(reserved) != 86:
            raise CommandError(
                f"expected 86 reserved mappings, "
                f"got {len(reserved)}"
            )

        unresolved = [
            event
            for event in events
            if _event_id(event) not in reserved
        ]

        if len(unresolved) != EXPECTED_UNRESOLVED:
            raise CommandError(
                f"expected {EXPECTED_UNRESOLVED} unresolved events, "
                f"got {len(unresolved)}"
            )

        available_fixtures = [
            fixture
            for fixture in fixtures
            if _fixture_id(fixture)
            not in set(reserved.values())
        ]

        if (
            len(available_fixtures)
            != EXPECTED_AVAILABLE_FIXTURES
        ):
            raise CommandError(
                f"expected {EXPECTED_AVAILABLE_FIXTURES} "
                f"available API fixtures, "
                f"got {len(available_fixtures)}"
            )

        # --------------------------------------------------------
        # Longitudinal evidence
        # --------------------------------------------------------

        (
            events_by_history_id,
            competitor_names,
            _,
        ) = _build_longitudinal_index(
            snapshots
        )

        # --------------------------------------------------------
        # Candidate matrix
        # --------------------------------------------------------

        candidate_rows = {}

        for event in unresolved:
            event_id = _event_id(event)
            history = events_by_history_id.get(
                event_id,
                [],
            )

            rows = []

            for fixture in available_fixtures:
                row = _candidate(
                    event,
                    fixture,
                    competitor_names,
                    history,
                )

                if row is None:
                    continue

                rows.append(row)

            rows.sort(
                key=lambda row: (
                    -row["score"],
                    -row["weak_team_score"],
                    -row["average_team_score"],
                )
            )

            candidate_rows[event_id] = rows

        # --------------------------------------------------------
        # Global one-to-one assignment.
        #
        # Add one dummy column per unresolved event.
        # Dummy score = 0, so weak positive edges can win while
        # the solver is still allowed to leave events unmatched.
        # --------------------------------------------------------

        n_events = len(unresolved)
        n_fixtures = len(
            available_fixtures
        )

        dummy_count = n_events

        cost = np.full(
            (
                n_events,
                n_fixtures + dummy_count,
            ),
            1_000_000.0,
            dtype=float,
        )

        fixture_index = {
            _fixture_id(fixture): index
            for index, fixture
            in enumerate(available_fixtures)
        }

        for row_index, event in enumerate(
            unresolved
        ):
            event_id = _event_id(event)

            for candidate in candidate_rows[
                event_id
            ]:
                if (
                    candidate["score"]
                    < MIN_EDGE_SCORE
                ):
                    continue

                column = fixture_index[
                    candidate["api_fixture_id"]
                ]

                cost[
                    row_index,
                    column,
                ] = -candidate["score"]

            # Dummy assignments.
            cost[
                row_index,
                n_fixtures + row_index,
            ] = 0.0

        row_ind, col_ind = (
            linear_sum_assignment(cost)
        )

        assignments = {}

        for row_index, column in zip(
            row_ind,
            col_ind,
        ):
            event = unresolved[row_index]
            event_id = _event_id(event)

            if column >= n_fixtures:
                assignments[event_id] = {
                    "status": "UNMATCHED",
                }
                continue

            fixture = available_fixtures[
                column
            ]

            assigned_id = _fixture_id(
                fixture
            )

            candidate_map = {
                row["api_fixture_id"]: row
                for row in candidate_rows[
                    event_id
                ]
            }

            assigned = candidate_map.get(
                assigned_id
            )

            if assigned is None:
                assignments[event_id] = {
                    "status": "UNMATCHED",
                    "reason": "INVALID_ASSIGNMENT_EDGE",
                }
                continue

            ordered = candidate_rows[
                event_id
            ]

            runner_up = (
                ordered[1]
                if ordered
                and ordered[0][
                    "api_fixture_id"
                ] == assigned_id
                and len(ordered) > 1
                else (
                    ordered[0]
                    if ordered
                    and ordered[0][
                        "api_fixture_id"
                    ] != assigned_id
                    else None
                )
            )

            local_best = (
                ordered[0]
                if ordered
                else None
            )

            margin = (
                assigned["score"]
                - runner_up["score"]
                if runner_up is not None
                else None
            )

            classification = _classification(
                assigned["score"],
                margin,
                assigned[
                    "orientation_ambiguous"
                ],
            )

            assignments[event_id] = {
                "status": "ASSIGNED_SHADOW",
                "classification": classification,
                "api_fixture_id": assigned_id,
                "api_match_id": assigned[
                    "api_match_id"
                ],
                "api_home": assigned[
                    "api_home"
                ],
                "api_away": assigned[
                    "api_away"
                ],
                "orientation": assigned[
                    "orientation"
                ],
                "score": assigned["score"],
                "weak_team_score": assigned[
                    "weak_team_score"
                ],
                "average_team_score": assigned[
                    "average_team_score"
                ],
                "effective_time_delta_seconds": assigned[
                    "effective_time_delta_seconds"
                ],
                "history_best_delta_seconds": assigned[
                    "history_best_delta_seconds"
                ],
                "competition_name_score": assigned[
                    "competition_name_score"
                ],
                "competition_structure_compatible": assigned[
                    "competition_structure_compatible"
                ],
                "country_compatible": assigned[
                    "country_compatible"
                ],
                "history_name_gain": assigned[
                    "history_name_gain"
                ],
                "orientation_ambiguous": assigned[
                    "orientation_ambiguous"
                ],
                "assignment_margin": (
                    round(margin, 3)
                    if margin is not None
                    else None
                ),
                "local_best_fixture_id": (
                    local_best[
                        "api_fixture_id"
                    ]
                    if local_best
                    else None
                ),
                "local_best_score": (
                    local_best["score"]
                    if local_best
                    else None
                ),
                "global_displacement": bool(
                    local_best
                    and local_best[
                        "api_fixture_id"
                    ]
                    != assigned_id
                ),
                "assigned_evidence": assigned,
                "top_candidates": ordered[
                    :5
                ],
            }

        # --------------------------------------------------------
        # Fixture usage / contention
        # --------------------------------------------------------

        fixture_usage = Counter(
            row["api_fixture_id"]
            for row in assignments.values()
            if row.get("status")
            == "ASSIGNED_SHADOW"
        )

        unused_fixtures = [
            _fixture_id(fixture)
            for fixture in available_fixtures
            if fixture_usage[
                _fixture_id(fixture)
            ] == 0
        ]

        counts = Counter(
            row.get("classification")
            for row in assignments.values()
            if row.get("classification")
        )

        summary = {
            "target_date": TARGET_DATE,
            "mode": "STRICTLY_OFFLINE",
            "database_writes": 0,
            "mappings_promoted": 0,
            "beton_events": len(events),
            "api_fixtures": len(fixtures),
            "trusted_mappings": len(trusted),
            "control_mappings": len(control),
            "reserved_mappings": len(reserved),
            "unresolved_events": len(unresolved),
            "available_api_fixtures": len(
                available_fixtures
            ),
            "candidate_edges": sum(
                1
                for rows in candidate_rows.values()
                for row in rows
                if row["score"] >= MIN_EDGE_SCORE
            ),
            "shadow_assigned": sum(
                1
                for row in assignments.values()
                if row.get("status")
                == "ASSIGNED_SHADOW"
            ),
            "shadow_unmatched": sum(
                1
                for row in assignments.values()
                if row.get("status")
                == "UNMATCHED"
            ),
            "classification_counts": dict(
                sorted(counts.items())
            ),
            "global_displacements": sum(
                1
                for row in assignments.values()
                if row.get(
                    "global_displacement"
                )
            ),
            "unused_available_fixtures": len(
                unused_fixtures
            ),
            "assignment_solver": (
                "scipy.optimize.linear_sum_assignment"
            ),
        }

        report = {
            "schema_version": "beton_identity_v1_2_pass2f",
            "summary": summary,
            "frozen_input": {
                "target_date": TARGET_DATE,
                "beton_events": len(events),
                "api_fixtures": len(fixtures),
                "trusted": trusted,
                "control": control,
                "reserved": reserved,
                "unresolved_event_ids": [
                    _event_id(event)
                    for event in unresolved
                ],
                "available_fixture_ids": [
                    _fixture_id(fixture)
                    for fixture
                    in available_fixtures
                ],
            },
            "assignments": assignments,
            "candidate_rows": candidate_rows,
            "unused_available_fixtures": unused_fixtures,
        }

        json_path = (
            output_dir
            / f"pass2f_global_"
            f"{TARGET_DATE}.json"
        )

        txt_path = (
            output_dir
            / f"pass2f_global_"
            f"{TARGET_DATE}.txt"
        )

        _dump(
            json_path,
            report,
        )

        lines = []

        lines.append(
            "=" * 100
        )
        lines.append(
            "BETON IDENTITY v1.2 — PASS 2F"
        )
        lines.append(
            "GLOBAL ONE-TO-ONE SHADOW AUDIT"
        )
        lines.append(
            "=" * 100
        )
        lines.append(
            f"Target date:             {TARGET_DATE}"
        )
        lines.append(
            f"BETON events:            {len(events)}"
        )
        lines.append(
            f"API fixtures:            {len(fixtures)}"
        )
        lines.append(
            f"Trusted:                 {len(trusted)}"
        )
        lines.append(
            f"V1.2 control:            {len(control)}"
        )
        lines.append(
            f"Reserved fixtures:       {len(reserved)}"
        )
        lines.append(
            f"Unresolved:               {len(unresolved)}"
        )
        lines.append(
            f"Available fixtures:       "
            f"{len(available_fixtures)}"
        )
        lines.append("")
        lines.append(
            "CLASSIFICATION"
        )
        lines.append(
            "-" * 100
        )

        for key, value in sorted(
            counts.items()
        ):
            lines.append(
                f"{key:<24} {value:>4}"
            )

        lines.append("")
        lines.append(
            "GLOBAL METRICS"
        )
        lines.append(
            "-" * 100
        )

        for key in (
            "candidate_edges",
            "shadow_assigned",
            "shadow_unmatched",
            "global_displacements",
            "unused_available_fixtures",
        ):
            lines.append(
                f"{key:<28} "
                f"{summary[key]}"
            )

        lines.append("")
        lines.append(
            "SHADOW ASSIGNMENTS"
        )
        lines.append(
            "-" * 100
        )

        ordered_assignments = sorted(
            assignments.items(),
            key=lambda item: (
                item[1].get(
                    "status"
                ) != "ASSIGNED_SHADOW",
                -float(
                    item[1].get(
                        "score",
                        0.0,
                    )
                ),
            ),
        )

        for event_id, row in (
            ordered_assignments[:40]
        ):
            if row.get("status") != "ASSIGNED_SHADOW":
                continue

            event = next(
                event
                for event in unresolved
                if _event_id(event)
                == event_id
            )

            lines.append(
                f"{event_id} | "
                f"{event.home_name} — "
                f"{event.away_name}"
            )

            lines.append(
                f"    -> "
                f"{row['api_fixture_id']} | "
                f"{row['api_home']} — "
                f"{row['api_away']}"
            )

            lines.append(
                f"    class={row['classification']} "
                f"score={row['score']:.2f} "
                f"margin={row['assignment_margin']} "
                f"orientation={row['orientation']}"
            )

            lines.append(
                f"    time="
                f"{row['effective_time_delta_seconds']}s "
                f"history="
                f"{row['history_best_delta_seconds']}s "
                f"country="
                f"{row['country_compatible']} "
                f"comp_struct="
                f"{row['competition_structure_compatible']}"
            )

            if row["global_displacement"]:
                lines.append(
                    f"    GLOBAL_DISPLACEMENT: "
                    f"local_best="
                    f"{row['local_best_fixture_id']} "
                    f"score="
                    f"{row['local_best_score']}"
                )

        lines.append("")
        lines.append(
            "REPORT:"
            f" {json_path}"
        )
        lines.append(
            "NO DATABASE WRITES"
        )
        lines.append(
            "NO MAPPINGS PROMOTED"
        )

        txt_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        txt_path.write_text(
            "\n".join(lines)
            + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            "\n".join(lines)
        )
