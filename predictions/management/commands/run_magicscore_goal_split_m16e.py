"""Run parameter-free M16E Goal Split Baseline v0."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import gzip
import json
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from football.models import Match

from predictions.services.model_arena.btts_m13 import (
    paired_market,
    read_inventory,
)
from predictions.services.model_arena.goal_distribution_m16d import (
    TARGET_LINES,
    joint_market_lambda,
    poisson_over,
)
from predictions.services.model_arena.goal_split_m16e import (
    EXPERIMENT,
    TRAINING_CUTOFF,
    binary_metrics,
    hybrid_lambdas,
    m16e_btts_yes,
    m2b_btts_yes,
)
from predictions.services.model_arena.totals_m14 import (
    pair_two_way_market,
)


INVENTORY = Path(
    "artifacts/model_arena/"
    "market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

MANIFEST = Path(
    "artifacts/model_arena/"
    "market_universe_audit_v1/"
    "manifest.json"
)

M2B_REPLAY = Path(
    "artifacts/model_arena/"
    "totals_m14_v1/"
    "m14_replay_features.jsonl.gz"
)

M13_VALIDATION = Path(
    "artifacts/model_arena/"
    "btts_m13_v1/"
    "m13_validation_predictions.jsonl.gz"
)

OUTPUT = Path(
    "artifacts/model_arena/"
    "goal_split_m16e_v0"
)

REPORT_JSON = (
    "m16e_goal_split_baseline_v0.json"
)

REPORT_TXT = (
    "m16e_goal_split_baseline_v0.txt"
)

ROWS_FILE = (
    "m16e_goal_split_rows.jsonl.gz"
)


def read_gzip_jsonl(path):
    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        return [
            json.loads(line)
            for line in stream
            if line.strip()
        ]


def write_gzip_jsonl(
    path,
    rows,
):
    with Path(path).open(
        "wb"
    ) as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw,
            mtime=0,
        ) as stream:
            for row in rows:
                stream.write(
                    (
                        json.dumps(
                            row,
                            sort_keys=True,
                            separators=(
                                ",",
                                ":",
                            ),
                            allow_nan=False,
                        )
                        + "\n"
                    ).encode(
                        "utf-8"
                    )
                )


def atomic_json(
    path,
    payload,
):
    path = Path(path)

    tmp = path.with_suffix(
        path.suffix + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    tmp.replace(path)


def metric_text(
    name,
    item,
):
    if item is None:
        return f"{name:<12} n/a"

    return (
        f"{name:<12} "
        f"N={item['n']:5d} "
        f"ACT={item['actual_rate']:.4f} "
        f"P={item['mean_probability']:.4f} "
        f"CAL={item['calibration_gap']:+.4f} "
        f"LL={item['logloss']:.6f} "
        f"BR={item['brier']:.6f}"
    )


def probability_delta(
    challenger,
    baseline,
):
    if (
        challenger is None
        or baseline is None
    ):
        return None

    return {
        "logloss": (
            challenger["logloss"]
            - baseline["logloss"]
        ),
        "brier": (
            challenger["brier"]
            - baseline["brier"]
        ),
    }


def m13_yes_probabilities():
    if not M13_VALIDATION.is_file():
        return {}

    result = {}

    for row in read_gzip_jsonl(
        M13_VALIDATION
    ):
        if (
            "m13u_probability"
            not in row
            or "match_id"
            not in row
            or "outcome"
            not in row
        ):
            continue

        mid = int(
            row["match_id"]
        )

        outcome = str(
            row["outcome"]
        ).upper()

        probability = float(
            row[
                "m13u_probability"
            ]
        )

        if outcome == "YES":
            result[mid] = probability

        elif (
            outcome == "NO"
            and mid not in result
        ):
            result[mid] = (
                1.0 - probability
            )

    return result


def score_rows(
    rows,
):
    if not rows:
        return {
            "n_matches": 0,
            "btts": {},
            "totals": {},
            "deltas": {},
        }

    y_btts = [
        row["btts_hit"]
        for row in rows
    ]

    btts = {
        "MARKET": binary_metrics(
            y_btts,
            [
                row[
                    "market_btts_yes"
                ]
                for row in rows
            ],
        ),
        "M2B": binary_metrics(
            y_btts,
            [
                row[
                    "m2b_btts_yes"
                ]
                for row in rows
            ],
        ),
        "M16E": binary_metrics(
            y_btts,
            [
                row[
                    "m16e_btts_yes"
                ]
                for row in rows
            ],
        ),
    }

    m13_rows = [
        row
        for row in rows
        if row.get(
            "m13u_btts_yes"
        ) is not None
    ]

    if m13_rows:
        btts[
            "M13U_COMMON"
        ] = binary_metrics(
            [
                row["btts_hit"]
                for row in m13_rows
            ],
            [
                row[
                    "m13u_btts_yes"
                ]
                for row in m13_rows
            ],
        )

        btts[
            "M16E_COMMON_M13"
        ] = binary_metrics(
            [
                row["btts_hit"]
                for row in m13_rows
            ],
            [
                row[
                    "m16e_btts_yes"
                ]
                for row in m13_rows
            ],
        )

        btts[
            "MARKET_COMMON_M13"
        ] = binary_metrics(
            [
                row["btts_hit"]
                for row in m13_rows
            ],
            [
                row[
                    "market_btts_yes"
                ]
                for row in m13_rows
            ],
        )

        btts[
            "M2B_COMMON_M13"
        ] = binary_metrics(
            [
                row["btts_hit"]
                for row in m13_rows
            ],
            [
                row[
                    "m2b_btts_yes"
                ]
                for row in m13_rows
            ],
        )

    totals = {}

    for line in TARGET_LINES:
        suffix = str(
            line
        ).replace(
            ".",
            ""
        )

        y = [
            row[
                f"over_{suffix}_hit"
            ]
            for row in rows
        ]

        market = binary_metrics(
            y,
            [
                row[
                    f"market_over_{suffix}"
                ]
                for row in rows
            ],
        )

        joint = binary_metrics(
            y,
            [
                row[
                    f"joint_over_{suffix}"
                ]
                for row in rows
            ],
        )

        hybrid = binary_metrics(
            y,
            [
                row[
                    f"m16e_over_{suffix}"
                ]
                for row in rows
            ],
        )

        totals[
            str(line)
        ] = {
            "MARKET": market,
            "JOINT": joint,
            "M16E": hybrid,
            "joint_m16e_max_abs_probability_gap": max(
                abs(
                    row[
                        f"joint_over_{suffix}"
                    ]
                    - row[
                        f"m16e_over_{suffix}"
                    ]
                )
                for row in rows
            ),
        }

    return {
        "n_matches": len(rows),
        "btts": btts,
        "totals": totals,
        "deltas": {
            "M16E_vs_MARKET": (
                probability_delta(
                    btts["M16E"],
                    btts["MARKET"],
                )
            ),
            "M16E_vs_M2B": (
                probability_delta(
                    btts["M16E"],
                    btts["M2B"],
                )
            ),
        },
    }


def report_text(
    report,
):
    lines = [
        "=" * 100,
        (
            "MAGICSCORE M16E — "
            "GOAL SPLIT BASELINE v0"
        ),
        "=" * 100,
        "",
        (
            "PARAMETER-FREE / "
            "NO TRAINING / "
            "NO PROSPECTIVE FREEZE"
        ),
        (
            "market lambda_total "
            "+ M2B home/away share"
        ),
        "",
        (
            "CUTOFF: "
            f"{report['cutoff']}"
        ),
        "",
        "COVERAGE",
    ]

    for key, value in (
        report["coverage"].items()
    ):
        lines.append(
            f"{key}: {value}"
        )

    for section_name in (
        "pre_cutoff_development",
        "post_cutoff_seen_descriptive",
        "all_overlap_descriptive",
    ):
        section = report[
            section_name
        ]

        lines += [
            "",
            "=" * 100,
            section_name.upper(),
            "=" * 100,
            (
                f"MATCHES: "
                f"{section['n_matches']}"
            ),
            "",
            "BTTS YES QUALITY",
        ]

        for name in (
            "MARKET",
            "M2B",
            "M16E",
        ):
            lines.append(
                metric_text(
                    name,
                    section[
                        "btts"
                    ].get(
                        name
                    ),
                )
            )

        for name in (
            "MARKET_COMMON_M13",
            "M2B_COMMON_M13",
            "M16E_COMMON_M13",
            "M13U_COMMON",
        ):
            if name in section[
                "btts"
            ]:
                lines.append(
                    metric_text(
                        name,
                        section[
                            "btts"
                        ][name],
                    )
                )

        lines += [
            "",
            "BTTS DELTA",
            (
                "negative LL/BR = "
                "challenger improvement"
            ),
        ]

        for name, item in (
            section[
                "deltas"
            ].items()
        ):
            if item is None:
                lines.append(
                    f"{name}: n/a"
                )
            else:
                lines.append(
                    f"{name}: "
                    f"LL={item['logloss']:+.6f} "
                    f"BR={item['brier']:+.6f}"
                )

        lines += [
            "",
            "TOTALS COHERENCE",
        ]

        for line in TARGET_LINES:
            item = section[
                "totals"
            ].get(
                str(line)
            )

            if item is None:
                continue

            lines.append(
                f"O/U {line}"
            )

            for name in (
                "MARKET",
                "JOINT",
                "M16E",
            ):
                lines.append(
                    "  "
                    + metric_text(
                        name,
                        item[name],
                    )
                )

            lines.append(
                "  JOINT-M16E max |Δp|="
                f"{item['joint_m16e_max_abs_probability_gap']:.12f}"
            )

    lines += [
        "",
        "=" * 100,
        "INTERPRETATION CONTRACT",
        "=" * 100,
        (
            "This is an architecture benchmark only."
        ),
        (
            "No parameter was fit or selected."
        ),
        (
            "Post-cutoff data are already seen and "
            "are descriptive, not fresh validation."
        ),
        (
            "No promotion, freeze, threshold or "
            "product decision is automatic."
        ),
    ]

    return "\n".join(
        lines
    )


class Command(BaseCommand):
    help = (
        "Run parameter-free M16E Goal Split "
        "Baseline v0 research benchmark."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        for path in (
            INVENTORY,
            MANIFEST,
            M2B_REPLAY,
        ):
            if not path.is_file():
                raise CommandError(
                    f"Missing M16E input: {path}"
                )

        # Validates market-audit manifest + source hashes.
        btts_rows, _manifest = (
            read_inventory(
                INVENTORY,
                MANIFEST,
            )
        )

        btts_pairs, btts_quality = (
            paired_market(
                btts_rows
            )
        )

        raw_inventory = (
            read_gzip_jsonl(
                INVENTORY
            )
        )

        totals_rows = [
            row
            for row in raw_inventory
            if (
                row.get(
                    "market_family"
                )
                == "TOTAL_GOALS"
                and row.get(
                    "phase"
                )
                == "historical"
                and row.get(
                    "pre_match_valid"
                )
                is True
            )
        ]

        totals_by_line = {
            line: {
                int(
                    pair[
                        "match_id"
                    ]
                ): pair
                for pair in (
                    pair_two_way_market(
                        totals_rows,
                        line,
                    )
                )
            }
            for line in TARGET_LINES
        }

        complete_totals = set.intersection(
            *(
                set(
                    totals_by_line[
                        line
                    ]
                )
                for line in TARGET_LINES
            )
        )

        replay_rows = (
            read_gzip_jsonl(
                M2B_REPLAY
            )
        )

        replay = {}

        for row in replay_rows:
            mid = int(
                row["match_id"]
            )

            if mid in replay:
                raise CommandError(
                    "Duplicate M2B replay match"
                )

            replay[mid] = row

        m13 = (
            m13_yes_probabilities()
        )

        candidate_ids = (
            complete_totals
            & set(btts_pairs)
            & set(replay)
        )

        matches = {
            row["id"]: row
            for row in (
                Match.objects
                .filter(
                    id__in=candidate_ids,
                    status="finished",
                    home_score__isnull=False,
                    away_score__isnull=False,
                )
                .values(
                    "id",
                    "start_timestamp",
                    "home_score",
                    "away_score",
                )
            )
        }

        quality = Counter()
        output_rows = []

        for mid in sorted(
            candidate_ids
        ):
            match = matches.get(
                mid
            )

            if match is None:
                quality[
                    "missing_finished_match"
                ] += 1
                continue

            total_pairs = {
                line: totals_by_line[
                    line
                ][mid]
                for line in TARGET_LINES
            }

            btts = btts_pairs[mid]
            rp = replay[mid]

            kickoff = (
                match[
                    "start_timestamp"
                ].isoformat()
            )

            kickoff_values = {
                kickoff,
                str(
                    rp["kickoff"]
                ),
                str(
                    btts[
                        "YES"
                    ][
                        "kickoff"
                    ]
                ),
                *(
                    str(
                        total_pairs[
                            line
                        ][
                            "over"
                        ][
                            "kickoff"
                        ]
                    )
                    for line in TARGET_LINES
                ),
            }

            if len(
                kickoff_values
            ) != 1:
                quality[
                    "kickoff_mismatch"
                ] += 1
                continue

            market_probabilities = {
                line: float(
                    total_pairs[
                        line
                    ][
                        "market_probability_over"
                    ]
                )
                for line in TARGET_LINES
            }

            market_lambda = (
                joint_market_lambda(
                    market_probabilities
                )
            )

            lh_m2b = float(
                rp[
                    "m2b_lambda_home"
                ]
            )

            la_m2b = float(
                rp[
                    "m2b_lambda_away"
                ]
            )

            lh_m16e, la_m16e = (
                hybrid_lambdas(
                    market_lambda,
                    lh_m2b,
                    la_m2b,
                )
            )

            p_m2b = (
                m2b_btts_yes(
                    lh_m2b,
                    la_m2b,
                )
            )

            p_m16e = (
                m16e_btts_yes(
                    market_lambda,
                    lh_m2b,
                    la_m2b,
                )
            )

            home_goals = int(
                match["home_score"]
            )

            away_goals = int(
                match["away_score"]
            )

            total_goals = (
                home_goals
                + away_goals
            )

            row = {
                "schema_version": 1,
                "experiment": EXPERIMENT,
                "match_id": mid,
                "kickoff": kickoff,
                "home_goals": (
                    home_goals
                ),
                "away_goals": (
                    away_goals
                ),
                "total_goals": (
                    total_goals
                ),
                "btts_hit": int(
                    home_goals > 0
                    and away_goals > 0
                ),
                "market_lambda": (
                    float(
                        market_lambda
                    )
                ),
                "m2b_lambda_home": (
                    lh_m2b
                ),
                "m2b_lambda_away": (
                    la_m2b
                ),
                "m2b_lambda_total": (
                    lh_m2b
                    + la_m2b
                ),
                "m2b_home_share": (
                    lh_m2b
                    / (
                        lh_m2b
                        + la_m2b
                    )
                ),
                "m16e_lambda_home": (
                    lh_m16e
                ),
                "m16e_lambda_away": (
                    la_m16e
                ),
                "m16e_lambda_total": (
                    lh_m16e
                    + la_m16e
                ),
                "market_btts_yes": (
                    float(
                        btts[
                            "p_yes"
                        ]
                    )
                ),
                "m2b_btts_yes": (
                    p_m2b
                ),
                "m16e_btts_yes": (
                    p_m16e
                ),
                "m13u_btts_yes": (
                    m13.get(
                        mid
                    )
                ),
            }

            for line in TARGET_LINES:
                suffix = str(
                    line
                ).replace(
                    ".",
                    ""
                )

                native = float(
                    market_probabilities[
                        line
                    ]
                )

                joint = float(
                    poisson_over(
                        market_lambda,
                        line,
                    )
                )

                # Same total lambda by construction.
                m16e_total = float(
                    poisson_over(
                        lh_m16e
                        + la_m16e,
                        line,
                    )
                )

                row[
                    f"market_over_{suffix}"
                ] = native

                row[
                    f"joint_over_{suffix}"
                ] = joint

                row[
                    f"m16e_over_{suffix}"
                ] = m16e_total

                row[
                    f"over_{suffix}_hit"
                ] = int(
                    total_goals > line
                )

            output_rows.append(
                row
            )

        output_rows.sort(
            key=lambda row: (
                row["kickoff"],
                row["match_id"],
            )
        )

        cutoff = (
            datetime.fromisoformat(
                TRAINING_CUTOFF
            )
        )

        pre = [
            row
            for row in output_rows
            if datetime.fromisoformat(
                row["kickoff"]
            ) < cutoff
        ]

        post = [
            row
            for row in output_rows
            if datetime.fromisoformat(
                row["kickoff"]
            ) >= cutoff
        ]

        report = {
            "experiment": EXPERIMENT,
            "warning": (
                "RETROSPECTIVE ARCHITECTURE "
                "BENCHMARK / NOT FRESH VALIDATION"
            ),
            "training": False,
            "learned_parameters": 0,
            "prospective_freeze": False,
            "product_use": False,
            "official_picks_unchanged": True,
            "cutoff": (
                TRAINING_CUTOFF
            ),
            "architecture": {
                "total_state": (
                    "JOINT market latent "
                    "Poisson lambda"
                ),
                "goal_balance": (
                    "M2B lambda_home / "
                    "(lambda_home + lambda_away)"
                ),
                "btts": (
                    "independent Poisson derived "
                    "from re-scaled home/away lambdas"
                ),
            },
            "coverage": {
                "raw_inventory_rows": (
                    len(
                        raw_inventory
                    )
                ),
                "historical_btts_rows": (
                    len(
                        btts_rows
                    )
                ),
                "complete_btts_matches": (
                    len(
                        btts_pairs
                    )
                ),
                "historical_totals_rows": (
                    len(
                        totals_rows
                    )
                ),
                "complete_totals_15": (
                    len(
                        totals_by_line[
                            1.5
                        ]
                    )
                ),
                "complete_totals_25": (
                    len(
                        totals_by_line[
                            2.5
                        ]
                    )
                ),
                "complete_totals_35": (
                    len(
                        totals_by_line[
                            3.5
                        ]
                    )
                ),
                "complete_three_line_totals": (
                    len(
                        complete_totals
                    )
                ),
                "m2b_replay_matches": (
                    len(
                        replay
                    )
                ),
                "candidate_intersection": (
                    len(
                        candidate_ids
                    )
                ),
                "usable_matches": (
                    len(
                        output_rows
                    )
                ),
                "pre_cutoff_matches": (
                    len(pre)
                ),
                "post_cutoff_matches": (
                    len(post)
                ),
                "m13u_exact_overlap": sum(
                    row.get(
                        "m13u_btts_yes"
                    )
                    is not None
                    for row in output_rows
                ),
                "quality": dict(
                    quality
                ),
                "btts_pair_quality": (
                    btts_quality
                ),
            },
            "pre_cutoff_development": (
                score_rows(pre)
            ),
            "post_cutoff_seen_descriptive": (
                score_rows(post)
            ),
            "all_overlap_descriptive": (
                score_rows(
                    output_rows
                )
            ),
        }

        OUTPUT.mkdir(
            parents=True,
            exist_ok=True,
        )

        atomic_json(
            OUTPUT
            / REPORT_JSON,
            report,
        )

        write_gzip_jsonl(
            OUTPUT
            / ROWS_FILE,
            output_rows,
        )

        text = report_text(
            report
        )

        (
            OUTPUT
            / REPORT_TXT
        ).write_text(
            text + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
