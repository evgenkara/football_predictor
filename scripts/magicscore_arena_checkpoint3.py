import gzip
import json
from pathlib import Path

import numpy as np


ROOT = Path("artifacts/model_arena/v1")

FILES = {
    "M2b": ROOT / "development_m2b_poisson_context_predictions.jsonl.gz",
    "M3b": ROOT / "development_m3b_direct_hgb_context_predictions.jsonl.gz",
    "M4": ROOT / "development_m4_two_stage_predictions.jsonl.gz",
}

CONF_THRESHOLDS = (
    0.80,
    0.85,
    0.90,
    0.92,
    0.94,
)

DRAW_LIMITS = (
    0.10,
    0.12,
    0.15,
    0.18,
    0.20,
    0.22,
    0.25,
    0.30,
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
        *[set(rows) for rows in models.values()]
    )
)


def evaluate(match_ids):
    if not match_ids:
        return None

    correct = 0
    draws = 0
    missed_draws = 0
    wrong_side = 0

    for match_id in match_ids:
        m2 = models["M2b"][match_id]
        m3 = models["M3b"][match_id]

        # Consensus guarantees identical argmax.
        prediction = m2["pred"]
        actual = m2["actual"]

        if actual == 1:
            draws += 1

        if prediction == actual:
            correct += 1
        elif actual == 1:
            missed_draws += 1
        elif (
            prediction in (0, 2)
            and actual in (0, 2)
        ):
            wrong_side += 1

    n = len(match_ids)
    errors = n - correct

    return {
        "n": n,
        "correct": correct,
        "errors": errors,
        "accuracy": correct / n,
        "draw_rate": draws / n,
        "missed_draws": missed_draws,
        "wrong_side": wrong_side,
    }


def print_row(label, result, original_n=None):
    if result is None:
        print(f"{label:37s} N=0")
        return

    retention = (
        result["n"] / original_n
        if original_n
        else 1.0
    )

    print(
        f"{label:37s} "
        f"N={result['n']:5d} "
        f"retain={retention*100:6.2f}% "
        f"ACC={result['accuracy']*100:6.2f}% "
        f"DRAW={result['draw_rate']*100:5.2f}% "
        f"MISS-D={result['missed_draws']:4d} "
        f"WRONG-HA={result['wrong_side']:4d}"
    )


print("=" * 115)
print("MAGICSCORE MODEL ARENA — CHECKPOINT #3")
print("M4 DRAW-RISK VETO")
print("=" * 115)
print()
print("Paired matches:", len(ids))


# ----------------------------------------------------------------------
# 1. Is M4 P(D) actually higher on problematic matches?
# ----------------------------------------------------------------------

print()
print("=" * 115)
print("M4 DRAW-RISK DISTRIBUTION")
print("=" * 115)

categories = {
    "actual draw": [],
    "actual non-draw": [],
    "M2b/M3b correct": [],
    "M2b/M3b wrong": [],
    "consensus missed draw": [],
    "consensus wrong H/A": [],
}

for match_id in ids:
    m2 = models["M2b"][match_id]
    m3 = models["M3b"][match_id]
    m4 = models["M4"][match_id]

    p_draw = float(m4["p"][1])
    actual = m2["actual"]

    if actual == 1:
        categories["actual draw"].append(p_draw)
    else:
        categories["actual non-draw"].append(p_draw)

    if m2["pred"] == m3["pred"]:
        if m2["pred"] == actual:
            categories["M2b/M3b correct"].append(p_draw)
        else:
            categories["M2b/M3b wrong"].append(p_draw)

            if actual == 1:
                categories[
                    "consensus missed draw"
                ].append(p_draw)
            elif (
                actual in (0, 2)
                and m2["pred"] in (0, 2)
            ):
                categories[
                    "consensus wrong H/A"
                ].append(p_draw)


