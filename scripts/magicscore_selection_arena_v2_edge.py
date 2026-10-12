import gzip
import json
from pathlib import Path

import numpy as np
from django.db.models import F

from predictions.models import ApiFootballOddsSnapshot
from predictions.management.commands.report_magicscore_v091 import (
    _predicted_outcome_median_odds,
)


ROOT = Path("artifacts/model_arena/v1")
PREDICTIONS = (
    ROOT
    / "post_holdout_validation_first_predictions.jsonl.gz"
)

OUTCOME_KEYS = {
    0: "H",
    1: "D",
    2: "A",
}

CONF_THRESHOLDS = (
    0.45,
    0.50,
    0.55,
    0.60,
    0.65,
    0.70,
)

EDGE_THRESHOLDS = (
    0.00,
    0.02,
    0.04,
    0.06,
    0.08,
    0.10,
    0.15,
    0.20,
)


def pct(value):
    if value is None:
        return "n/a"
    return f"{value * 100:.2f}%"


def accuracy(rows):
    if not rows:
        return None

    return float(
        np.mean(
            [
                row["correct"]
                for row in rows
            ]
        )
    )


def roi(rows):
    if not rows:
        return None

    return float(
        np.mean(
            [
                (
                    row["pick_odds"] - 1.0
                    if row["correct"]
                    else -1.0
                )
                for row in rows
            ]
        )
    )


def describe(rows):
    if not rows:
        return {
            "n": 0,
            "acc": None,
            "roi": None,
            "avg_odds": None,
            "med_odds": None,
            "avg_edge": None,
            "avg_ev": None,
        }

    return {
        "n": len(rows),
        "acc": accuracy(rows),
        "roi": roi(rows),
        "avg_odds": float(
            np.mean(
                [r["pick_odds"] for r in rows]
            )
        ),
        "med_odds": float(
            np.median(
                [r["pick_odds"] for r in rows]
            )
        ),
        "avg_edge": float(
            np.mean(
                [r["edge"] for r in rows]
            )
        ),
        "avg_ev": float(
            np.mean(
                [r["ev_proxy"] for r in rows]
            )
        ),
    }


# ----------------------------------------------------------
# Predictions
# ----------------------------------------------------------

predictions = {}

with gzip.open(
    PREDICTIONS,
    "rt",
    encoding="utf-8",
) as stream:

    for line in stream:
        item = json.loads(line)

        p2 = np.asarray(
            item["m2b"],
            dtype=float,
        )

        p3 = np.asarray(
            item["m3b"],
            dtype=float,
        )

        pred2 = int(np.argmax(p2))
        pred3 = int(np.argmax(p3))

        if pred2 != pred3:
            continue

        model_p = (
            p2 + p3
        ) / 2.0

        predictions[
            int(item["match_id"])
        ] = {
            "actual": int(
                item["actual_outcome"]
            ),
            "pred": pred2,
            "probabilities": model_p,
            "min_conf": float(
                min(
                    np.max(p2),
                    np.max(p3),
                )
            ),
        }


match_ids = list(
    predictions
)

# ----------------------------------------------------------
# Strictly pre-match snapshots
# ----------------------------------------------------------

snapshots = {}

qs = (
    ApiFootballOddsSnapshot.objects
    .filter(
        match_id__in=match_ids,
        available=True,
        captured_at__lt=F("kickoff"),
        source_updated_at__lt=F(
            "kickoff"
        ),
    )
    .order_by(
        "match_id",
        "-captured_at",
    )
)

for snapshot in qs.iterator(
    chunk_size=2000
):
    if snapshot.match_id not in snapshots:
        snapshots[
            snapshot.match_id
        ] = snapshot


# ----------------------------------------------------------
# Build market-aware rows
# ----------------------------------------------------------

rows = []

