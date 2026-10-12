from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path


EXPERIMENT = "candidate_matrix_v2_feature_expansion_v1"
SCHEMA_VERSION = 1

FREEZE = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "candidate_matrix_v2_training_freeze_v1"
)

FEATURES = FREEZE / "features.jsonl.gz"
TARGETS = FREEZE / "targets.jsonl.gz"
FREEZE_MANIFEST = FREEZE / "freeze.json"

X1_SOURCE = Path(
    "artifacts/model_lab/"
    "m10_v2_market_first/"
    "api_football_t24_m10v2_experts_causal6h.jsonl"
)

M16D_SOURCE = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_shadow_v1/"
    "prospective_candidates.jsonl"
)

M13_SOURCE = Path(
    "artifacts/model_arena/"
    "btts_m13_v1/"
    "prospective_candidates.jsonl"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "feature_expansion_v1"
)

OUTPUT = ROOT / "enriched_features.jsonl.gz"
REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"


X1_FIELDS = (
    "v091_p_home",
    "v091_p_draw",
    "v091_p_away",

    "m2b",
    "m3b",
    "m4",
    "m5",
    "m6",

    "all5_avg",
    "fp3_avg",
    "rich_avg",

    "market_p_home",
    "market_p_draw",
    "market_p_away",

    "edge_home",
    "edge_draw",
    "edge_away",
    "max_abs_edge",

    "dispersion_home",
    "dispersion_draw",
    "dispersion_away",

    "range_home",
    "range_draw",
    "range_away",

    "median_overround",
    "source_age_hours",
    "m10v2_rich_eligible",
)


M16D_FIELDS = (
    "m16d_over_15",
    "m16d_over_25",
    "m16d_over_35",

    "joint_over_15",
    "joint_over_25",
    "joint_over_35",

    "m2b_over_15",
    "m2b_over_25",
    "m2b_over_35",

    "market_over_15",
    "market_over_25",
    "market_over_35",

    "m16d_lambda",
    "market_lambda",
    "log_market_lambda",

    "market_lambda_curvature",
    "market_lambda_spread",

    "m2b_lambda_home",
    "m2b_lambda_away",
    "m2b_lambda_balance",
    "m2b_log_lambda_ratio",

    "bookmaker_count_15",
    "bookmaker_count_25",
    "bookmaker_count_35",
)


M13_FIELDS = (
    "m13u_probability",
    "m13u_logit_correction",

    "m2b_btts_probability",
    "market_probability",

    "m2b_lambda_home",
    "m2b_lambda_away",

    "predicted_ev",
    "bookmaker_count",
    "median_odds",
    "best_odds",
)


def sha256(path):
    h = hashlib.sha256()

    with open(path, "rb") as f:
        while True:
            chunk = f.read(
                1024 * 1024
            )

            if not chunk:
                break

            h.update(chunk)

    return h.hexdigest()


def read_jsonl(path):
    opener = (
        gzip.open
        if path.suffix == ".gz"
        else open
    )

    with opener(
        path,
        "rt",
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def write_jsonl_gz(
    path,
    rows,
):
    tmp = Path(
        str(path) + ".tmp"
    )

    with gzip.open(
        tmp,
        "wt",
        encoding="utf-8",
    ) as f:
        for row in rows:
            f.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )

    tmp.replace(path)


def verify_freeze():
    manifest = json.loads(
        FREEZE_MANIFEST.read_text(
            encoding="utf-8"
        )
    )

    for name, info in (
        manifest["files"].items()
    ):
        path = FREEZE / name

        actual = sha256(path)

        if actual != info["sha256"]:
            raise RuntimeError(
                "Frozen input changed: "
                f"{name}"
            )

    return manifest


def pick_fields(
    row,
    fields,
):
    return {
        field:
            row.get(field)
        for field in fields
    }


def x1_index():
    result = {}

    for row in read_jsonl(
        X1_SOURCE
    ):
        key = (
            int(row["match_id"]),
            int(row["snapshot_id"]),
        )

        if key in result:
            raise RuntimeError(
                f"Duplicate X1 key: {key}"
            )

        result[key] = row

    return result


def m16d_index():
    result = {}

    for row in read_jsonl(
        M16D_SOURCE
    ):
        key = (
            int(row["match_id"]),
            int(row["snapshot_id"]),
        )

        if key in result:
            raise RuntimeError(
                f"Duplicate M16D key: {key}"
            )

        result[key] = row

    return result


def m13_index():
    grouped = defaultdict(dict)

    for row in read_jsonl(
        M13_SOURCE
    ):
        key = (
            int(row["match_id"]),
            int(row["snapshot_id"]),
        )

        side = str(
            row["outcome"]
        ).upper()

        if side in grouped[key]:
            raise RuntimeError(
                "Duplicate M13 side: "
                f"{key} {side}"
            )

        grouped[key][side] = row

    return grouped