for name, values in categories.items():
    values = np.asarray(values, dtype=float)

    if not len(values):
        continue

    print(
        f"{name:24s} "
        f"N={len(values):6d} "
        f"mean={np.mean(values):.4f} "
        f"p25={np.quantile(values, .25):.4f} "
        f"median={np.quantile(values, .50):.4f} "
        f"p75={np.quantile(values, .75):.4f} "
        f"p90={np.quantile(values, .90):.4f}"
    )


# ----------------------------------------------------------------------
# 2. High confidence consensus + M4 draw veto
# ----------------------------------------------------------------------

print()
print("=" * 115)
print("CONSENSUS + M4 DRAW VETO")
print("=" * 115)

for confidence in CONF_THRESHOLDS:
    base = [
        match_id
        for match_id in ids
        if (
            models["M2b"][match_id]["pred"]
            == models["M3b"][match_id]["pred"]
            and models["M2b"][match_id]["conf"]
            >= confidence
            and models["M3b"][match_id]["conf"]
            >= confidence
        )
    ]

    base_result = evaluate(base)

    print()
    print(f"Minimum M2b/M3b confidence: {confidence:.2f}")
    print_row(
        "BASE",
        base_result,
        len(base),
    )

    for draw_limit in DRAW_LIMITS:
        selected = [
            match_id
            for match_id in base
            if models["M4"][match_id]["p"][1]
            <= draw_limit
        ]

        print_row(
            f"M4 P(D) <= {draw_limit:.2f}",
            evaluate(selected),
            len(base),
        )


# ----------------------------------------------------------------------
# 3. Veto efficiency
# ----------------------------------------------------------------------

print()
print("=" * 115)
print("VETO EFFICIENCY")
print("=" * 115)

for confidence in (
    0.80,
    0.85,
    0.90,
):
    base = [
        match_id
        for match_id in ids
        if (
            models["M2b"][match_id]["pred"]
            == models["M3b"][match_id]["pred"]
            and models["M2b"][match_id]["conf"]
            >= confidence
            and models["M3b"][match_id]["conf"]
            >= confidence
        )
    ]

    print()
    print(f"Confidence >= {confidence:.2f}")

    for draw_limit in DRAW_LIMITS:
        removed = [
            match_id
            for match_id in base
            if models["M4"][match_id]["p"][1]
            > draw_limit
        ]

        if not removed:
            continue

        removed_errors = 0
        removed_draw_errors = 0
        removed_winners = 0

        for match_id in removed:
            m2 = models["M2b"][match_id]

            if m2["pred"] == m2["actual"]:
                removed_winners += 1
            else:
                removed_errors += 1

                if m2["actual"] == 1:
                    removed_draw_errors += 1

        print(
            f"P(D)>{draw_limit:.2f} "
            f"removed={len(removed):4d} "
            f"errors={removed_errors:4d} "
            f"winners={removed_winners:4d} "
            f"error-rate={removed_errors/len(removed)*100:6.2f}% "
            f"draw-errors={removed_draw_errors:4d}"
        )


# ----------------------------------------------------------------------
# 4. M4 itself: high-confidence curve
# ----------------------------------------------------------------------

print()
print("=" * 115)
print("M4 OWN HIGH-CONFIDENCE PERFORMANCE")
print("=" * 115)

for threshold in (
    0.70,
    0.75,
    0.80,
    0.85,
    0.90,
    0.92,
    0.94,
):
    selected = [
        match_id
        for match_id in ids
        if models["M4"][match_id]["conf"] >= threshold
    ]

    if not selected:
        print(
            f"M4 >= {threshold:.2f}: N=0"
        )
        continue

    correct = sum(
        models["M4"][match_id]["pred"]
        == models["M4"][match_id]["actual"]
        for match_id in selected
    )

    print(
        f"M4 >= {threshold:.2f}: "
        f"N={len(selected):5d} "
        f"ACC={correct/len(selected)*100:6.2f}% "
        f"coverage={len(selected)/len(ids)*100:6.2f}%"
    )

print()
print("DONE")
