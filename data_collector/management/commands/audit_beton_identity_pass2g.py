from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from django.core.management.base import BaseCommand, CommandError
from scipy.optimize import linear_sum_assignment


DEFAULT_INPUT = Path(
    "artifacts/odds_beton_identity_v1_2/pass2f/"
    "pass2f_global_2026-10-01.json"
)

OUTPUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/pass2g"
)

TARGET_DATE = "2026-10-01"

# ---------------------------------------------------------------------
# Canonical identity gates.
#
# These are identity gates, NOT a new scoring model.
# ---------------------------------------------------------------------

MIN_WEAKEST_TEAM_SCORE = 68.0
MIN_AVERAGE_TEAM_SCORE = 78.0
MIN_FIXTURE_MARGIN = 8.0
MIN_ORIENTATION_MARGIN = 8.0

# Existing Pass 2F diagnostic thresholds.
DIAG_STRONG = 85.0
DIAG_LIKELY = 75.0
DIAG_REVIEW = 65.0

HUGE_COST = 1_000_000.0


def _event_id(value) -> str:
    return str(value)


def _fixture_id(row) -> str:
    return str(row["api_fixture_id"])


def _diagnostic_class(row) -> str:
    score = float(row.get("score", 0.0))
    orientation_ambiguous = bool(
        row.get("orientation_ambiguous", False)
    )
    orientation_margin = row.get("orientation_margin")

    if orientation_ambiguous:
        return "REVIEW_ORIENTATION"

    if (
        score >= DIAG_STRONG
        and (
            orientation_margin is None
            or float(orientation_margin) >= 8.0
        )
    ):
        return "STRONG"

    if (
        score >= DIAG_LIKELY
        and (
            orientation_margin is None
            or float(orientation_margin) >= 5.0
        )
    ):
        return "LIKELY"

    if score >= DIAG_REVIEW:
        return "REVIEW"

    return "WEAK"


def _identity_gate(row) -> tuple[bool, list[str]]:
    reasons = []

    if row.get("competition_structure_compatible") is not True:
        reasons.append("competition_structure_incompatible")

    weak_team = float(row.get("weak_team_score", 0.0))
    average_team = float(row.get("average_team_score", 0.0))

    if weak_team < MIN_WEAKEST_TEAM_SCORE:
        reasons.append(
            f"weak_team_score<{MIN_WEAKEST_TEAM_SCORE}"
        )

    if average_team < MIN_AVERAGE_TEAM_SCORE:
        reasons.append(
            f"average_team_score<{MIN_AVERAGE_TEAM_SCORE}"
        )

    orientation_margin = row.get("orientation_margin")

    if orientation_margin is None:
        reasons.append("missing_orientation_margin")
    elif float(orientation_margin) < MIN_ORIENTATION_MARGIN:
        reasons.append(
            f"orientation_margin<{MIN_ORIENTATION_MARGIN}"
        )

    if row.get("orientation_ambiguous"):
        reasons.append("orientation_ambiguous")

    return len(reasons) == 0, reasons


def _fixture_margin(rows: list[dict]) -> tuple[float, str | None]:
    """
    Fixture-level margin:
    best credible candidate score minus runner-up credible candidate.

    The margin is calculated only among candidates that already passed
    the identity gate. This prevents a completely unrelated low-quality
    edge from artificially becoming a 'credible runner-up'.
    """
    if not rows:
        return 0.0, None

    ordered = sorted(
        rows,
        key=lambda row: (
            -float(row.get("score", 0.0)),
            -float(row.get("weak_team_score", 0.0)),
            -float(row.get("average_team_score", 0.0)),
        ),
    )

    best = ordered[0]
    best_score = float(best.get("score", 0.0))

    if len(ordered) == 1:
        return float("inf"), _fixture_id(best)

    runner_score = float(
        ordered[1].get("score", 0.0)
    )

    return (
        best_score - runner_score,
        _fixture_id(best),
    )


