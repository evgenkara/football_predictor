from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


EXPERIMENT = "unified_market_pairwise_v2"
SCHEMA_VERSION = 1
FEATURE_SCHEMA_VERSION = 1

MARKETS = ("1X2", "OU25", "BTTS")
PAIRS = (
    ("1X2", "OU25"),
    ("1X2", "BTTS"),
    ("OU25", "BTTS"),
)

EXPECTED_SOURCE_ROWS = 849
EXPECTED_TRAIN_ROWS = 786

SOURCE = Path(
    "artifacts/model_lab/"
    "unified_market_research_v1/"
    "wide.jsonl.gz"
)

ARTIFACT_DIR = Path(
    "artifacts/model_arena/"
    "unified_market_pairwise_v2"
)

TRAINING_ROWS_PATH = (
    ARTIFACT_DIR / "frozen_training_rows.jsonl.gz"
)

MODEL_PATH = (
    ARTIFACT_DIR / "frozen_model.joblib"
)

FREEZE_PATH = (
    ARTIFACT_DIR / "prospective_freeze.json"
)

REPORT_PATH = (
    ARTIFACT_DIR / "training_report.txt"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()

    with open(path, "rb") as f:
        for chunk in iter(
            lambda: f.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def read_jsonl(path: Path) -> list[dict]:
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
    path: Path,
    rows: list[dict],
) -> None:
    tmp = Path(str(path) + ".tmp")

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

    os.replace(tmp, path)


def git_commit() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            text=True,
        ).strip()
    except Exception:
        return None


def make_model():
    return Pipeline([
        (
            "scale",
            StandardScaler(),
        ),
        (
            "model",
            LogisticRegression(
                C=1.0,
                solver="lbfgs",
                max_iter=2000,
            ),
        ),
    ])


def hit(
    row: dict,
    market: str,
) -> int:
    return int(bool({
        "1X2":
            row["target_hit_1x2"],
        "OU25":
            row["target_hit_ou25"],
        "BTTS":
            row["target_hit_btts"],
    }[market]))


def research_state(
    row: dict,
    market: str,
) -> np.ndarray:
    if market == "1X2":
        market_support = float(
            row[
                "x1_market_selected_support"
            ]
        )
        model_support = float(
            row[
                "x1_v091_selected_support"
            ]
        )
        gap = float(
            row["x1_market_margin"]
        )
        disagreement = float(
            row[
                "x1_max_abs_disagreement"
            ]
        )
        agree = float(
            row[
                "x1_market_v091_agree"
            ]
        )
        bookmakers = float(
            row["x1_bookmaker_count"]
        )

    elif market == "OU25":
        market_support = float(
            row[
                "ou25_market_support"
            ]
        )
        model_support = float(
            row[
                "ou25_model_support"
            ]
        )
        gap = float(
            row["ou25_gap"]
        )
        disagreement = float(
            row[
                "ou25_abs_disagreement"
            ]
        )
        agree = float(
            row["ou25_market_agree"]
        )
        bookmakers = float(
            row["ou25_bookmaker_count"]
        )

    elif market == "BTTS":
        market_support = float(
            row[
                "btts_market_support"
            ]
        )
        model_support = float(
            row[
                "btts_model_support"
            ]
        )
        gap = float(
            row["btts_gap"]
        )
        disagreement = float(
            row[
                "btts_abs_disagreement"
            ]
        )
        agree = float(
            row["btts_market_agree"]
        )
        bookmakers = float(
            row["btts_bookmaker_count"]
        )

    else:
        raise ValueError(market)

    identity = {
        "1X2": (1.0, 0.0, 0.0),
        "OU25": (0.0, 1.0, 0.0),
        "BTTS": (0.0, 0.0, 1.0),
    }[market]

    result = np.asarray([
        market_support,
        model_support,
        model_support - market_support,
        gap,
        disagreement,
        agree,
        math.log1p(bookmakers),
        *identity,
    ], dtype=float)

    if not np.all(
        np.isfinite(result)
    ):
        raise ValueError(
            f"nonfinite research state "
            f"market={market}"
        )

    return result


