import gzip
import json
from pathlib import Path

import numpy as np


ROOT = Path("artifacts/model_arena/v1")

FILES = {
    "M1": ROOT / "development_m1_elo_logistic_predictions.jsonl.gz",
    "M2b": ROOT / "development_m2b_poisson_context_predictions.jsonl.gz",
    "M3b": ROOT / "development_m3b_direct_hgb_context_predictions.jsonl.gz",
}

THRESHOLDS = (
    0.70,
    0.75,
    0.80,
    0.85,
    0.90,
    0.92,
    0.94,
    0.95,
)

MAD_LIMITS = (
    0.01,
    0.02,
    0.03,
    0.05,
)


def load(path):
    rows = {}

    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)

            p = np.asarray(
                [
                    row["p_home"],
                    row["p_draw"],
                    row["p_away"],
                ],
                dtype=float,
            )

            rows[int(row["match_id"])] = {
                "actual": int(row["actual_outcome"]),
                "p": p,
                "pred": int(np.argmax(p)),
                "conf": float(np.max(p)),
            }

    return rows


models = {
    name: load(path)
    for name, path in FILES.items()
}

ids = sorted(
    set.intersection(
        *[
            set(rows)
            for rows in models.values()
        ]
    )
)


def evaluate(match_ids, predictor):
    if not match_ids:
        return None

    correct = 0
    missed_draw = 0
    wrong_side = 0
    false_draw = 0

    actual_draws = 0
    confidences = []

    for match_id in match_ids:
        actual, pred, confidence = predictor(
            match_id
        )

        confidences.append(
            confidence
        )

        if actual == 1:
            actual_draws += 1

        if pred == actual:
            correct += 1
        elif actual == 1 and pred != 1:
            missed_draw += 1
        elif (
            actual in (0, 2)
            and pred in (0, 2)
            and pred != actual
        ):
            wrong_side += 1
        elif (
            pred == 1
            and actual != 1
        ):
            false_draw += 1

    n = len(match_ids)
    errors = n - correct

    return {
        "n": n,
        "acc": correct / n,
        "mean_conf": float(
            np.mean(confidences)
        ),
        "draw_rate": (
            actual_draws / n
        ),
        "missed_draw": missed_draw,
        "wrong_side": wrong_side,
        "false_draw": false_draw,
        "missed_draw_pct_errors": (
            missed_draw / errors
            if errors
            else 0.0
        ),
    }


def print_result(label, result):
    if result is None:
        print(
            f"{label:42s} N=0"
        )
        return

    print(
        f"{label:42s} "
        f"N={result['n']:6d} "
        f"ACC={result['acc']*100:6.2f}% "
        f"CONF={result['mean_conf']*100:6.2f}% "
        f"DRAW={result['draw_rate']*100:5.2f}% "
        f"MISS-D={result['missed_draw']:5d} "
        f"WRONG-HA={result['wrong_side']:5d}"
    )


def model_predictor(name):
    def predictor(match_id):
        row = models[name][match_id]

        return (
            row["actual"],
            row["pred"],
            row["conf"],
        )

    return predictor


def average_predictor(names):
    def predictor(match_id):
        probability = np.mean(
            [
                models[name][match_id]["p"]
                for name in names
            ],
            axis=0,
        )

        actual = models[
            names[0]
        ][match_id]["actual"]

        return (
            actual,
            int(np.argmax(probability)),
            float(np.max(probability)),
        )

    return predictor


print("=" * 120)
print("MAGICSCORE MODEL ARENA — CHECKPOINT #2")
print("CONSENSUS × CONFIDENCE")
print("=" * 120)

print()
print("Paired matches:", len(ids))


# ------------------------------------------------------------
# 1. M2b + M3b consensus
# ------------------------------------------------------------

print()
print("=" * 120)
print("M2b + M3b CONSENSUS")
print("=" * 120)

pair_consensus = [
    match_id
    for match_id in ids
    if (
        models["M2b"][match_id]["pred"]
        == models["M3b"][match_id]["pred"]
    )
]

pair_predictor = average_predictor(
    ["M2b", "M3b"]
)

print_result(
    "All consensus",
    evaluate(
        pair_consensus,
        pair_predictor,
    ),
)

for threshold in THRESHOLDS:
    selected = [
        match_id
        for match_id in pair_consensus
        if min(
            models["M2b"][match_id]["conf"],
            models["M3b"][match_id]["conf"],
        )
        >= threshold
    ]

    print_result(
        f"Consensus + both >= {threshold:.2f}",
        evaluate(
            selected,
            pair_predictor,
        ),
    )


