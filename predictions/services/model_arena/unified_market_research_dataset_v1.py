from __future__ import annotations

import gzip
import json
from collections import Counter
from datetime import datetime
from pathlib import Path


EXPERIMENT = "unified_market_research_dataset_v1"

ROOT = Path(
    "artifacts/model_lab/"
    "unified_market_research_v1"
)

X1_SOURCE = Path(
    "artifacts/model_lab/m10_v2_market_first/"
    "api_football_t24_m10v2_experts_causal6h.jsonl"
)

GOAL_SOURCE = Path(
    "artifacts/model_arena/candidate_matrix_v1/"
    "candidate_matrix.jsonl.gz"
)

WIDE_OUTPUT = ROOT / "wide.jsonl.gz"
LONG_OUTPUT = ROOT / "long.jsonl.gz"
REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(path)

    opener = gzip.open if path.suffix == ".gz" else open

    with opener(
        path,
        "rt",
        encoding="utf-8",
    ) as fh:
        return [
            json.loads(line)
            for line in fh
            if line.strip()
        ]


def parse_dt(value):
    if value is None:
        return None

    return datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )


def argmax_1x2(home, draw, away):
    values = {
        "H": float(home),
        "D": float(draw),
        "A": float(away),
    }

    return max(
        values,
        key=values.get,
    )


def top_margin(values):
    ordered = sorted(
        [float(v) for v in values],
        reverse=True,
    )

    return ordered[0] - ordered[1]


def side_probability(
    side,
    home,
    draw,
    away,
):
    return {
        "H": float(home),
        "D": float(draw),
        "A": float(away),
    }[side]


def binary_market_side(p_a, p_b, side_a, side_b):
    return (
        side_a
        if float(p_a) >= float(p_b)
        else side_b
    )


def index_unique(rows, name):
    result = {}

    for row in rows:
        match_id = int(row["match_id"])

        if match_id in result:
            raise RuntimeError(
                f"{name}: duplicate match_id={match_id}"
            )

        result[match_id] = row

    return result


def write_jsonl_gz(path, rows):
    tmp = Path(str(path) + ".tmp")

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
                + "\n"
            )

    tmp.replace(path)


