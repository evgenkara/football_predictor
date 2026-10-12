"""
BETON Identity v1.2 — Pass B3 threshold sweep.

Forensic / shadow-only calibration over the frozen Pass 2F artifact.

This command does NOT:
- call or modify the production resolver;
- write database state;
- promote mappings.

It sweeps:
- temporal window;
- weakest-team score threshold;
- average-team score threshold.

The Pass 2F artifact already contains candidate edges generated with a
6-hour temporal universe, so B3 reuses those frozen edges. This makes the
sweep deterministic and prevents a hidden change in the identity engine.

Important scientific limitation:
Pass 2F candidate rows contain unresolved events only. Trusted mappings are
reserved by construction and are not re-scored by B3. The report states this
explicitly rather than pretending that trusted-pair recall was revalidated.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np
from django.core.management.base import BaseCommand, CommandError
from scipy.optimize import linear_sum_assignment


DEFAULT_INPUT = Path(
    "artifacts/odds_beton_identity_v1_2/pass2f/"
    "pass2f_global_2026-10-01.json"
)
DEFAULT_OUTPUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/passB3_threshold_sweep"
)

TEMPORAL_WINDOWS_MIN = (0, 30, 60, 90, 120, 180, 240, 360)
WEAKEST_THRESHOLDS = (55.0, 60.0, 65.0, 67.5, 70.0, 72.5, 75.0, 77.5, 80.0)
AVERAGE_THRESHOLDS = (70.0, 75.0, 78.0, 80.0, 82.0, 85.0, 88.0, 90.0)

# B3 studies the team/time gates. There is deliberately no additional
# score floor here; otherwise the team thresholds would be confounded with
# a second hidden filter.
ASSIGNMENT_MIN_SCORE = 0.0


def load_report(path: Path) -> dict:
    if not path.exists():
        raise CommandError(f"missing Pass 2F artifact: {path}")

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise CommandError(f"invalid JSON: {path}: {exc}") from exc

    if payload.get("schema_version") != "beton_identity_v1_2_pass2f":
        raise CommandError(
            "unexpected Pass 2F schema: "
            f"{payload.get('schema_version')!r}"
        )

    return payload


def _float(row: dict, key: str) -> float | None:
    value = row.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _time_seconds(row: dict) -> float | None:
    # Pass 2F uses the offset-adjusted kickoff delta as temporal evidence.
    # Support the actual/legacy field names without changing the frozen data.
    for key in (
        "adjusted_delta_seconds",
        "adjusted_delta",
        "effective_time_delta_seconds",
        "time_delta_seconds",
        "kickoff_delta_seconds",
        "raw_delta_seconds",
        "raw_delta",
        "history_best_delta_seconds",
        "history_best_delta",
        "time_seconds",
    ):
        value = _float(row, key)
        if value is not None:
            return abs(value)
    return None


def _classify(score: float, margin: float | None) -> str:
    if score >= 85.0 and (margin is None or margin >= 8.0):
        return "STRONG"
    if score >= 75.0 and (margin is None or margin >= 5.0):
        return "LIKELY"
    if score >= 65.0:
        return "REVIEW"
    return "WEAK"


def _edge_rows(
    report: dict,
) -> tuple[dict[str, list[dict]], dict[str, dict], list[str]]:
    """Normalize the real Pass 2F JSON shape.

    Pass 2F stores candidate_rows as a dict keyed by BETON event id.
    Each value is an event container with a `candidates` list.
    """
    containers = report.get("candidate_rows")
    if not isinstance(containers, dict):
        raise CommandError(
            "Pass 2F artifact schema mismatch: "
            "`candidate_rows` must be a dict keyed by BETON event id"
        )

    by_event: dict[str, list[dict]] = {}
    outer_by_event: dict[str, dict] = {}

    for event_id, container in containers.items():
        event_id = str(event_id)

        if isinstance(container, dict):
            rows = container.get("candidates") or []
            outer = container
        elif isinstance(container, list):
            # Compatibility with an older diagnostic shape.
            rows = container
            outer = {}
        else:
            continue

        by_event[event_id] = [
            dict(row)
            for row in rows
            if isinstance(row, dict)
        ]
        outer_by_event[event_id] = dict(outer)

    unresolved = [
        str(event_id)
        for event_id in report.get("frozen_input", {}).get(
            "unresolved_event_ids", []
        )
    ]

    if not unresolved:
        unresolved = sorted(by_event)

    return by_event, outer_by_event, unresolved


def _eligible(
    row: dict,
    *,
    temporal_minutes: int,
    weakest: float,
    average: float,
) -> bool:
    seconds = _time_seconds(row)
    weak = _float(row, "weak_team_score")
    avg = _float(row, "average_team_score")
    score = _float(row, "score")

    if seconds is None or weak is None or avg is None or score is None:
        return False

    if seconds > temporal_minutes * 60:
        return False

    if weak < weakest or avg < average:
        return False

    if score < ASSIGNMENT_MIN_SCORE:
        return False

    if row.get("orientation_ambiguous"):
        return False

    return True


def _run_assignment(
    *,
    by_event: dict[str, list[dict]],
    outer_by_event: dict[str, dict],
    unresolved: list[str],
    temporal_minutes: int,
    weakest: float,
    average: float,
) -> dict:
    events = [event_id for event_id in unresolved if event_id in by_event]

    eligible_rows: dict[str, list[dict]] = {}
    fixture_ids: list[str] = []
    fixture_index: dict[str, int] = {}

    for event_id in events:
        selected = []
        for row in by_event[event_id]:
            if not _eligible(
                row,
                temporal_minutes=temporal_minutes,
                weakest=weakest,
                average=average,
            ):
                continue

            fixture_id = str(row.get("api_fixture_id") or "")
            if not fixture_id:
                continue

            if fixture_id not in fixture_index:
                fixture_index[fixture_id] = len(fixture_ids)
                fixture_ids.append(fixture_id)

            selected.append(row)

        eligible_rows[event_id] = selected

    n_events = len(events)
    n_fixtures = len(fixture_ids)

    if n_events == 0:
        return {
            "candidate_edges": 0,
            "eligible_events": 0,
            "assigned": 0,
            "unmatched": 0,
            "class_counts": {},
            "orientation_counts": {},
            "collision_fixtures": 0,
            "low_margin_assigned": 0,
            "assignments": [],
        }

    # Dummy columns let the optimizer leave an event unmatched.
    cost = np.full(
        (n_events, n_fixtures + n_events),
        0.0,
        dtype=float,
    )
    cost[:, :n_fixtures] = 1_000_000.0

    for i, event_id in enumerate(events):
        for row in eligible_rows[event_id]:
            j = fixture_index[str(row["api_fixture_id"])]
            cost[i, j] = -float(row["score"])

    row_ind, col_ind = linear_sum_assignment(cost)

    assignments: list[dict] = []

    for i, col in zip(row_ind, col_ind):
        if col >= n_fixtures:
            continue

        event_id = events[i]
        fixture_id = fixture_ids[col]

        chosen = next(
            (
                row
                for row in eligible_rows[event_id]
                if str(row["api_fixture_id"]) == fixture_id
            ),
            None,
        )
        if chosen is None:
            continue

        # Recompute the margin after this B3 filter, rather than reusing
        # Pass 2F's pre-filter margin.
        local_scores = sorted(
            (
                float(candidate["score"])
                for candidate in eligible_rows[event_id]
                if _float(candidate, "score") is not None
            ),
            reverse=True,
        )
        margin = (
            local_scores[0] - local_scores[1]
            if len(local_scores) >= 2
            else None
        )

        assignments.append(
            {
                "beton_event_id": event_id,
                "api_fixture_id": fixture_id,
                "score": round(float(chosen["score"]), 3),
                "weak_team_score": round(float(chosen["weak_team_score"]), 3),
                "average_team_score": round(float(chosen["average_team_score"]), 3),
                "time_seconds": round(_time_seconds(chosen) or 0.0, 3),
                "orientation": chosen.get("orientation"),
                "classification": _classify(
                    float(chosen["score"]),
                    margin,
                ),
                "margin": margin,
                "country_compatible": chosen.get("country_compatible"),
                "competition_structure_compatible": chosen.get(
                    "competition_structure_compatible"
                ),
            }
        )

    fixture_claims: Counter[str] = Counter()
    for rows in eligible_rows.values():
        for row in rows:
            fixture_claims[str(row["api_fixture_id"])] += 1

    collision_fixtures = sum(
        1 for count in fixture_claims.values() if count > 1
    )

    class_counts = Counter(
        row["classification"] for row in assignments
    )
    orientation_counts = Counter(
        row["orientation"] for row in assignments
    )

    low_margin = sum(
        1
        for row in assignments
        if row["margin"] is not None and float(row["margin"]) < 8.0
    )

    return {
        "candidate_edges": sum(
            len(rows) for rows in eligible_rows.values()
        ),
        "eligible_events": sum(
            1 for rows in eligible_rows.values() if rows
        ),
        "assigned": len(assignments),
        "unmatched": n_events - len(assignments),
        "class_counts": dict(sorted(class_counts.items())),
        "orientation_counts": dict(sorted(orientation_counts.items())),
        "collision_fixtures": collision_fixtures,
        "low_margin_assigned": low_margin,
        "assignments": sorted(
            assignments,
            key=lambda row: (-row["score"], row["beton_event_id"]),
        ),
    }


class Command(BaseCommand):
    help = (
        "BETON Identity v1.2 Pass B3 fuzzy x temporal "
        "threshold sweep (shadow-only)"
    )

    def add_arguments(self, parser):
        parser.add_argument("--input", default=str(DEFAULT_INPUT))
        parser.add_argument(
            "--output-dir",
            default=str(DEFAULT_OUTPUT_DIR),
        )
        parser.add_argument("--top", type=int, default=20)

    def handle(self, *args, **options):
        input_path = Path(options["input"])
        output_dir = Path(options["output_dir"])
        top = max(1, int(options["top"]))

        report = load_report(input_path)
        by_event, outer_by_event, unresolved = _edge_rows(report)

        # Hard provenance guard: only fixtures already present in Pass 2F's
        # frozen available universe may participate in B3.
        frozen_available = {
            str(value)
            for value in report.get("frozen_input", {}).get(
                "available_fixture_ids", []
            )
        }
        if frozen_available:
            by_event = {
                event_id: [
                    row
                    for row in rows
                    if str(row.get("api_fixture_id") or "")
                    in frozen_available
                ]
                for event_id, rows in by_event.items()
            }

        summary_rows = []
        detailed_runs = []

        for temporal in TEMPORAL_WINDOWS_MIN:
            for weakest in WEAKEST_THRESHOLDS:
                for average in AVERAGE_THRESHOLDS:
                    result = _run_assignment(
                        by_event=by_event,
                        outer_by_event=outer_by_event,
                        unresolved=unresolved,
                        temporal_minutes=temporal,
                        weakest=weakest,
                        average=average,
                    )

                    summary_rows.append(
                        {
                            "temporal_minutes": temporal,
                            "weakest_threshold": weakest,
                            "average_threshold": average,
                            "candidate_edges": result["candidate_edges"],
                            "eligible_events": result["eligible_events"],
                            "assigned": result["assigned"],
                            "unmatched": result["unmatched"],
                            "strong": result["class_counts"].get(
                                "STRONG", 0
                            ),
                            "likely": result["class_counts"].get(
                                "LIKELY", 0
                            ),
                            "review": result["class_counts"].get(
                                "REVIEW", 0
                            ),
                            "weak": result["class_counts"].get(
                                "WEAK", 0
                            ),
                            "swapped": result["orientation_counts"].get(
                                "SWAPPED", 0
                            ),
                            "direct": result["orientation_counts"].get(
                                "DIRECT", 0
                            ),
                            "collision_fixtures": result[
                                "collision_fixtures"
                            ],
                            "low_margin_assigned": result[
                                "low_margin_assigned"
                            ],
                        }
                    )

                    detailed_runs.append(
                        {
                            "temporal_minutes": temporal,
                            "weakest_threshold": weakest,
                            "average_threshold": average,
                            "assignments": result["assignments"],
                        }
                    )

        # This is a diagnostic ordering, NOT an automatic scientific winner.
        # It surfaces configurations with more high-confidence recoveries,
        # then fewer collisions/low-margin assignments, then more coverage.
        ranked = sorted(
            summary_rows,
            key=lambda row: (
                -row["strong"],
                -row["likely"],
                -row["review"],
                row["collision_fixtures"],
                row["low_margin_assigned"],
                -row["assigned"],
                row["temporal_minutes"],
                row["weakest_threshold"],
                row["average_threshold"],
            ),
        )

        top_configs = ranked[:50]

        # Per temporal window: retain the diagnostic frontier rather than
        # collapsing everything into one arbitrary global winner.
        temporal_frontier = []
        for temporal in TEMPORAL_WINDOWS_MIN:
            candidates = [
                row
                for row in summary_rows
                if row["temporal_minutes"] == temporal
            ]
            best = sorted(
                candidates,
                key=lambda row: (
                    -row["strong"],
                    -row["likely"],
                    -row["review"],
                    row["collision_fixtures"],
                    row["low_margin_assigned"],
                    -row["assigned"],
                ),
            )[0]
            temporal_frontier.append(best)

        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = (
            output_dir
            / "passB3_threshold_sweep_2026-10-01.json"
        )

        payload = {
            "schema_version": "beton_identity_v1_2_passB3_threshold_sweep",
            "mode": "SHADOW_ONLY",
            "no_database_writes": True,
            "no_production_changes": True,
            "input_artifact": str(input_path),
            "scientific_note": (
                "Pass 2F candidate rows contain unresolved events only. "
                "Trusted mappings remain reserved by construction and are "
                "not re-scored by B3."
            ),
            "grid": {
                "temporal_windows_minutes": list(
                    TEMPORAL_WINDOWS_MIN
                ),
                "weakest_thresholds": list(
                    WEAKEST_THRESHOLDS
                ),
                "average_thresholds": list(
                    AVERAGE_THRESHOLDS
                ),
            },
            "summary": {
                "unresolved_events": len(unresolved),
                "candidate_events_in_artifact": len(by_event),
                "frozen_available_fixture_ids": len(frozen_available),
                "configurations": len(summary_rows),
            },
            "diagnostic_top_configurations": top_configs,
            "temporal_frontier": temporal_frontier,
            "all_configurations": summary_rows,
            "detailed_runs": detailed_runs,
        }

        json_path.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )

        print("=" * 110)
        print(
            "BETON IDENTITY v1.2 — PASS B3 "
            "FUZZY × TEMPORAL THRESHOLD SWEEP"
        )
        print("=" * 110)
        print("MODE: SHADOW ONLY")
        print("NO DATABASE WRITES")
        print("NO PRODUCTION CHANGES")
        print()
        print(f"Input:              {input_path}")
        print(f"Unresolved events:  {len(unresolved)}")
        print(f"Candidate events:   {len(by_event)}")
        print(f"Frozen fixtures:    {len(frozen_available)}")
        print(f"Configurations:     {len(summary_rows)}")
        print()
        print("-" * 110)
        print("DIAGNOSTIC TOP CONFIGURATIONS")
        print("-" * 110)
        print(
            "WINDOW  WEAK  AVG   ASSIGN  STRONG  LIKELY  "
            "REVIEW  WEAK  SWAP  COLL  LOWM"
        )

        for row in top_configs[:top]:
            print(
                f"{row['temporal_minutes']:>5}m "
                f"{row['weakest_threshold']:>5.1f} "
                f"{row['average_threshold']:>5.1f} "
                f"{row['assigned']:>7} "
                f"{row['strong']:>6} "
                f"{row['likely']:>6} "
                f"{row['review']:>6} "
                f"{row['weak']:>5} "
                f"{row['swapped']:>5} "
                f"{row['collision_fixtures']:>4} "
                f"{row['low_margin_assigned']:>4}"
            )

        print()
        print("-" * 110)
        print("TEMPORAL FRONTIER")
        print("-" * 110)

        for row in temporal_frontier:
            print(
                f"{row['temporal_minutes']:>5}m -> "
                f"assign={row['assigned']:>3} "
                f"S={row['strong']:>2} "
                f"L={row['likely']:>2} "
                f"R={row['review']:>2} "
                f"W={row['weak']:>2} "
                f"swap={row['swapped']:>2} "
                f"coll={row['collision_fixtures']:>2} "
                f"lowm={row['low_margin_assigned']:>2} "
                f"weak>={row['weakest_threshold']:.1f} "
                f"avg>={row['average_threshold']:.1f}"
            )

        print()
        print(f"REPORT: {json_path}")
        print("NO DATABASE WRITES")
        print("NO PRODUCTION CHANGES")