# ------------------------------------------------------------
# 2. Three-way consensus
# ------------------------------------------------------------

print()
print("=" * 120)
print("M1 + M2b + M3b THREE-WAY CONSENSUS")
print("=" * 120)

triple_consensus = [
    match_id
    for match_id in ids
    if len(
        {
            models["M1"][match_id]["pred"],
            models["M2b"][match_id]["pred"],
            models["M3b"][match_id]["pred"],
        }
    )
    == 1
]

triple_predictor = average_predictor(
    ["M1", "M2b", "M3b"]
)

print_result(
    "All three agree",
    evaluate(
        triple_consensus,
        triple_predictor,
    ),
)

for threshold in THRESHOLDS:
    selected = [
        match_id
        for match_id in triple_consensus
        if min(
            models["M1"][match_id]["conf"],
            models["M2b"][match_id]["conf"],
            models["M3b"][match_id]["conf"],
        )
        >= threshold
    ]

    print_result(
        f"3-way + all >= {threshold:.2f}",
        evaluate(
            selected,
            triple_predictor,
        ),
    )


# ------------------------------------------------------------
# 3. Probability-distance filter
# ------------------------------------------------------------

print()
print("=" * 120)
print("M2b + M3b AGREEMENT STRENGTH")
print("=" * 120)

for threshold in (
    0.75,
    0.80,
    0.85,
    0.90,
):
    print()
    print(
        f"Minimum confidence = {threshold:.2f}"
    )

    base = [
        match_id
        for match_id in pair_consensus
        if min(
            models["M2b"][match_id]["conf"],
            models["M3b"][match_id]["conf"],
        )
        >= threshold
    ]

    for mad_limit in MAD_LIMITS:
        selected = []

        for match_id in base:
            p2 = models[
                "M2b"
            ][match_id]["p"]

            p3 = models[
                "M3b"
            ][match_id]["p"]

            mad = float(
                np.mean(
                    np.abs(p2 - p3)
                )
            )

            if mad <= mad_limit:
                selected.append(
                    match_id
                )

        print_result(
            f"  MAD <= {mad_limit:.02f}",
            evaluate(
                selected,
                pair_predictor,
            ),
        )


# ------------------------------------------------------------
# 4. High-confidence error taxonomy
# ------------------------------------------------------------

print()
print("=" * 120)
print("HIGH-CONFIDENCE ERROR TAXONOMY")
print("=" * 120)

for model_name in (
    "M2b",
    "M3b",
):
    print()
    print(model_name)

    for threshold in (
        0.80,
        0.85,
        0.90,
    ):
        selected = [
            match_id
            for match_id in ids
            if (
                models[
                    model_name
                ][match_id]["conf"]
                >= threshold
            )
        ]

        result = evaluate(
            selected,
            model_predictor(
                model_name
            ),
        )

        print_result(
            f">= {threshold:.2f}",
            result,
        )

        if result and result["n"]:
            errors = (
                result["n"]
                - round(
                    result["acc"]
                    * result["n"]
                )
            )

            if errors > 0:
                print(
                    " " * 6
                    + "missed draws among errors: "
                    + f"{result['missed_draw_pct_errors']*100:.2f}%"
                )


# ------------------------------------------------------------
# 5. Disagreement risk
# ------------------------------------------------------------

print()
print("=" * 120)
print("M2b / M3b DISAGREEMENT RISK")
print("=" * 120)

disagree = [
    match_id
    for match_id in ids
    if (
        models["M2b"][match_id]["pred"]
        != models["M3b"][match_id]["pred"]
    )
]

print_result(
    "M2b on disagreement",
    evaluate(
        disagree,
        model_predictor("M2b"),
    ),
)

print_result(
    "M3b on disagreement",
    evaluate(
        disagree,
        model_predictor("M3b"),
    ),
)

for threshold in (
    0.60,
    0.70,
    0.80,
):
    selected = [
        match_id
        for match_id in disagree
        if max(
            models["M2b"][match_id]["conf"],
            models["M3b"][match_id]["conf"],
        )
        >= threshold
    ]

    print()
    print(
        f"At least one model >= {threshold:.2f}"
    )

    print_result(
        "  M2b",
        evaluate(
            selected,
            model_predictor("M2b"),
        ),
    )

    print_result(
        "  M3b",
        evaluate(
            selected,
            model_predictor("M3b"),
        ),
    )

print()
print("DONE")