def build():
    x1_rows = read_jsonl(X1_SOURCE)
    goal_all = read_jsonl(GOAL_SOURCE)

    goal_rows = [
        row
        for row in goal_all
        if row.get("settled")
    ]

    x1 = index_unique(
        x1_rows,
        "1X2",
    )
    goal = index_unique(
        goal_rows,
        "GOAL",
    )

    common_ids = sorted(
        set(x1) & set(goal)
    )

    wide = []
    long = []

    counters = Counter()

    asof_delta_hours = []
    decision_hours_to_kickoff = []

    for match_id in common_ids:
        a = x1[match_id]
        g = goal[match_id]

        x1_source_actual = a.get(
            "actual_outcome"
        )
        goal_actual = g.get(
            "actual_1x2"
        )

        # Canonical outcome comes from the settled Goal Matrix
        # (home/away score lineage). M10 actual_outcome may be
        # absent for otherwise valid causal feature rows.
        if goal_actual is None:
            counters[
                "missing_goal_actual_1x2"
            ] += 1
            continue

        if x1_source_actual is None:
            counters[
                "x1_source_actual_missing"
            ] += 1
        elif x1_source_actual != goal_actual:
            counters[
                "actual_1x2_mismatch"
            ] += 1
            continue

        x1_actual = goal_actual

        x1_kickoff = parse_dt(
            a["kickoff"]
        )
        goal_kickoff = parse_dt(
            g["kickoff"]
        )

        x1_state_asof = parse_dt(
            a.get("replay_as_of")
            or a.get("captured_at")
        )

        x1_capture = parse_dt(
            a.get("captured_at")
        )

        goal_asof = parse_dt(
            g["feature_asof"]
        )

        if (
            x1_kickoff is None
            or goal_kickoff is None
            or x1_state_asof is None
            or goal_asof is None
        ):
            counters[
                "missing_temporal_fields"
            ] += 1
            continue

        # Both feature states must genuinely exist
        # before their corresponding kickoff.
        x1_causal = (
            x1_state_asof < x1_kickoff
        )
        goal_causal = (
            goal_asof < goal_kickoff
        )

        if not x1_causal:
            counters[
                "x1_temporal_failure"
            ] += 1
            continue

        if not goal_causal:
            counters[
                "goal_temporal_failure"
            ] += 1
            continue

        decision_asof = max(
            x1_state_asof,
            goal_asof,
        )

        # Strict joint causality:
        # at unified decision time the match must
        # still be in the future under BOTH source
        # kickoff states.
        joint_causal = (
            decision_asof
            < min(
                x1_kickoff,
                goal_kickoff,
            )
        )

        if not joint_causal:
            counters[
                "joint_temporal_failure"
            ] += 1
            continue

        delta_h = abs(
            (
                x1_state_asof
                - goal_asof
            ).total_seconds()
        ) / 3600.0

        asof_delta_hours.append(
            delta_h
        )

        hrs_to_kickoff = (
            min(
                x1_kickoff,
                goal_kickoff,
            )
            - decision_asof
        ).total_seconds() / 3600.0

        decision_hours_to_kickoff.append(
            hrs_to_kickoff
        )

        # ====================================================
        # 1X2
        # ====================================================

        mp_h = float(
            a["market_p_home"]
        )
        mp_d = float(
            a["market_p_draw"]
        )
        mp_a = float(
            a["market_p_away"]
        )

        x1_selection = argmax_1x2(
            mp_h,
            mp_d,
            mp_a,
        )

        x1_confidence = max(
            mp_h,
            mp_d,
            mp_a,
        )

        x1_margin = top_margin(
            (mp_h, mp_d, mp_a)
        )

        vp_h = float(
            a["v091_p_home"]
        )
        vp_d = float(
            a["v091_p_draw"]
        )
        vp_a = float(
            a["v091_p_away"]
        )

        v091_selection = (
            a.get(
                "v091_predicted_outcome"
            )
            or argmax_1x2(
                vp_h,
                vp_d,
                vp_a,
            )
        )

        v091_selected_support = (
            side_probability(
                x1_selection,
                vp_h,
                vp_d,
                vp_a,
            )
        )

        x1_selected_market_support = (
            side_probability(
                x1_selection,
                mp_h,
                mp_d,
                mp_a,
            )
        )

        x1_max_abs_disagreement = max(
            abs(vp_h - mp_h),
            abs(vp_d - mp_d),
            abs(vp_a - mp_a),
        )

        x1_hit = (
            x1_selection
            == x1_actual
        )

        # ====================================================
        # OU25
        # ====================================================

        ou_market_side = (
            binary_market_side(
                g["ou25_market_over"],
                g["ou25_market_under"],
                "OVER",
                "UNDER",
            )
        )

        ou_selection = g[
            "ou25_selected_side"
        ]

        ou_hit = bool(
            g["ou25_hit"]
        )

        ou_odds = (
            float(
                g["ou25_odds_over"]
            )
            if ou_selection == "OVER"
            else float(
                g["ou25_odds_under"]
            )
        )

        # ====================================================
        # BTTS
        # ====================================================

        btts_market_side = (
            binary_market_side(
                g["btts_market_yes"],
                g["btts_market_no"],
                "YES",
                "NO",
            )
        )

        btts_selection = g[
            "btts_selected_side"
        ]

        btts_hit = bool(
            g["btts_hit"]
        )

        btts_odds = (
            float(
                g["btts_odds_yes"]
            )
            if btts_selection == "YES"
            else float(
                g["btts_odds_no"]
            )
        )

        correct_markets = []

        if x1_hit:
            correct_markets.append(
                "1X2"
            )
        if ou_hit:
            correct_markets.append(
                "OU25"
            )
        if btts_hit:
            correct_markets.append(
                "BTTS"
            )

        kickoff_same = (
            x1_kickoff
            == goal_kickoff
        )

        row = {
            "schema_version": 1,
            "experiment": EXPERIMENT,

            "match_id": match_id,

            # -----------------------------------------------
            # TEMPORAL PROVENANCE
            # -----------------------------------------------
            "x1_kickoff":
                x1_kickoff.isoformat(),
            "goal_kickoff":
                goal_kickoff.isoformat(),
            "kickoff_same":
                kickoff_same,

            "x1_captured_at":
                (
                    x1_capture.isoformat()
                    if x1_capture
                    else None
                ),
            "x1_state_asof":
                x1_state_asof.isoformat(),
            "goal_state_asof":
                goal_asof.isoformat(),
            "decision_asof":
                decision_asof.isoformat(),

            "asof_delta_hours":
                delta_h,
            "decision_hours_to_kickoff":
                hrs_to_kickoff,

            # Descriptive alignment flags.
            # Not selection thresholds.
            "aligned_3h":
                delta_h <= 3.0,
            "aligned_6h":
                delta_h <= 6.0,
            "aligned_12h":
                delta_h <= 12.0,
            "aligned_24h":
                delta_h <= 24.0,

            # -----------------------------------------------
            # 1X2
            # -----------------------------------------------
            "x1_market_home": mp_h,
            "x1_market_draw": mp_d,
            "x1_market_away": mp_a,

            "x1_selection":
                x1_selection,
            "x1_market_confidence":
                x1_confidence,
            "x1_market_margin":
                x1_margin,

            "x1_v091_home": vp_h,
            "x1_v091_draw": vp_d,
            "x1_v091_away": vp_a,
            "x1_v091_selection":
                v091_selection,
            "x1_v091_confidence":
                float(
                    a[
                        "v091_confidence"
                    ]
                ),
            "x1_v091_high_confidence":
                bool(
                    a[
                        "v091_high_confidence"
                    ]
                ),
            "x1_market_v091_agree":
                (
                    x1_selection
                    == v091_selection
                ),
            "x1_v091_selected_support":
                v091_selected_support,
            "x1_market_selected_support":
                x1_selected_market_support,
            "x1_max_abs_disagreement":
                x1_max_abs_disagreement,

            "x1_bookmaker_count":
                int(
                    a[
                        "bookmaker_count"
                    ]
                ),
            "x1_median_overround":
                float(
                    a[
                        "median_overround"
                    ]
                ),

            "x1_dispersion_home":
                float(
                    a[
                        "dispersion_home"
                    ]
                ),
            "x1_dispersion_draw":
                float(
                    a[
                        "dispersion_draw"
                    ]
                ),
            "x1_dispersion_away":
                float(
                    a[
                        "dispersion_away"
                    ]
                ),

            "x1_max_abs_edge":
                float(
                    a[
                        "max_abs_edge"
                    ]
                ),

            "x1_rich_eligible":
                bool(
                    a[
                        "m10v2_rich_eligible"
                    ]
                ),

            # -----------------------------------------------
            # OU25
            # -----------------------------------------------
            "ou25_selection":
                ou_selection,
            "ou25_market_selection":
                ou_market_side,
            "ou25_market_agree":
                (
                    ou_selection
                    == ou_market_side
                ),

            "ou25_model_support":
                float(
                    g[
                        "ou25_model_support"
                    ]
                ),
            "ou25_market_support":
                float(
                    g[
                        "ou25_market_support"
                    ]
                ),
            "ou25_gap":
                float(
                    g["ou25_gap"]
                ),
            "ou25_abs_disagreement":
                float(
                    g[
                        "ou25_abs_disagreement"
                    ]
                ),
            "ou25_bookmaker_count":
                int(
                    g[
                        "ou25_bookmaker_count"
                    ]
                ),
            "ou25_odds":
                ou_odds,

            # -----------------------------------------------
            # BTTS
            # -----------------------------------------------
            "btts_selection":
                btts_selection,
            "btts_market_selection":
                btts_market_side,
            "btts_market_agree":
                (
                    btts_selection
                    == btts_market_side
                ),

            "btts_model_support":
                float(
                    g[
                        "btts_model_support"
                    ]
                ),
            "btts_market_support":
                float(
                    g[
                        "btts_market_support"
                    ]
                ),
            "btts_gap":
                float(
                    g["btts_gap"]
                ),
            "btts_abs_disagreement":
                float(
                    g[
                        "btts_abs_disagreement"
                    ]
                ),
            "btts_bookmaker_count":
                int(
                    g[
                        "btts_bookmaker_count"
                    ]
                ),
            "btts_odds":
                btts_odds,

            # -----------------------------------------------
            # CROSS-MARKET
            # -----------------------------------------------
            "cross_market_coherence_residual":
                float(
                    g[
                        "cross_market_coherence_residual"
                    ]
                ),

            "goal_route":
                g["goal_route"],
            "goal_route_reason":
                g[
                    "goal_route_reason"
                ],

            # -----------------------------------------------
            # TARGETS — never features
            # -----------------------------------------------
            "target_actual_1x2":
                x1_actual,
            "target_actual_ou25":
                g["actual_ou25"],
            "target_actual_btts":
                g["actual_btts"],

            "target_hit_1x2":
                x1_hit,
            "target_hit_ou25":
                ou_hit,
            "target_hit_btts":
                btts_hit,

            "target_correct_markets":
                correct_markets,
            "target_correct_count":
                len(correct_markets),
            "target_any_correct":
                bool(
                    correct_markets
                ),
            "target_unique_correct_market":
                (
                    correct_markets[0]
                    if len(
                        correct_markets
                    ) == 1
                    else None
                ),
        }

        wide.append(row)

        # ====================================================
        # LONG — binary reliability problem
        # ====================================================

        common = {
            "schema_version": 1,
            "experiment": EXPERIMENT,
            "match_id": match_id,
            "decision_asof":
                row["decision_asof"],
            "hours_to_kickoff":
                hrs_to_kickoff,
            "asof_delta_hours":
                delta_h,
            "aligned_6h":
                row["aligned_6h"],
            "aligned_12h":
                row["aligned_12h"],
            "aligned_24h":
                row["aligned_24h"],
            "cross_market_coherence_residual":
                row[
                    "cross_market_coherence_residual"
                ],
        }

        long.append({
            **common,
            "market": "1X2",
            "selection":
                x1_selection,
            "selection_source":
                "MARKET_ARGMAX",
            "market_support":
                x1_confidence,
            "model_support":
                v091_selected_support,
            "support_gap":
                x1_margin,
            "model_market_agree":
                (
                    x1_selection
                    == v091_selection
                ),
            "abs_disagreement":
                x1_max_abs_disagreement,
            "bookmaker_count":
                row[
                    "x1_bookmaker_count"
                ],
            "odds": None,
            "target_hit":
                x1_hit,
        })

        long.append({
            **common,
            "market": "OU25",
            "selection":
                ou_selection,
            "selection_source":
                "M16D",
            "market_support":
                float(
                    g[
                        "ou25_market_support"
                    ]
                ),
            "model_support":
                float(
                    g[
                        "ou25_model_support"
                    ]
                ),
            "support_gap":
                float(
                    g["ou25_gap"]
                ),
            "model_market_agree":
                (
                    ou_selection
                    == ou_market_side
                ),
            "abs_disagreement":
                float(
                    g[
                        "ou25_abs_disagreement"
                    ]
                ),
            "bookmaker_count":
                int(
                    g[
                        "ou25_bookmaker_count"
                    ]
                ),
            "odds":
                ou_odds,
            "target_hit":
                ou_hit,
        })

        long.append({
            **common,
            "market": "BTTS",
            "selection":
                btts_selection,
            "selection_source":
                "M13U",
            "market_support":
                float(
                    g[
                        "btts_market_support"
                    ]
                ),
            "model_support":
                float(
                    g[
                        "btts_model_support"
                    ]
                ),
            "support_gap":
                float(
                    g["btts_gap"]
                ),
            "model_market_agree":
                (
                    btts_selection
                    == btts_market_side
                ),
            "abs_disagreement":
                float(
                    g[
                        "btts_abs_disagreement"
                    ]
                ),
            "bookmaker_count":
                int(
                    g[
                        "btts_bookmaker_count"
                    ]
                ),
            "odds":
                btts_odds,
            "target_hit":
                btts_hit,
        })

    def accuracy(field):
        if not wide:
            return None
        return sum(
            bool(r[field])
            for r in wide
        ) / len(wide)

    correct_count_dist = Counter(
        r["target_correct_count"]
        for r in wide
    )

    unique_market_dist = Counter(
        r[
            "target_unique_correct_market"
        ]
        or "MULTI_OR_NONE"
        for r in wide
    )

    aligned = {
        "3h": sum(
            r["aligned_3h"]
            for r in wide
        ),
        "6h": sum(
            r["aligned_6h"]
            for r in wide
        ),
        "12h": sum(
            r["aligned_12h"]
            for r in wide
        ),
        "24h": sum(
            r["aligned_24h"]
            for r in wide
        ),
    }

    report = {
        "experiment": EXPERIMENT,
        "schema_version": 1,

        "source": {
            "x1_rows":
                len(x1_rows),
            "goal_all_rows":
                len(goal_all),
            "goal_settled_rows":
                len(goal_rows),
            "common_match_ids":
                len(common_ids),
        },

        "dataset": {
            "wide_rows":
                len(wide),
            "long_rows":
                len(long),
        },

        "integrity": dict(
            counters
        ),

        "temporal_alignment": {
            "aligned_counts":
                aligned,
            "mean_asof_delta_hours":
                (
                    sum(
                        asof_delta_hours
                    )
                    / len(
                        asof_delta_hours
                    )
                    if asof_delta_hours
                    else None
                ),
            "max_asof_delta_hours":
                (
                    max(
                        asof_delta_hours
                    )
                    if asof_delta_hours
                    else None
                ),
            "mean_hours_to_kickoff":
                (
                    sum(
                        decision_hours_to_kickoff
                    )
                    / len(
                        decision_hours_to_kickoff
                    )
                    if decision_hours_to_kickoff
                    else None
                ),
        },

        "market_accuracy": {
            "1X2":
                accuracy(
                    "target_hit_1x2"
                ),
            "OU25":
                accuracy(
                    "target_hit_ou25"
                ),
            "BTTS":
                accuracy(
                    "target_hit_btts"
                ),
        },

        "correct_count_distribution":
            dict(
                sorted(
                    correct_count_dist.items()
                )
            ),

        "unique_correct_market_distribution":
            dict(
                unique_market_dist
            ),
    }

    return wide, long, report


