from __future__ import annotations

import gzip
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


EXPERIMENT = "candidate_matrix_v1"

ROOT = Path("artifacts/model_arena/candidate_matrix_v1")

OUTPUT = ROOT / "candidate_matrix.jsonl.gz"
REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"

M16D_CANDIDATES = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_shadow_v1/"
    "prospective_candidates.jsonl"
)

M13_CANDIDATES = Path(
    "artifacts/model_arena/"
    "btts_m13_v1/"
    "prospective_candidates.jsonl"
)

M17D_CANDIDATES = Path(
    "artifacts/model_arena/"
    "m17d_goal_market_router_shadow_v1/"
    "prospective_candidates.jsonl"
)

M17D_SETTLEMENTS = Path(
    "artifacts/model_arena/"
    "m17d_goal_market_router_shadow_v1/"
    "prospective_settlements.jsonl"
)

M17_V3_CANDIDATES = Path(
    "artifacts/model_arena/"
    "m17_v3_predictability_router_v1/"
    "prospective_candidates.jsonl"
)

M17_V3_SETTLEMENTS = Path(
    "artifacts/model_arena/"
    "m17_v3_predictability_router_v1/"
    "prospective_settlements.jsonl"
)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []

    opener = gzip.open if path.suffix == ".gz" else open

    with opener(path, "rt", encoding="utf-8") as fh:
        return [
            json.loads(line)
            for line in fh
            if line.strip()
        ]


def parse_dt(value):
    if not value:
        return None
    return datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )


def actual_1x2(home_goals, away_goals):
    if home_goals is None or away_goals is None:
        return None
    if home_goals > away_goals:
        return "H"
    if home_goals < away_goals:
        return "A"
    return "D"


def index_unique(rows, key_fn, label):
    result = {}

    for row in rows:
        key = key_fn(row)

        if key in result:
            raise ValueError(
                f"Duplicate {label}: {key}"
            )

        result[key] = row

    return result


def build_m13_index(rows):
    grouped = defaultdict(list)

    for row in rows:
        key = (
            int(row["match_id"]),
            int(row["snapshot_id"]),
        )
        grouped[key].append(row)

    result = {}

    for key, group in grouped.items():
        first = group[0]

        # These fields describe the common market state,
        # not the selected YES/NO candidate.
        invariant_fields = (
            "captured_at",
            "scoring_time",
            "kickoff",
            "odds_yes_median",
            "odds_no_median",
            # bookmaker_count is outcome-specific (YES/NO).
        )

        for row in group[1:]:
            for field in invariant_fields:
                if row.get(field) != first.get(field):
                    raise ValueError(
                        "M13 same-snapshot invariant mismatch "
                        f"{key} field={field}"
                    )

        result[key] = first

    return result


def prefixed(row, prefix, excluded=()):
    if not row:
        return {}

    excluded = set(excluded)

    return {
        f"{prefix}{key}": value
        for key, value in row.items()
        if key not in excluded
    }


