import gzip
import json
import math
from pathlib import Path

import numpy as np

ROOT = Path("artifacts/model_arena/v1")

MODELS = {
    "M1 Elo": "development_m1_elo_logistic_predictions.jsonl.gz",
    "M2 Poisson FP2": "development_m2_poisson_predictions.jsonl.gz",
    "M2b Poisson FP3": "development_m2b_poisson_context_predictions.jsonl.gz",
    "M3 HGB FP2": "development_m3_direct_hgb_predictions.jsonl.gz",
    "M3b HGB FP3": "development_m3b_direct_hgb_context_predictions.jsonl.gz",
}

TOP_FRACTIONS = (
    1.00,
    0.50,
    0.25,
    0.10,
    0.05,
    0.02,
    0.01,
)


def load(path):
    rows = {}

    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)

            probabilities = np.asarray(
                [
                    row["p_home"],
                    row["p_draw"],
                    row["p_away"],
                ],
                dtype=float,
            )

            actual = int(row["actual_outcome"])
            predicted = int(np.argmax(probabilities))

            rows[int(row["match_id"])] = {
                "match_id": int(row["match_id"]),
                "kickoff": row["kickoff"],
                "actual": actual,
                "predicted": predicted,
                "p": probabilities,
                "confidence": float(np.max(probabilities)),
                "correct": predicted == actual,
            }

    return rows


def logloss(row):
    return -math.log(
        max(
            float(row["p"][row["actual"]]),
            1e-15,
        )
    )


def brier(row):
    target = np.zeros(3)
    target[row["actual"]] = 1.0

    return float(
        np.sum(
            (row["p"] - target) ** 2
        )
    )


def summary(rows):
    n = len(rows)

    return {
        "n": n,
        "accuracy": np.mean(
            [row["correct"] for row in rows]
        ),
        "confidence": np.mean(
            [row["confidence"] for row in rows]
        ),
        "logloss": np.mean(
            [logloss(row) for row in rows]
        ),
        "brier": np.mean(
            [brier(row) for row in rows]
        ),
    }


models = {
    name: load(ROOT / filename)
    for name, filename in MODELS.items()
}

common_ids = set.intersection(
    *[
        set(rows)
        for rows in models.values()
    ]
)

print("=" * 100)
print("MAGICSCORE MODEL ARENA — CHECKPOINT #1")
print("=" * 100)
print()
print("Common paired matches:", len(common_ids))
print()


# ------------------------------------------------------------------
# 1. Overall leaderboard
# ------------------------------------------------------------------

print("OVERALL")
print("-" * 100)

for name, mapping in models.items():
    rows = [
        mapping[match_id]
        for match_id in common_ids
    ]

    s = summary(rows)

    print(
        f"{name:20s} "
        f"N={s['n']:6d} "
        f"ACC={s['accuracy']*100:6.2f}% "
        f"CONF={s['confidence']*100:6.2f}% "
        f"LL={s['logloss']:.6f} "
        f"BR={s['brier']:.6f}"
    )


# ------------------------------------------------------------------
# 2. Accuracy vs selectivity
# ------------------------------------------------------------------

print()
print("=" * 100)
print("SELECTIVITY CURVE — TOP CONFIDENCE")
print("=" * 100)

for name, mapping in models.items():
    rows = sorted(
        (
            mapping[match_id]
            for match_id in common_ids
        ),
        key=lambda row: row["confidence"],
        reverse=True,
    )

    print()
    print(name)

    for fraction in TOP_FRACTIONS:
        count = max(
            1,
            int(len(rows) * fraction),
        )

        selected = rows[:count]
        s = summary(selected)

        print(
            f"top={fraction*100:6.1f}% "
            f"N={count:6d} "
            f"ACC={s['accuracy']*100:6.2f}% "
            f"CONF={s['confidence']*100:6.2f}% "
            f"LL={s['logloss']:.5f}"
        )


# ------------------------------------------------------------------
# 3. Fixed confidence thresholds
# ------------------------------------------------------------------

print()
print("=" * 100)
print("CONFIDENCE THRESHOLDS")
print("=" * 100)

thresholds = (
    0.55,
    0.60,
    0.65,
    0.70,
    0.75,
    0.80,
    0.85,
    0.90,
)