def _identity_class(
    row: dict,
    fixture_margin: float,
    is_local_best: bool,
) -> str:
    """
    Pass 2G routing class.

    Existing Pass 2F diagnostic thresholds are reused.
    Identity gates remain independent.
    """
    diagnostic = _diagnostic_class(row)

    if not is_local_best:
        return "GLOBAL_CONFLICT"

    if fixture_margin < MIN_FIXTURE_MARGIN:
        return "REVIEW_IDENTITY"

    if diagnostic == "STRONG":
        return "SAFE_IDENTITY"

    if diagnostic == "LIKELY":
        return "LIKELY_IDENTITY"

    # A candidate can pass the identity gates while having a weak
    # composite diagnostic score because time/competition evidence is
    # poor. Do not call it a safe identity; keep it shadow-review.
    return "REVIEW_IDENTITY"


class Command(BaseCommand):
    help = (
        "BETON Identity v1.2 Pass 2G — "
        "frozen Pass 2F identity gate + global assignment"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--input",
            default=str(DEFAULT_INPUT),
        )
        parser.add_argument(
            "--output-dir",
            default=str(OUTPUT_DIR),
        )
        parser.add_argument(
            "--top",
            type=int,
            default=30,
        )

    def handle(self, *args, **options):
        input_path = Path(options["input"])
        output_dir = Path(options["output_dir"])
        top = int(options["top"])

        if not input_path.exists():
            raise CommandError(
                f"missing Pass 2F artifact: {input_path}"
            )

        data = json.loads(
            input_path.read_text(encoding="utf-8")
        )

        if data.get("schema_version") != (
            "beton_identity_v1_2_pass2f"
        ):
            raise CommandError(
                "unexpected Pass 2F schema_version"
            )

        candidate_rows = data.get("candidate_rows")
        frozen_input = data.get("frozen_input")

        if not isinstance(candidate_rows, dict):
            raise CommandError(
                "Pass 2F candidate_rows missing or invalid"
            )

        if not isinstance(frozen_input, dict):
            raise CommandError(
                "Pass 2F frozen_input missing or invalid"
            )

        unresolved_ids = [
            str(x)
            for x in frozen_input.get(
                "unresolved_event_ids", []
            )
        ]

        available_fixture_ids = [
            str(x)
            for x in frozen_input.get(
                "available_fixture_ids", []
            )
        ]

        available_fixture_set = set(
            available_fixture_ids
        )

        # -------------------------------------------------------------
        # 1. Gate every Pass 2F edge.
        # -------------------------------------------------------------

        all_edges = []
        rejected_edges = []
        eligible_by_event = defaultdict(list)

        for event_id, rows in candidate_rows.items():
            event_id = str(event_id)

            for row in rows:
                row = dict(row)

                ok, reasons = _identity_gate(row)

                row["pass2g_identity_gate"] = (
                    "PASS" if ok else "FAIL"
                )
                row["pass2g_gate_reasons"] = reasons
                row["pass2g_diagnostic_class"] = (
                    _diagnostic_class(row)
                )

                fixture_id = _fixture_id(row)

                if fixture_id not in available_fixture_set:
                    ok = False
                    row["pass2g_identity_gate"] = "FAIL"
                    row.setdefault(
                        "pass2g_gate_reasons",
                        [],
                    ).append(
                        "fixture_not_in_frozen_available_universe"
                    )

                all_edges.append(
                    (event_id, row)
                )

                if ok:
                    eligible_by_event[
                        event_id
                    ].append(row)
                else:
                    rejected_edges.append(
                        (event_id, row)
                    )

        # -------------------------------------------------------------
        # 2. Fixture-level ambiguity.
        # -------------------------------------------------------------

        event_meta = {}

        for event_id in unresolved_ids:
            rows = eligible_by_event.get(
                event_id, []
            )

            rows.sort(
                key=lambda row: (
                    -float(row.get("score", 0.0)),
                    -float(
                        row.get(
                            "weak_team_score",
                            0.0,
                        )
                    ),
                    -float(
                        row.get(
                            "average_team_score",
                            0.0,
                        )
                    ),
                )
            )

            margin, best_fixture_id = _fixture_margin(
                rows
            )

            for index, row in enumerate(rows):
                row["fixture_margin"] = (
                    None
                    if margin == float("inf")
                    else round(margin, 3)
                )
                row["local_best"] = (
                    index == 0
                )
                row["local_best_fixture_id"] = (
                    best_fixture_id
                )

                row["fixture_margin_pass"] = (
                    margin >= MIN_FIXTURE_MARGIN
                    and index == 0
                )

                row["pass2g_identity_class"] = (
                    _identity_class(
                        row,
                        margin,
                        index == 0,
                    )
                )

            event_meta[event_id] = {
                "credible_candidates": len(rows),
                "fixture_margin": (
                    None
                    if margin == float("inf")
                    else round(margin, 3)
                ),
                "local_best_fixture_id": (
                    best_fixture_id
                ),
                "fixture_margin_pass": (
                    margin >= MIN_FIXTURE_MARGIN
                ),
            }

        # -------------------------------------------------------------
        # 3. Assignment universe.
        #
        # Only local-best candidates with a valid fixture margin enter
        # the global one-to-one assignment.
        # -------------------------------------------------------------

        assignment_edges = []

        for event_id in unresolved_ids:
            rows = eligible_by_event.get(
                event_id, []
            )

            if not rows:
                continue

            best = rows[0]
            margin = event_meta[event_id][
                "fixture_margin"
            ]

            margin_pass = (
                event_meta[event_id][
                    "fixture_margin_pass"
                ]
            )

            if not margin_pass:
                continue

            assignment_edges.append(
                (event_id, best)
            )

        assignment_events = [
            event_id
            for event_id, _ in assignment_edges
        ]

        assignment_fixture_ids = sorted(
            {
                _fixture_id(row)
                for _, row in assignment_edges
            }
        )

        # Use the frozen available universe, not a reconstructed universe.
        assignment_fixture_ids = sorted(
            set(assignment_fixture_ids)
            & available_fixture_set
        )

        fixture_index = {
            fixture_id: index
            for index, fixture_id in enumerate(
                assignment_fixture_ids
            )
        }

        n_events = len(assignment_events)
        n_fixtures = len(
            assignment_fixture_ids
        )

        assignments = {}

        if n_events:
            cost = np.full(
                (
                    n_events,
                    n_fixtures + n_events,
                ),
                HUGE_COST,
                dtype=float,
            )

            edge_lookup = {
                event_id: row
                for event_id, row in assignment_edges
            }

            for row_index, event_id in enumerate(
                assignment_events
            ):
                row = edge_lookup[event_id]
                fixture_id = _fixture_id(row)

                cost[
                    row_index,
                    fixture_index[fixture_id],
                ] = -float(
                    row.get("score", 0.0)
                )

                # One private dummy column per event.
                cost[
                    row_index,
                    n_fixtures + row_index,
                ] = 0.0

            row_ind, col_ind = (
                linear_sum_assignment(cost)
            )

            for row_index, column in zip(
                row_ind,
                col_ind,
            ):
                event_id = assignment_events[
                    row_index
                ]

                if column >= n_fixtures:
                    assignments[event_id] = {
                        "status": "UNMATCHED",
                    }
                    continue

                fixture_id = assignment_fixture_ids[
                    column
                ]

                row = edge_lookup[event_id]

                assignments[event_id] = {
                    "status": "ASSIGNED_SHADOW",
                    "api_fixture_id": fixture_id,
                    "score": float(
                        row.get("score", 0.0)
                    ),
                    "diagnostic_class": row[
                        "pass2g_diagnostic_class"
                    ],
                    "identity_class": row[
                        "pass2g_identity_class"
                    ],
                    "fixture_margin": row[
                        "fixture_margin"
                    ],
                    "orientation": row[
                        "orientation"
                    ],
                    "orientation_margin": row[
                        "orientation_margin"
                    ],
                    "weak_team_score": row[
                        "weak_team_score"
                    ],
                    "average_team_score": row[
                        "average_team_score"
                    ],
                    "time_delta_seconds": row[
                        "effective_time_delta_seconds"
                    ],
                }

        # -------------------------------------------------------------
        # 4. Events that did not enter assignment.
        # -------------------------------------------------------------

        for event_id in unresolved_ids:
            if event_id in assignments:
                continue

            rows = eligible_by_event.get(
                event_id, []
            )

            if not rows:
                assignments[event_id] = {
                    "status": "UNMATCHED",
                    "reason": "NO_IDENTITY_EDGE",
                }
                continue

            margin = event_meta[event_id][
                "fixture_margin"
            ]

            if (
                margin is not None
                and margin < MIN_FIXTURE_MARGIN
            ):
                assignments[event_id] = {
                    "status": "UNMATCHED",
                    "reason": "FIXTURE_AMBIGUITY",
                    "fixture_margin": margin,
                }
            else:
                assignments[event_id] = {
                    "status": "UNMATCHED",
                    "reason": "GLOBAL_ASSIGNMENT",
                }

        # -------------------------------------------------------------
        # 5. Detect global conflicts.
        # -------------------------------------------------------------

        fixture_claims = defaultdict(list)

        for event_id, assignment in assignments.items():
            if assignment.get("status") != (
                "ASSIGNED_SHADOW"
            ):
                continue

            fixture_claims[
                assignment["api_fixture_id"]
            ].append(event_id)

        for fixture_id, event_ids in fixture_claims.items():
            if len(event_ids) <= 1:
                continue

            ordered = sorted(
                event_ids,
                key=lambda event_id: -float(
                    assignments[event_id].get(
                        "score", 0.0
                    )
                ),
            )

            winner = ordered[0]

            for loser in ordered[1:]:
                assignments[loser][
                    "status"
                ] = "UNMATCHED"

                assignments[loser][
                    "reason"
                ] = "GLOBAL_CONFLICT"

        # -------------------------------------------------------------
        # 6. Summary.
        # -------------------------------------------------------------

        identity_counts = Counter()

        for event_id, assignment in assignments.items():
            if assignment.get("status") != (
                "ASSIGNED_SHADOW"
            ):
                continue

            identity_counts[
                assignment["identity_class"]
            ] += 1

        gate_pass = sum(
            1
            for _, row in all_edges
            if row["pass2g_identity_gate"] == "PASS"
        )

        gate_fail = len(all_edges) - gate_pass

        summary = {
            "target_date": TARGET_DATE,
            "mode": "SHADOW_ONLY",
            "database_writes": 0,
            "mappings_promoted": 0,
            "beton_events": frozen_input.get(
                "beton_events"
            ),
            "api_fixtures": frozen_input.get(
                "api_fixtures"
            ),
            "trusted_mappings": len(
                frozen_input.get("trusted", {})
            ),
            "unresolved_events": len(
                unresolved_ids
            ),
            "available_api_fixtures": len(
                available_fixture_ids
            ),
            "candidate_edges": len(all_edges),
            "identity_gate_pass": gate_pass,
            "identity_gate_fail": gate_fail,
            "assignment_edges": len(
                assignment_edges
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
            "identity_class_counts": dict(
                sorted(identity_counts.items())
            ),
            "assignment_solver": (
                "scipy.optimize.linear_sum_assignment"
            ),
            "gates": {
                "min_weakest_team_score":
                    MIN_WEAKEST_TEAM_SCORE,
                "min_average_team_score":
                    MIN_AVERAGE_TEAM_SCORE,
                "min_fixture_margin":
                    MIN_FIXTURE_MARGIN,
                "min_orientation_margin":
                    MIN_ORIENTATION_MARGIN,
            },
            "diagnostic_thresholds": {
                "strong": DIAG_STRONG,
                "likely": DIAG_LIKELY,
                "review": DIAG_REVIEW,
            },
        }

        # -------------------------------------------------------------
        # 7. Human-readable assignment rows.
        # -------------------------------------------------------------

        assignment_rows = []

        for event_id, assignment in assignments.items():
            row = dict(assignment)
            row["beton_event_id"] = event_id

            candidate = None

            for candidate_row in candidate_rows.get(
                event_id, []
            ):
                if (
                    row.get("api_fixture_id")
                    == candidate_row.get(
                        "api_fixture_id"
                    )
                ):
                    candidate = candidate_row
                    break

            if candidate:
                row["beton_api_home"] = (
                    candidate.get("current_name")
                )
                row["api_home"] = candidate.get(
                    "api_home"
                )
                row["api_away"] = candidate.get(
                    "api_away"
                )
                row["api_league"] = candidate.get(
                    "api_league"
                )
                row["api_country"] = candidate.get(
                    "api_country"
                )
                row["orientation"] = candidate.get(
                    "orientation"
                )

            assignment_rows.append(row)

        assignment_rows.sort(
            key=lambda row: (
                row.get("status")
                != "ASSIGNED_SHADOW",
                -float(
                    row.get("score", 0.0)
                ),
            )
        )

        report = {
            "schema_version":
                "beton_identity_v1_2_pass2g",
            "summary": summary,
            "frozen_pass2f_input": {
                "input_artifact": str(
                    input_path
                ),
                "target_date": frozen_input.get(
                    "target_date"
                ),
                "unresolved_event_ids":
                    unresolved_ids,
                "available_fixture_ids":
                    available_fixture_ids,
            },
            "event_gate_summary": event_meta,
            "assignments": assignments,
            "assignment_rows": assignment_rows,
            "rejected_edges": [
                {
                    "beton_event_id": event_id,
                    **row,
                }
                for event_id, row
                in rejected_edges
            ],
        }

        output_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        json_path = (
            output_dir
            / f"pass2g_global_{TARGET_DATE}.json"
        )

        txt_path = (
            output_dir
            / f"pass2g_global_{TARGET_DATE}.txt"
        )

        json_path.write_text(
            json.dumps(
                report,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )

        lines = []

        lines.append(
            "BETON IDENTITY v1.2 — "
            "PASS 2G GLOBAL IDENTITY GATE"
        )
        lines.append("=" * 100)
        lines.append(
            f"Target date:             {TARGET_DATE}"
        )
        lines.append(
            "Mode:                    SHADOW ONLY"
        )
        lines.append("")
        lines.append("GLOBAL SUMMARY")
        lines.append("-" * 100)

        for key in (
            "beton_events",
            "api_fixtures",
            "trusted_mappings",
            "unresolved_events",
            "available_api_fixtures",
            "candidate_edges",
            "identity_gate_pass",
            "identity_gate_fail",
            "assignment_edges",
            "shadow_assigned",
            "shadow_unmatched",
        ):
            lines.append(
                f"{key:<28}: "
                f"{summary[key]}"
            )

        lines.append("")
        lines.append("IDENTITY CLASSES")
        lines.append("-" * 100)

        for key, value in sorted(
            identity_counts.items()
        ):
            lines.append(
                f"{key:<28}: {value}"
            )

        lines.append("")
        lines.append("GATES")
        lines.append("-" * 100)
        lines.append(
            f"weakest_team >= "
            f"{MIN_WEAKEST_TEAM_SCORE}"
        )
        lines.append(
            f"average_team >= "
            f"{MIN_AVERAGE_TEAM_SCORE}"
        )
        lines.append(
            f"fixture_margin >= "
            f"{MIN_FIXTURE_MARGIN}"
        )
        lines.append(
            f"orientation_margin >= "
            f"{MIN_ORIENTATION_MARGIN}"
        )
        lines.append(
            "country_compatible: SOFT EVIDENCE"
        )

        lines.append("")
        lines.append("SHADOW ASSIGNMENTS")
        lines.append("-" * 100)

        for row in assignment_rows[:top]:
            lines.append(
                f"{row.get('beton_event_id')} -> "
                f"{row.get('api_fixture_id')} "
                f"| {row.get('identity_class')} "
                f"| diagnostic="
                f"{row.get('diagnostic_class')} "
                f"| score="
                f"{row.get('score')} "
                f"| weak="
                f"{row.get('weak_team_score')} "
                f"| avg="
                f"{row.get('average_team_score')} "
                f"| margin="
                f"{row.get('fixture_margin')} "
                f"| orientation="
                f"{row.get('orientation')}"
            )

        lines.append("")
        lines.append(
            f"REPORT: {json_path}"
        )
        lines.append(
            "NO DATABASE WRITES"
        )
        lines.append(
            "NO MAPPINGS PROMOTED"
        )

        txt_path.write_text(
            "\n".join(lines) + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            "\n".join(lines)
        )