def run():
    manifest = verify_freeze()

    features = read_jsonl(
        FEATURES
    )

    x1 = x1_index()
    m16d = m16d_index()
    m13 = m13_index()

    counters = Counter()
    output = []

    field_coverage = Counter()

    for feature in features:
        match_id = int(
            feature["match_id"]
        )

        models = feature[
            "models"
        ]

        x1_snapshot = int(
            models[
                "1X2"
            ][
                "snapshot_id"
            ]
        )

        ou_snapshot = int(
            models[
                "OU25"
            ][
                "snapshot_id"
            ]
        )

        btts_snapshot = int(
            models[
                "BTTS"
            ][
                "snapshot_id"
            ]
        )

        xrow = x1.get(
            (
                match_id,
                x1_snapshot,
            )
        )

        orow = m16d.get(
            (
                match_id,
                ou_snapshot,
            )
        )

        brows = m13.get(
            (
                match_id,
                btts_snapshot,
            )
        )

        if xrow is None:
            counters[
                "missing_x1_snapshot"
            ] += 1
            continue

        if orow is None:
            counters[
                "missing_m16d_snapshot"
            ] += 1
            continue

        if not brows:
            counters[
                "missing_m13_snapshot"
            ] += 1
            continue

        if set(
            brows
        ) != {
            "YES",
            "NO",
        }:
            counters[
                "incomplete_m13_pair"
            ] += 1
            continue

        enriched = {
            **feature,

            "feature_expansion": {
                "schema_version":
                    SCHEMA_VERSION,

                "x1": pick_fields(
                    xrow,
                    X1_FIELDS,
                ),

                "ou25": pick_fields(
                    orow,
                    M16D_FIELDS,
                ),

                "btts": {
                    "YES":
                        pick_fields(
                            brows["YES"],
                            M13_FIELDS,
                        ),

                    "NO":
                        pick_fields(
                            brows["NO"],
                            M13_FIELDS,
                        ),
                },
            },
        }

        for namespace, values in (
            (
                "x1",
                enriched[
                    "feature_expansion"
                ][
                    "x1"
                ],
            ),
            (
                "ou25",
                enriched[
                    "feature_expansion"
                ][
                    "ou25"
                ],
            ),
        ):
            for key, value in (
                values.items()
            ):
                if value is not None:
                    field_coverage[
                        f"{namespace}.{key}"
                    ] += 1

        for side in (
            "YES",
            "NO",
        ):
            for key, value in (
                enriched[
                    "feature_expansion"
                ][
                    "btts"
                ][side].items()
            ):
                if value is not None:
                    field_coverage[
                        f"btts.{side}.{key}"
                    ] += 1

        output.append(
            enriched
        )

    if counters:
        raise RuntimeError(
            "Feature expansion lineage "
            f"failure: {dict(counters)}"
        )

    if len(output) != len(features):
        raise RuntimeError(
            "Feature expansion changed "
            "training population"
        )

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_jsonl_gz(
        OUTPUT,
        output,
    )

    report = {
        "schema_version":
            SCHEMA_VERSION,

        "experiment":
            EXPERIMENT,

        "source_freeze":
            {
                "frozen_at":
                    manifest["frozen_at"],

                "features_sha256":
                    manifest[
                        "files"
                    ][
                        "features.jsonl.gz"
                    ][
                        "sha256"
                    ],
            },

        "population": {
            "input_rows":
                len(features),

            "output_rows":
                len(output),

            "preserved":
                len(features)
                == len(output),
        },

        "integrity": {
            "missing_x1_snapshot":
                0,

            "missing_m16d_snapshot":
                0,

            "missing_m13_snapshot":
                0,

            "incomplete_m13_pair":
                0,

            "status":
                "PASS",
        },

        "coverage": {
            key: {
                "n":
                    count,

                "rate":
                    count / len(output)
                    if output
                    else 0.0,
            }
            for key, count
            in sorted(
                field_coverage.items()
            )
        },

        "output": {
            "path":
                str(OUTPUT),

            "sha256":
                None,
        },
    }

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

    # Hash after artifact exists.
    report[
        "output"
    ][
        "sha256"
    ] = sha256(
        OUTPUT
    )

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

    lines = [
        (
            "MAGICSCORE CANDIDATE MATRIX v2 "
            "— FEATURE EXPANSION v1"
        ),
        "=" * 96,
        "",
        (
            f"Input rows:  "
            f"{len(features)}"
        ),
        (
            f"Output rows: "
            f"{len(output)}"
        ),
        "Population preserved: YES",
        "",
        "INTEGRITY",
        "missing_x1_snapshot:    0",
        "missing_m16d_snapshot:  0",
        "missing_m13_snapshot:   0",
        "incomplete_m13_pair:    0",
        "STATUS: PASS",
        "",
        "FIELD COVERAGE",
    ]

    for key, item in sorted(
        report[
            "coverage"
        ].items()
    ):
        lines.append(
            f"{key:<42} "
            f"{item['n']:>4}/"
            f"{len(output)} "
            f"{item['rate']:7.2%}"
        )

    lines.extend(
        [
            "",
            "OUTPUT SHA256",
            report[
                "output"
            ][
                "sha256"
            ],
        ]
    )

    REPORT_TXT.write_text(
        "\n".join(lines)
        + "\n",
        encoding="utf-8",
    )

    return report