def matrix_state(
    row: dict,
    market: str,
) -> np.ndarray:
    if market == "1X2":
        if not bool(
            row.get("x1_available")
        ):
            raise ValueError(
                "1X2 overlay unavailable"
            )

        market_probs = {
            "H": float(
                row[
                    "x1_market_p_home"
                ]
            ),
            "D": float(
                row[
                    "x1_market_p_draw"
                ]
            ),
            "A": float(
                row[
                    "x1_market_p_away"
                ]
            ),
        }

        model_probs = {
            "H": float(
                row[
                    "x1_v091_p_home"
                ]
            ),
            "D": float(
                row[
                    "x1_v091_p_draw"
                ]
            ),
            "A": float(
                row[
                    "x1_v091_p_away"
                ]
            ),
        }

        selection = row[
            "x1_market_predicted_outcome"
        ]

        market_support = float(
            row[
                "x1_market_confidence"
            ]
        )

        model_support = model_probs[
            selection
        ]

        gap = float(
            row[
                "x1_market_margin"
            ]
        )

        disagreement = max(
            abs(
                market_probs[k]
                - model_probs[k]
            )
            for k in (
                "H",
                "D",
                "A",
            )
        )

        agree = float(
            row[
                "x1_market_v091_agree"
            ]
        )

        bookmakers = float(
            row[
                "x1_bookmaker_count"
            ]
        )

    elif market == "OU25":
        market_support = float(
            row[
                "ou25_market_support"
            ]
        )
        model_support = float(
            row[
                "ou25_model_support"
            ]
        )
        gap = float(
            row["ou25_gap"]
        )
        disagreement = float(
            row[
                "ou25_abs_disagreement"
            ]
        )
        ou25_market_side = (
            "OVER"
            if float(
                row["ou25_market_over"]
            )
            >= float(
                row["ou25_market_under"]
            )
            else "UNDER"
        )

        agree = float(
            row["ou25_selected_side"]
            == ou25_market_side
        )

        bookmakers = float(
            row[
                "ou25_bookmaker_count"
            ]
        )

    elif market == "BTTS":
        market_support = float(
            row[
                "btts_market_support"
            ]
        )
        model_support = float(
            row[
                "btts_model_support"
            ]
        )
        gap = float(
            row["btts_gap"]
        )
        disagreement = float(
            row[
                "btts_abs_disagreement"
            ]
        )
        btts_market_side = (
            "YES"
            if float(
                row["btts_market_yes"]
            )
            >= float(
                row["btts_market_no"]
            )
            else "NO"
        )

        agree = float(
            row["btts_selected_side"]
            == btts_market_side
        )

        bookmakers = float(
            row[
                "btts_bookmaker_count"
            ]
        )

    else:
        raise ValueError(market)

    identity = {
        "1X2": (1.0, 0.0, 0.0),
        "OU25": (0.0, 1.0, 0.0),
        "BTTS": (0.0, 0.0, 1.0),
    }[market]

    result = np.asarray([
        market_support,
        model_support,
        model_support - market_support,
        gap,
        disagreement,
        agree,
        math.log1p(bookmakers),
        *identity,
    ], dtype=float)

    if not np.all(
        np.isfinite(result)
    ):
        raise ValueError(
            f"nonfinite matrix state "
            f"market={market} "
            f"match={row.get('match_id')}"
        )

    return result


def build_pairwise_training(
    rows: list[dict],
):
    X = []
    y = []

    informative = 0
    ties = 0

    for row in rows:
        for left, right in PAIRS:
            y_left = hit(
                row,
                left,
            )
            y_right = hit(
                row,
                right,
            )

            if y_left == y_right:
                ties += 1
                continue

            diff = (
                research_state(
                    row,
                    left,
                )
                - research_state(
                    row,
                    right,
                )
            )

            label = int(
                y_left > y_right
            )

            # Symmetric augmentation makes the
            # pairwise relation antisymmetric.
            X.append(diff)
            y.append(label)

            X.append(-diff)
            y.append(1 - label)

            informative += 1

    return (
        np.asarray(
            X,
            dtype=float,
        ),
        np.asarray(
            y,
            dtype=int,
        ),
        informative,
        ties,
    )