for match_id, prediction in predictions.items():

    snapshot = snapshots.get(
        match_id
    )

    if snapshot is None:
        continue

    odds = []

    valid = True

    for outcome in (
        "H",
        "D",
        "A",
    ):
        value = (
            _predicted_outcome_median_odds(
                snapshot,
                outcome,
            )
        )

        if value is None:
            valid = False
            break

        try:
            value = float(value)
        except (
            TypeError,
            ValueError,
        ):
            valid = False
            break

        if (
            not np.isfinite(value)
            or value <= 1.0
        ):
            valid = False
            break

        odds.append(value)

    if not valid:
        continue

    odds = np.asarray(
        odds,
        dtype=float,
    )

    raw_implied = (
        1.0 / odds
    )

    overround = float(
        np.sum(raw_implied)
    )

    market_p = (
        raw_implied
        / overround
    )

    pred = prediction[
        "pred"
    ]

    model_pick_p = float(
        prediction[
            "probabilities"
        ][pred]
    )

    market_pick_p = float(
        market_p[pred]
    )

    pick_odds = float(
        odds[pred]
    )

    edge = (
        model_pick_p
        - market_pick_p
    )

    ev_proxy = (
        model_pick_p
        * pick_odds
        - 1.0
    )

    market_favorite = int(
        np.argmax(
            market_p
        )
    )

    rows.append(
        {
            "match_id": match_id,
            "actual": prediction[
                "actual"
            ],
            "pred": pred,
            "correct": (
                pred
                == prediction["actual"]
            ),
            "min_conf": prediction[
                "min_conf"
            ],
            "model_p": model_pick_p,
            "market_p": market_pick_p,
            "edge": edge,
            "ev_proxy": ev_proxy,
            "pick_odds": pick_odds,
            "overround": overround,
            "market_favorite": (
                pred == market_favorite
            ),
        }
    )


print("=" * 130)
print("MAGICSCORE SELECTION ARENA v2")
print("MODEL × MARKET EDGE — EXPLORATORY")
print("=" * 130)

print()
print(
    "Consensus predictions:",
    len(predictions),
)

print(
    "Full H/D/A market available:",
    len(rows),
)

print(
    "Coverage:",
    f"{len(rows)/len(predictions)*100:.2f}%",
)


# ==========================================================
# Basic market agreement
# ==========================================================

print()
print("=" * 130)
print("MARKET AGREEMENT")
print("=" * 130)

favorite = [
    r
    for r in rows
    if r["market_favorite"]
]

against = [
    r
    for r in rows
    if not r["market_favorite"]
]

for label, group in (
    ("MODEL PICK = MARKET FAVORITE", favorite),
    ("MODEL PICK != MARKET FAVORITE", against),
):
    result = describe(
        group
    )

    print(
        f"{label:32s} "
        f"N={result['n']:5d} "
        f"ACC={pct(result['acc']):>7s} "
        f"MED_ODDS="
        f"{result['med_odds'] if result['med_odds'] else 0:.3f} "
        f"ROI={pct(result['roi']):>8s}"
    )


# ==========================================================
# Edge bins
# ==========================================================

print()
print("=" * 130)
print("EDGE BINS")
print("=" * 130)

EDGE_BINS = (
    (-1.00, 0.00),
    (0.00, 0.02),
    (0.02, 0.04),
    (0.04, 0.06),
    (0.06, 0.08),
    (0.08, 0.10),
    (0.10, 0.15),
    (0.15, 0.20),
    (0.20, 1.00),
)

for low, high in EDGE_BINS:

    group = [
        row
        for row in rows
        if (
            low
            <= row["edge"]
            < high
        )
    ]

    result = describe(
        group
    )

    if not group:
        continue

    print(
        f"EDGE [{low:+.2f},{high:+.2f}) "
        f"N={result['n']:5d} "
        f"ACC={result['acc']*100:6.2f}% "
        f"AVG_ODDS={result['avg_odds']:.3f} "
        f"MED_ODDS={result['med_odds']:.3f} "
        f"ROI={result['roi']*100:+7.2f}% "
        f"AVG_EV={result['avg_ev']*100:+7.2f}%"
    )


# ==========================================================
# Commercial frontier
# ==========================================================

print()
print("=" * 130)
print("ODDS >= 1.40 — CONFIDENCE × EDGE FRONTIER")
print("=" * 130)

commercial = [
    row
    for row in rows
    if row["pick_odds"] >= 1.40
]

print(
    "Commercial universe:",
    len(commercial),
)

print()

header = (
    f"{'CONF':>6s} "
    f"{'EDGE':>6s} "
    f"{'N':>6s} "
    f"{'ACC':>8s} "
    f"{'AVG O':>7s} "
    f"{'MED O':>7s} "
    f"{'ROI':>8s} "
    f"{'AVG EDGE':>9s} "
    f"{'AVG EV':>8s}"
)