def build():
    m16d_rows = read_jsonl(M16D_CANDIDATES)
    m13_rows = read_jsonl(M13_CANDIDATES)
    m17d_rows = read_jsonl(M17D_CANDIDATES)
    m17d_settlements = read_jsonl(M17D_SETTLEMENTS)

    m17v3_rows = read_jsonl(M17_V3_CANDIDATES)
    m17v3_settlements = read_jsonl(
        M17_V3_SETTLEMENTS
    )

    m16d = index_unique(
        m16d_rows,
        lambda r: (
            int(r["match_id"]),
            int(r["snapshot_id"]),
        ),
        "M16D match/snapshot",
    )

    m13 = build_m13_index(m13_rows)

    m17d = index_unique(
        m17d_rows,
        lambda r: int(r["match_id"]),
        "M17D match",
    )

    settlements = index_unique(
        m17d_settlements,
        lambda r: int(r["match_id"]),
        "M17D settlement",
    )

    m17v3 = index_unique(
        m17v3_rows,
        lambda r: int(r["match_id"]),
        "M17-v3 match",
    )

    m17v3_settled = index_unique(
        m17v3_settlements,
        lambda r: int(r["match_id"]),
        "M17-v3 settlement",
    )

    output_rows = []

    missing_m16d = 0
    missing_m13 = 0
    snapshot_mismatch = 0
    temporal_failures = 0
    x1_overlay = 0

    routes = Counter()
    totals_sides = Counter()
    btts_sides = Counter()

    for match_id, router in sorted(
        m17d.items(),
        key=lambda item: (
            item[1]["kickoff"],
            item[0],
        ),
    ):
        m16d_key = (
            match_id,
            int(router["m16d_snapshot_id"]),
        )
        m13_key = (
            match_id,
            int(router["m13_snapshot_id"]),
        )

        totals = m16d.get(m16d_key)
        btts = m13.get(m13_key)

        if totals is None:
            missing_m16d += 1
            continue

        if btts is None:
            missing_m13 += 1
            continue

        if int(totals["snapshot_id"]) != int(
            btts["snapshot_id"]
        ):
            snapshot_mismatch += 1
            continue

        kickoff = parse_dt(router["kickoff"])
        totals_capture = parse_dt(
            totals["captured_at"]
        )
        btts_capture = parse_dt(
            btts["captured_at"]
        )

        if (
            kickoff is None
            or totals_capture is None
            or btts_capture is None
            or totals_capture >= kickoff
            or btts_capture >= kickoff
        ):
            temporal_failures += 1
            continue

        feature_asof = max(
            totals_capture,
            btts_capture,
        )

        settlement = settlements.get(match_id)
        one_x_two = m17v3.get(match_id)
        one_x_two_settlement = (
            m17v3_settled.get(match_id)
        )

        # M17-v3 is allowed only as an optional,
        # independently timestamped overlay.
        # We do NOT pretend it is the same as-of
        # as the Goal Market state.
        if one_x_two:
            x1_overlay += 1

        home_goals = (
            settlement.get("home_goals")
            if settlement
            else None
        )
        away_goals = (
            settlement.get("away_goals")
            if settlement
            else None
        )

        route = router["route"]
        totals_side = router[
            "totals_selected_side"
        ]
        btts_side = router[
            "btts_selected_side"
        ]

        routes[route] += 1
        totals_sides[totals_side] += 1
        btts_sides[btts_side] += 1

        row = {
            "schema_version": 1,
            "experiment": EXPERIMENT,

            "match_id": match_id,
            "kickoff": router["kickoff"],

            # Unified causal Goal Market state
            "feature_asof": (
                feature_asof.isoformat()
            ),
            "goal_snapshot_id": int(
                totals["snapshot_id"]
            ),

            # ------------------------------------------------
            # TOTALS O/U 2.5
            # ------------------------------------------------
            "ou25_market_over": float(
                router[
                    "totals_market_over_25"
                ]
            ),
            "ou25_market_under": float(
                router[
                    "totals_market_under_25"
                ]
            ),
            "ou25_model_over": float(
                router[
                    "totals_model_over_25"
                ]
            ),
            "ou25_model_under": float(
                router[
                    "totals_model_under_25"
                ]
            ),
            "ou25_selected_side": totals_side,
            "ou25_model_support": float(
                router[
                    "totals_model_support"
                ]
            ),
            "ou25_market_support": float(
                router[
                    "totals_market_support"
                ]
            ),
            "ou25_gap": float(
                router["totals_gap"]
            ),
            "ou25_model_market_disagreement": float(
                router[
                    "totals_model_market_disagreement"
                ]
            ),
            "ou25_abs_disagreement": float(
                router[
                    "totals_abs_disagreement"
                ]
            ),
            "ou25_odds_over": float(
                totals["odds_over_25"]
            ),
            "ou25_odds_under": float(
                totals["odds_under_25"]
            ),
            "ou25_bookmaker_count": int(
                totals[
                    "bookmaker_count_25"
                ]
            ),

            # ------------------------------------------------
            # BTTS
            # ------------------------------------------------
            "btts_market_yes": float(
                router["btts_market_yes"]
            ),
            "btts_market_no": float(
                router["btts_market_no"]
            ),
            "btts_model_yes": float(
                router["btts_model_yes"]
            ),
            "btts_model_no": float(
                router["btts_model_no"]
            ),
            "btts_selected_side": btts_side,
            "btts_model_support": float(
                router[
                    "btts_model_support"
                ]
            ),
            "btts_market_support": float(
                router[
                    "btts_market_support"
                ]
            ),
            "btts_gap": float(
                router["btts_gap"]
            ),
            "btts_model_market_disagreement": float(
                router[
                    "btts_model_market_disagreement"
                ]
            ),
            "btts_abs_disagreement": float(
                router[
                    "btts_abs_disagreement"
                ]
            ),
            "btts_odds_yes": float(
                btts["odds_yes_median"]
            ),
            "btts_odds_no": float(
                btts["odds_no_median"]
            ),
            "btts_bookmaker_count": int(
                btts["bookmaker_count"]
            ),

            # ------------------------------------------------
            # CROSS-MARKET / ROUTER
            # ------------------------------------------------
            "goal_route": route,
            "goal_route_reason": router[
                "route_reason"
            ],
            "cross_market_coherence_residual": float(
                router[
                    "cross_market_coherence_residual"
                ]
            ),
            "market_logic_violation": float(
                router[
                    "market_logic_violation"
                ]
            ),
            "model_logic_violation": float(
                router[
                    "model_logic_violation"
                ]
            ),

            # ------------------------------------------------
            # SOURCE TIMES
            # ------------------------------------------------
            "m16d_scoring_time": router[
                "m16d_scoring_time"
            ],
            "m13_scoring_time": router[
                "m13_scoring_time"
            ],
            "m17d_candidate_created_at": router[
                "candidate_created_at"
            ],

            # ------------------------------------------------
            # RESULTS
            # ------------------------------------------------
            "settled": settlement is not None,
            "home_goals": home_goals,
            "away_goals": away_goals,
            "total_goals": (
                settlement.get("total_goals")
                if settlement
                else None
            ),
            "actual_1x2": actual_1x2(
                home_goals,
                away_goals,
            ),
            "actual_ou25": (
                settlement.get(
                    "actual_totals_side"
                )
                if settlement
                else None
            ),
            "actual_btts": (
                settlement.get(
                    "actual_btts_side"
                )
                if settlement
                else None
            ),
            "ou25_hit": (
                settlement.get("totals_hit")
                if settlement
                else None
            ),
            "btts_hit": (
                settlement.get("btts_hit")
                if settlement
                else None
            ),

            # ------------------------------------------------
            # 1X2 overlay — prospectively fills as M17-v3 grows
            # ------------------------------------------------
            "x1_available": (
                one_x_two is not None
            ),
            "x1_settled": (
                one_x_two_settlement
                is not None
            ),
        }

        # Preserve the exact frozen M17-v3 schema without
        # guessing field names. Every field is namespaced.
        row.update(
            prefixed(
                one_x_two,
                "x1_",
                excluded={
                    "match_id",
                    "kickoff",
                    "schema_version",
                },
            )
        )

        output_rows.append(row)

    report = {
        "experiment": EXPERIMENT,
        "schema_version": 1,

        "source_counts": {
            "m16d_candidates": len(
                m16d_rows
            ),
            "m13_candidates": len(
                m13_rows
            ),
            "m17d_candidates": len(
                m17d_rows
            ),
            "m17d_settlements": len(
                m17d_settlements
            ),
            "m17_v3_candidates": len(
                m17v3_rows
            ),
            "m17_v3_settlements": len(
                m17v3_settlements
            ),
        },

        "matrix": {
            "rows": len(output_rows),
            "settled": sum(
                bool(r["settled"])
                for r in output_rows
            ),
            "unsettled": sum(
                not bool(r["settled"])
                for r in output_rows
            ),
            "x1_overlay": x1_overlay,
            "x1_coverage": (
                x1_overlay
                / len(output_rows)
                if output_rows
                else 0.0
            ),
        },

        "integrity": {
            "missing_m16d": missing_m16d,
            "missing_m13": missing_m13,
            "snapshot_mismatch": snapshot_mismatch,
            "temporal_failures": temporal_failures,
        },

        "routes": dict(routes),
        "ou25_selected_sides": dict(
            totals_sides
        ),
        "btts_selected_sides": dict(
            btts_sides
        ),
    }

    return output_rows, report