def run():
    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    wide, long, report = build()

    write_jsonl_gz(
        WIDE_OUTPUT,
        wide,
    )
    write_jsonl_gz(
        LONG_OUTPUT,
        long,
    )

    REPORT_JSON.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    a = report[
        "temporal_alignment"
    ]["aligned_counts"]

    acc = report[
        "market_accuracy"
    ]

    lines = [
        "MAGICSCORE UNIFIED MARKET RESEARCH DATASET v1",
        "=" * 80,
        "",
        (
            "1X2 source rows: "
            f"{report['source']['x1_rows']}"
        ),
        (
            "Goal settled rows: "
            f"{report['source']['goal_settled_rows']}"
        ),
        (
            "Common match IDs: "
            f"{report['source']['common_match_ids']}"
        ),
        "",
        (
            "Wide rows: "
            f"{report['dataset']['wide_rows']}"
        ),
        (
            "Long rows: "
            f"{report['dataset']['long_rows']}"
        ),
        "",
        "INTEGRITY",
        json.dumps(
            report["integrity"],
            sort_keys=True,
        ),
        "",
        "TEMPORAL ALIGNMENT",
        (
            f"<=3h:  {a['3h']}"
        ),
        (
            f"<=6h:  {a['6h']}"
        ),
        (
            f"<=12h: {a['12h']}"
        ),
        (
            f"<=24h: {a['24h']}"
        ),
        (
            "mean delta h: "
            f"{report['temporal_alignment']['mean_asof_delta_hours']}"
        ),
        (
            "max delta h: "
            f"{report['temporal_alignment']['max_asof_delta_hours']}"
        ),
        "",
        "MARKET ACCURACY — SAME MATCHES",
        (
            f"1X2:  {acc['1X2']:.4f}"
            if acc["1X2"] is not None
            else "1X2: n/a"
        ),
        (
            f"OU25: {acc['OU25']:.4f}"
            if acc["OU25"] is not None
            else "OU25: n/a"
        ),
        (
            f"BTTS: {acc['BTTS']:.4f}"
            if acc["BTTS"] is not None
            else "BTTS: n/a"
        ),
        "",
        "CORRECT MARKETS PER MATCH",
        json.dumps(
            report[
                "correct_count_distribution"
            ],
            sort_keys=True,
        ),
        "",
        "UNIQUE CORRECT MARKET",
        json.dumps(
            report[
                "unique_correct_market_distribution"
            ],
            sort_keys=True,
        ),
    ]

    REPORT_TXT.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )

    return report