print(header)
print("-" * len(header))

for conf in CONF_THRESHOLDS:

    for edge in EDGE_THRESHOLDS:

        selected = [
            row
            for row in commercial
            if (
                row["min_conf"] >= conf
                and row["edge"] >= edge
            )
        ]

        if len(selected) < 10:
            continue

        result = describe(
            selected
        )

        print(
            f"{conf:6.2f} "
            f"{edge:6.2f} "
            f"{result['n']:6d} "
            f"{result['acc']*100:7.2f}% "
            f"{result['avg_odds']:7.3f} "
            f"{result['med_odds']:7.3f} "
            f"{result['roi']*100:+7.2f}% "
            f"{result['avg_edge']*100:+8.2f} "
            f"{result['avg_ev']*100:+7.2f}%"
        )


# ==========================================================
# More conservative odds band
# ==========================================================

print()
print("=" * 130)
print("ODDS 1.40–1.80 — CONFIDENCE × EDGE FRONTIER")
print("=" * 130)

band = [
    row
    for row in rows
    if (
        1.40
        <= row["pick_odds"]
        <= 1.80
    )
]

print(
    "Universe:",
    len(band),
)

print(header)
print("-" * len(header))

for conf in CONF_THRESHOLDS:

    for edge in EDGE_THRESHOLDS:

        selected = [
            row
            for row in band
            if (
                row["min_conf"] >= conf
                and row["edge"] >= edge
            )
        ]

        if len(selected) < 10:
            continue

        result = describe(
            selected
        )

        print(
            f"{conf:6.2f} "
            f"{edge:6.2f} "
            f"{result['n']:6d} "
            f"{result['acc']*100:7.2f}% "
            f"{result['avg_odds']:7.3f} "
            f"{result['med_odds']:7.3f} "
            f"{result['roi']*100:+7.2f}% "
            f"{result['avg_edge']*100:+8.2f} "
            f"{result['avg_ev']*100:+7.2f}%"
        )


# ==========================================================
# Extreme disagreement sanity check
# ==========================================================

print()
print("=" * 130)
print("MODEL-MARKET DISAGREEMENT SANITY CHECK")
print("=" * 130)

for threshold in (
    0.05,
    0.10,
    0.15,
    0.20,
    0.25,
):

    group = [
        row
        for row in commercial
        if row["edge"] >= threshold
    ]

    result = describe(
        group
    )

    if not group:
        continue

    market_fav_rate = np.mean(
        [
            row["market_favorite"]
            for row in group
        ]
    )

    print(
        f"EDGE >= {threshold:.2f} "
        f"N={result['n']:5d} "
        f"ACC={result['acc']*100:6.2f}% "
        f"ROI={result['roi']*100:+7.2f}% "
        f"AVG_ODDS={result['avg_odds']:.3f} "
        f"MARKET_FAV={market_fav_rate*100:6.2f}%"
    )


# ==========================================================
# Top candidates by positive edge
# ==========================================================

print()
print("=" * 130)
print("TOP 40 COMMERCIAL CANDIDATES BY MODEL-MARKET EDGE")
print("=" * 130)

top = sorted(
    commercial,
    key=lambda row: (
        row["edge"],
        row["min_conf"],
    ),
    reverse=True,
)

print(
    f"{'MATCH':>8s} "
    f"{'CONF':>7s} "
    f"{'MP':>7s} "
    f"{'MARKET':>7s} "
    f"{'EDGE':>7s} "
    f"{'ODDS':>6s} "
    f"{'EV':>7s} "
    f"{'FAV':>4s} "
    f"{'OK':>3s}"
)

for row in top[:40]:

    print(
        f"{row['match_id']:8d} "
        f"{row['min_conf']*100:6.2f}% "
        f"{row['model_p']*100:6.2f}% "
        f"{row['market_p']*100:6.2f}% "
        f"{row['edge']*100:+6.2f} "
        f"{row['pick_odds']:6.2f} "
        f"{row['ev_proxy']*100:+6.2f}% "
        f"{'Y' if row['market_favorite'] else 'N':>4s} "
        f"{'Y' if row['correct'] else 'N':>3s}"
    )


print()
print("IMPORTANT:")
print(
    "This is exploratory Selection Arena v2. "
    "Do NOT promote any threshold found here "
    "to frozen production without future validation."
)

print()
print("DONE")