for name, mapping in models.items():
    print()
    print(name)

    base = [
        mapping[match_id]
        for match_id in common_ids
    ]

    for threshold in thresholds:
        selected = [
            row
            for row in base
            if row["confidence"] >= threshold
        ]

        if not selected:
            print(
                f">={threshold:.2f} N=0"
            )
            continue

        s = summary(selected)

        print(
            f">={threshold:.2f} "
            f"N={s['n']:6d} "
            f"coverage={s['n']/len(base)*100:6.2f}% "
            f"ACC={s['accuracy']*100:6.2f}% "
            f"CONF={s['confidence']*100:6.2f}% "
            f"GAP={(s['accuracy']-s['confidence'])*100:+6.2f}pp"
        )


# ------------------------------------------------------------------
# 4. Error taxonomy
# ------------------------------------------------------------------

print()
print("=" * 100)
print("ERROR TAXONOMY")
print("=" * 100)

for name, mapping in models.items():
    rows = [
        mapping[match_id]
        for match_id in common_ids
    ]

    errors = [
        row
        for row in rows
        if not row["correct"]
    ]

    predicted_non_draw_actual_draw = sum(
        row["predicted"] != 1
        and row["actual"] == 1
        for row in errors
    )

    opposite_side = sum(
        row["predicted"] in (0, 2)
        and row["actual"] in (0, 2)
        and row["predicted"] != row["actual"]
        for row in errors
    )

    predicted_draw_wrong = sum(
        row["predicted"] == 1
        and row["actual"] != 1
        for row in errors
    )

    total = len(errors)

    print()
    print(
        f"{name}: errors={total}"
    )

    if total:
        print(
            "  missed draw:       "
            f"{predicted_non_draw_actual_draw:6d} "
            f"({predicted_non_draw_actual_draw/total*100:5.2f}%)"
        )
        print(
            "  wrong H/A side:    "
            f"{opposite_side:6d} "
            f"({opposite_side/total*100:5.2f}%)"
        )
        print(
            "  false draw choice: "
            f"{predicted_draw_wrong:6d} "
            f"({predicted_draw_wrong/total*100:5.2f}%)"
        )


# ------------------------------------------------------------------
# 5. Complementarity matrix
# ------------------------------------------------------------------

print()
print("=" * 100)
print("COMPLEMENTARITY")
print("=" * 100)

names = list(models)

for i in range(len(names)):
    for j in range(i + 1, len(names)):
        left = names[i]
        right = names[j]

        a = models[left]
        b = models[right]

        both_correct = 0
        only_left = 0
        only_right = 0
        both_wrong = 0

        for match_id in common_ids:
            lc = a[match_id]["correct"]
            rc = b[match_id]["correct"]

            if lc and rc:
                both_correct += 1
            elif lc:
                only_left += 1
            elif rc:
                only_right += 1
            else:
                both_wrong += 1

        n = len(common_ids)

        # Oracle upper bound if either model being correct
        # could somehow be identified perfectly.
        oracle = (
            both_correct
            + only_left
            + only_right
        ) / n

        print(
            f"{left:20s} vs {right:20s} "
            f"onlyL={only_left:6d} "
            f"onlyR={only_right:6d} "
            f"bothWrong={both_wrong:6d} "
            f"oracle={oracle*100:6.2f}%"
        )


# ------------------------------------------------------------------
# 6. M2b vs M3b disagreement subset
# ------------------------------------------------------------------

print()
print("=" * 100)
print("LEADERS — M2b vs M3b")
print("=" * 100)

left_name = "M2b Poisson FP3"
right_name = "M3b HGB FP3"

left = models[left_name]
right = models[right_name]

agree = []
disagree = []

for match_id in common_ids:
    a = left[match_id]
    b = right[match_id]

    target = (
        agree
        if a["predicted"] == b["predicted"]
        else disagree
    )

    target.append(
        (
            a,
            b,
        )
    )


def pair_accuracy(pairs, index):
    if not pairs:
        return float("nan")

    return np.mean(
        [
            pair[index]["correct"]
            for pair in pairs
        ]
    )


print(
    f"Agree:    N={len(agree):6d} "
    f"M2b_ACC={pair_accuracy(agree,0)*100:6.2f}% "
    f"M3b_ACC={pair_accuracy(agree,1)*100:6.2f}%"
)

print(
    f"Disagree: N={len(disagree):6d} "
    f"M2b_ACC={pair_accuracy(disagree,0)*100:6.2f}% "
    f"M3b_ACC={pair_accuracy(disagree,1)*100:6.2f}%"
)

print()
print("DONE")