def write_artifacts(rows, report):
    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = ROOT / (
        OUTPUT.name + ".tmp"
    )

    with gzip.open(
        tmp,
        "wt",
        encoding="utf-8",
    ) as fh:
        for row in rows:
            fh.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            fh.write("\n")

    tmp.replace(OUTPUT)

    REPORT_JSON.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    matrix = report["matrix"]
    integrity = report["integrity"]

    lines = [
        "MAGICSCORE CANDIDATE MATRIX v1",
        "=" * 72,
        "",
        f"ROWS:       {matrix['rows']}",
        f"SETTLED:    {matrix['settled']}",
        f"UNSETTLED:  {matrix['unsettled']}",
        (
            "1X2 OVERLAY: "
            f"{matrix['x1_overlay']} "
            f"({matrix['x1_coverage']:.2%})"
        ),
        "",
        "INTEGRITY",
        (
            "missing_m16d: "
            f"{integrity['missing_m16d']}"
        ),
        (
            "missing_m13: "
            f"{integrity['missing_m13']}"
        ),
        (
            "snapshot_mismatch: "
            f"{integrity['snapshot_mismatch']}"
        ),
        (
            "temporal_failures: "
            f"{integrity['temporal_failures']}"
        ),
        "",
        "GOAL ROUTES",
    ]

    for key, value in sorted(
        report["routes"].items()
    ):
        lines.append(
            f"{key}: {value}"
        )

    lines.extend([
        "",
        "OU25 SIDES",
    ])

    for key, value in sorted(
        report[
            "ou25_selected_sides"
        ].items()
    ):
        lines.append(
            f"{key}: {value}"
        )

    lines.extend([
        "",
        "BTTS SIDES",
    ])

    for key, value in sorted(
        report[
            "btts_selected_sides"
        ].items()
    ):
        lines.append(
            f"{key}: {value}"
        )

    REPORT_TXT.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def run():
    rows, report = build()

    integrity = report["integrity"]

    if any(integrity.values()):
        raise RuntimeError(
            "Candidate Matrix integrity "
            f"failure: {integrity}"
        )

    write_artifacts(
        rows,
        report,
    )

    return report