def predict_states(
    model,
    states: dict[str, np.ndarray],
) -> dict:
    scores = {
        market: 0.0
        for market in MARKETS
    }

    pair_probabilities = {}

    for left, right in PAIRS:
        diff = (
            states[left]
            - states[right]
        ).reshape(1, -1)

        p_left = float(
            model.predict_proba(
                diff
            )[0, 1]
        )

        scores[left] += p_left
        scores[right] += (
            1.0 - p_left
        )

        pair_probabilities[
            f"{left}>{right}"
        ] = p_left

    ordered = sorted(
        scores.items(),
        key=lambda item:
            item[1],
        reverse=True,
    )

    return {
        "selected_market":
            ordered[0][0],
        "rank_score":
            float(
                ordered[0][1]
            ),
        "rank_margin":
            float(
                ordered[0][1]
                - ordered[1][1]
            ),
        "scores": {
            k: float(v)
            for k, v in scores.items()
        },
        "pair_probabilities":
            pair_probabilities,
    }


def predict_matrix_row(
    model,
    row: dict,
) -> dict:
    states = {
        market:
            matrix_state(
                row,
                market,
            )
        for market in MARKETS
    }

    return predict_states(
        model,
        states,
    )


def freeze_model() -> dict:
    if FREEZE_PATH.exists():
        raise RuntimeError(
            f"freeze already exists: "
            f"{FREEZE_PATH}"
        )

    if not SOURCE.exists():
        raise FileNotFoundError(
            SOURCE
        )

    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    source_rows = read_jsonl(
        SOURCE
    )

    if len(source_rows) != (
        EXPECTED_SOURCE_ROWS
    ):
        raise RuntimeError(
            "source row drift: "
            f"expected="
            f"{EXPECTED_SOURCE_ROWS} "
            f"actual="
            f"{len(source_rows)}"
        )

    training_rows = [
        row
        for row in source_rows
        if bool(
            row["aligned_6h"]
        )
    ]

    training_rows.sort(
        key=lambda row: (
            row["decision_asof"],
            int(row["match_id"]),
        )
    )

    if len(training_rows) != (
        EXPECTED_TRAIN_ROWS
    ):
        raise RuntimeError(
            "training row drift: "
            f"expected="
            f"{EXPECTED_TRAIN_ROWS} "
            f"actual="
            f"{len(training_rows)}"
        )

    write_jsonl_gz(
        TRAINING_ROWS_PATH,
        training_rows,
    )

    X, y, informative, ties = (
        build_pairwise_training(
            training_rows
        )
    )

    if len(X) == 0:
        raise RuntimeError(
            "empty pairwise training"
        )

    # Symmetric augmentation should produce
    # exactly balanced pairwise labels.
    positives = int(
        np.sum(y)
    )
    negatives = int(
        len(y) - positives
    )

    if positives != negatives:
        raise RuntimeError(
            "pairwise symmetry failure: "
            f"positive={positives} "
            f"negative={negatives}"
        )

    model = make_model()
    model.fit(
        X,
        y,
    )

    tmp_model = Path(
        str(MODEL_PATH) + ".tmp"
    )

    joblib.dump(
        model,
        tmp_model,
    )

    os.replace(
        tmp_model,
        MODEL_PATH,
    )

    # Reload immediately: artifact itself,
    # not only in-memory object, must work.
    loaded = joblib.load(
        MODEL_PATH
    )

    sanity = []

    for row in (
        training_rows[0],
        training_rows[
            len(training_rows) // 2
        ],
        training_rows[-1],
    ):
        states = {
            market:
                research_state(
                    row,
                    market,
                )
            for market in MARKETS
        }

        prediction = predict_states(
            loaded,
            states,
        )

        sanity.append({
            "match_id":
                int(row["match_id"]),
            "selected_market":
                prediction[
                    "selected_market"
                ],
            "rank_score":
                prediction[
                    "rank_score"
                ],
            "rank_margin":
                prediction[
                    "rank_margin"
                ],
        })

    freeze = {
        "schema_version":
            SCHEMA_VERSION,
        "feature_schema_version":
            FEATURE_SCHEMA_VERSION,
        "experiment":
            EXPERIMENT,

        "frozen_at":
            datetime.now(
                timezone.utc
            ).isoformat(),

        "status":
            "PROSPECTIVE_ONLY",

        "historical_development_complete":
            True,

        "historical_holdout_reusable":
            False,

        "product_use":
            False,

        "automatic_promotion":
            False,

        "threshold_tuning":
            False,

        "no_pick_enabled":
            False,

        "markets":
            list(MARKETS),

        "pairs": [
            list(pair)
            for pair in PAIRS
        ],

        "training_policy": {
            "source":
                str(SOURCE),
            "source_rows":
                len(source_rows),
            "aligned_6h_only":
                True,
            "training_rows":
                len(training_rows),
            "pair_opportunities":
                len(training_rows)
                * len(PAIRS),
            "informative_pairs":
                informative,
            "tie_pairs":
                ties,
            "symmetric_examples":
                len(X),
            "positive_examples":
                positives,
            "negative_examples":
                negatives,
        },

        "feature_contract": [
            "market_support",
            "model_support",
            "model_support_minus_market_support",
            "gap",
            "abs_disagreement",
            "model_market_agree",
            "log1p_bookmaker_count",
            "market_identity_1x2",
            "market_identity_ou25",
            "market_identity_btts",
        ],

        "model_contract": {
            "type":
                "pairwise_logistic_ranking",
            "scaler":
                "StandardScaler",
            "C":
                1.0,
            "solver":
                "lbfgs",
            "max_iter":
                2000,
            "selection":
                "maximum pairwise Borda score",
        },

        "checkpoints": [
            100,
            250,
            500,
        ],

        "primary_endpoint":
            "selected_market_accuracy",

        "comparators": [
            "always_1X2",
            "always_OU25",
            "always_BTTS",
        ],

        "source_sha256":
            sha256_file(
                SOURCE
            ),

        "training_rows_sha256":
            sha256_file(
                TRAINING_ROWS_PATH
            ),

        "model_sha256":
            sha256_file(
                MODEL_PATH
            ),

        "source_commit":
            git_commit(),

        "sanity_predictions":
            sanity,
    }

    FREEZE_PATH.write_text(
        json.dumps(
            freeze,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    report = [
        "MAGICSCORE UNIFIED MARKET PAIRWISE v2 — FREEZE",
        "=" * 90,
        "",
        f"frozen_at: {freeze['frozen_at']}",
        (
            "source rows: "
            f"{len(source_rows)}"
        ),
        (
            "training aligned6h: "
            f"{len(training_rows)}"
        ),
        (
            "informative pairs: "
            f"{informative}"
        ),
        (
            "tie pairs: "
            f"{ties}"
        ),
        (
            "symmetric examples: "
            f"{len(X)}"
        ),
        "",
        (
            "SOURCE SHA256: "
            f"{freeze['source_sha256']}"
        ),
        (
            "TRAINING SHA256: "
            f"{freeze['training_rows_sha256']}"
        ),
        (
            "MODEL SHA256: "
            f"{freeze['model_sha256']}"
        ),
        (
            "FREEZE SHA256: "
            f"{sha256_file(FREEZE_PATH)}"
        ),
        "",
        (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO NO_PICK / "
            "NO THRESHOLD TUNING"
        ),
    ]

    REPORT_PATH.write_text(
        "\n".join(report) + "\n",
        encoding="utf-8",
    )

    return freeze
