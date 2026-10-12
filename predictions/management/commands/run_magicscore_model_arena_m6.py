"""Run M6 FP4A Poisson Rich-Stats Specialist.

Controlled experiment:
- TRAIN 2023-2024 eligible FP4A matches
- DEVELOPMENT 2025 eligible FP4A matches
- same eligible universe as M5
- frozen M2b comparator on identical Development matches
- Archive 2026 is deliberately not evaluated
"""

import gzip
import hashlib
import json
import os
from pathlib import Path

import joblib
import numpy as np

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.magicscore_v091.constants import (
    HGB_COMMON_PARAMETERS,
)

from predictions.services.model_arena.config import (
    DEVELOPMENT_END,
)

from predictions.services.model_arena.dataset import (
    build_targets,
)

from predictions.services.model_arena.metrics import (
    summarize_predictions,
    validate_probability_vector,
)

from predictions.services.model_arena.models.poisson_rich_stats import (
    FEATURE_NAMES,
    FEATURE_PACK,
    FP3_FEATURE_NAMES,
    LAMBDA_MAX,
    LAMBDA_MIN,
    MODEL_KEY,
    MODEL_NAME,
    build_train_and_development_rows,
    fit_models,
    lambdas_to_probabilities,
    predict_lambdas,
)

from predictions.services.model_arena.models.rich_stats_context import (
    ELIGIBILITY_DAYS,
    ELIGIBILITY_MIN_MATCHES,
    RICH_FEATURE_NAMES,
    RICH_METRICS,
    RICH_WINDOW,
    SOURCE_METRICS,
    load_complete_fp4a_stats,
)


RESEARCH_GENERATION = "fp4a_v2"


def sha256(path):
    digest = hashlib.sha256()

    with Path(path).open(
        "rb"
    ) as stream:
        for chunk in iter(
            lambda: stream.read(
                1024 * 1024
            ),
            b"",
        ):
            digest.update(
                chunk
            )

    return digest.hexdigest()


def ids_digest(ids):
    return hashlib.sha256(
        "".join(
            f"{match_id}\n"
            for match_id in ids
        ).encode("ascii")
    ).hexdigest()


def atomic_json(
    path,
    payload,
):
    temporary = path.with_name(
        f".{path.name}.tmp"
    )

    temporary.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    os.replace(
        temporary,
        path,
    )


def prediction_metrics(
    targets,
    probabilities,
):
    rows = []

    for target, probability in zip(
        targets,
        probabilities,
    ):
        rows.append(
            {
                "outcome": target.outcome,
                "probabilities": (
                    validate_probability_vector(
                        probability
                    )
                ),
            }
        )

    return summarize_predictions(
        rows
    )


def basic_metrics(
    targets,
    probabilities,
):
    y = np.asarray(
        [
            target.outcome
            for target in targets
        ],
        dtype=int,
    )

    pred = np.argmax(
        probabilities,
        axis=1,
    )

    confidence = np.max(
        probabilities,
        axis=1,
    )

    accuracy = float(
        np.mean(
            pred == y
        )
    )

    mean_confidence = float(
        np.mean(
            confidence
        )
    )

    return {
        "accuracy": accuracy,
        "mean_confidence": mean_confidence,
        "accuracy_minus_confidence": (
            accuracy
            - mean_confidence
        ),
    }


def selectivity(
    targets,
    probabilities,
):
    y = np.asarray(
        [
            target.outcome
            for target in targets
        ],
        dtype=int,
    )

    pred = np.argmax(
        probabilities,
        axis=1,
    )

    confidence = np.max(
        probabilities,
        axis=1,
    )

    result = {}

    for threshold in (
        0.55,
        0.60,
        0.65,
        0.70,
        0.75,
        0.80,
        0.85,
        0.90,
    ):
        mask = (
            confidence
            >= threshold
        )

        n = int(
            np.sum(mask)
        )

        if n == 0:
            result[
                f"{threshold:.2f}"
            ] = {
                "n": 0,
                "accuracy": None,
                "mean_confidence": None,
            }

            continue

        result[
            f"{threshold:.2f}"
        ] = {
            "n": n,

            "accuracy": float(
                np.mean(
                    pred[mask]
                    == y[mask]
                )
            ),

            "mean_confidence": float(
                np.mean(
                    confidence[
                        mask
                    ]
                )
            ),
        }

    return result


def complementarity(
    targets,
    m6_probabilities,
    m2_probabilities,
):
    y = np.asarray(
        [
            target.outcome
            for target in targets
        ],
        dtype=int,
    )

    p6 = np.argmax(
        m6_probabilities,
        axis=1,
    )

    p2 = np.argmax(
        m2_probabilities,
        axis=1,
    )

    c6 = (
        p6 == y
    )

    c2 = (
        p2 == y
    )

    agree = (
        p6 == p2
    )

    disagree = ~agree

    result = {
        "n": int(
            len(y)
        ),

        "argmax_agreement": float(
            np.mean(
                agree
            )
        ),

        "only_m6_correct": int(
            np.sum(
                c6 & ~c2
            )
        ),

        "only_m2b_correct": int(
            np.sum(
                c2 & ~c6
            )
        ),

        "both_correct": int(
            np.sum(
                c6 & c2
            )
        ),

        "both_wrong": int(
            np.sum(
                ~c6 & ~c2
            )
        ),

        "oracle_accuracy": float(
            np.mean(
                c6 | c2
            )
        ),

        "agreement_n": int(
            np.sum(
                agree
            )
        ),

        "disagreement_n": int(
            np.sum(
                disagree
            )
        ),
    }

    result[
        "agreement_accuracy"
    ] = (
        float(
            np.mean(
                c6[agree]
            )
        )
        if np.any(
            agree
        )
        else None
    )

    result[
        "m6_accuracy_on_disagreement"
    ] = (
        float(
            np.mean(
                c6[
                    disagree
                ]
            )
        )
        if np.any(
            disagree
        )
        else None
    )

    result[
        "m2b_accuracy_on_disagreement"
    ] = (
        float(
            np.mean(
                c2[
                    disagree
                ]
            )
        )
        if np.any(
            disagree
        )
        else None
    )

    return result


def load_frozen_m2b(
    root,
):
    model_path = (
        root
        / "models"
        / "m2b_poisson_context"
        / "models.joblib"
    )

    manifest_path = (
        root
        / "models"
        / "m2b_poisson_context"
        / "manifest.json"
    )

    if not model_path.exists():
        raise CommandError(
            "Frozen M2b model missing"
        )

    if not manifest_path.exists():
        raise CommandError(
            "Frozen M2b manifest missing"
        )

    manifest = json.loads(
        manifest_path.read_text()
    )

    expected = manifest.get(
        "model_sha256"
    )

    actual = sha256(
        model_path
    )

    if expected != actual:
        raise CommandError(
            "Frozen M2b artifact hash mismatch"
        )

    return (
        joblib.load(
            model_path
        ),
        actual,
    )


class Command(BaseCommand):
    help = (
        "Run M6 FP4A Poisson Rich-Stats Specialist "
        "against frozen M2b on identical Development segment."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--frozen-v1-root",
            default=(
                "artifacts/model_arena/v1"
            ),
        )

        parser.add_argument(
            "--output-root",
            default=(
                "artifacts/model_arena/fp4a_v2"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        frozen_root = (
            Path(
                options[
                    "frozen_v1_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        output_root = (
            Path(
                options[
                    "output_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        output_root.mkdir(
            parents=True,
            exist_ok=True,
        )

        model_dir = (
            output_root
            / "models"
            / MODEL_KEY
        )

        model_path = (
            model_dir
            / "models.joblib"
        )

        manifest_path = (
            model_dir
            / "manifest.json"
        )

        report_path = (
            output_root
            / "development_m6_poisson_rich_stats.json"
        )

        text_path = (
            output_root
            / "development_m6_poisson_rich_stats.txt"
        )

        predictions_path = (
            output_root
            / (
                "development_m6_poisson_rich_stats_"
                "predictions.jsonl.gz"
            )
        )

        for path in (
            report_path,
            text_path,
            predictions_path,
        ):
            if path.exists():
                raise CommandError(
                    "Refusing to overwrite result: "
                    + str(path)
                )

        self.stdout.write(
            "Loading Arena universe "
            "(through Development only)..."
        )

        targets = [
            target
            for target
            in build_targets()
            if (
                target.kickoff
                < DEVELOPMENT_END
            )
        ]

        self.stdout.write(
            "Loading complete historical FP4A statistics..."
        )

        stats_by_match = (
            load_complete_fp4a_stats()
        )

        self.stdout.write(
            "Complete FP4A source matches: "
            f"{len(stats_by_match)}"
        )

        self.stdout.write(
            "Building leakage-safe M6 "
            "FP4A goal-model features..."
        )

        rows = (
            build_train_and_development_rows(
                targets,
                stats_by_match,
            )
        )

        train_x = rows[
            "train_x"
        ]

        home_y = rows[
            "train_home_y"
        ]

        away_y = rows[
            "train_away_y"
        ]

        train_ids = rows[
            "train_match_ids"
        ]

        dev_targets = rows[
            "development_targets"
        ]

        dev_x = rows[
            "development_x"
        ]

        dev_fp3_x = rows[
            "development_fp3_x"
        ]

        dev_ids = rows[
            "development_match_ids"
        ]

        train_digest = ids_digest(
            train_ids
        )

        dev_digest = ids_digest(
            dev_ids
        )

        self.stdout.write(
            f"Eligible TRAIN: "
            f"{len(home_y)}"
        )

        self.stdout.write(
            f"Eligible DEVELOPMENT: "
            f"{len(dev_targets)}"
        )

        self.stdout.write(
            f"FP3 width: "
            f"{len(FP3_FEATURE_NAMES)}"
        )

        self.stdout.write(
            f"FP4A width: "
            f"{len(FEATURE_NAMES)} "
            f"(+{len(RICH_FEATURE_NAMES)})"
        )

        if len(home_y) < 30000:
            raise CommandError(
                "Unexpectedly small M6 training universe"
            )

        if len(dev_targets) < 15000:
            raise CommandError(
                "Unexpectedly small M6 development universe"
            )

        # --------------------------------------------------
        # Enforce exact same universe as M5.
        # --------------------------------------------------

        m5_manifest_path = (
            output_root
            / "models"
            / "m5_direct_hgb_rich_stats"
            / "manifest.json"
        )

        if not m5_manifest_path.exists():
            raise CommandError(
                "M5 manifest missing; cannot verify "
                "identical FP4A universe"
            )

        m5_manifest = json.loads(
            m5_manifest_path.read_text()
        )

        if (
            train_digest
            != m5_manifest.get(
                "train_target_id_sha256"
            )
        ):
            raise CommandError(
                "M6 TRAIN universe differs from M5"
            )

        if (
            dev_digest
            != m5_manifest.get(
                "development_target_id_sha256"
            )
        ):
            raise CommandError(
                "M6 DEVELOPMENT universe differs from M5"
            )

        self.stdout.write(
            "M5/M6 universe digest: IDENTICAL"
        )

        # --------------------------------------------------
        # Fit/load M6.
        # --------------------------------------------------

        if model_path.exists():

            if not manifest_path.exists():
                raise CommandError(
                    "M6 model exists without manifest"
                )

            manifest = json.loads(
                manifest_path.read_text()
            )

            if (
                sha256(
                    model_path
                )
                != manifest.get(
                    "model_sha256"
                )
            ):
                raise CommandError(
                    "M6 artifact hash mismatch"
                )

            if (
                manifest.get(
                    "train_target_id_sha256"
                )
                != train_digest
            ):
                raise CommandError(
                    "M6 training digest mismatch"
                )

            if (
                manifest.get(
                    "feature_names"
                )
                != list(
                    FEATURE_NAMES
                )
            ):
                raise CommandError(
                    "M6 feature schema mismatch"
                )

            self.stdout.write(
                "Loading frozen M6 artifact..."
            )

            m6_models = joblib.load(
                model_path
            )

        else:
            if manifest_path.exists():
                raise CommandError(
                    "Partial M6 artifact exists"
                )

            self.stdout.write(
                "Fitting M6 Poisson Rich-Stats Specialist..."
            )

            m6_models = fit_models(
                train_x,
                home_y,
                away_y,
            )

            model_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            temporary = (
                model_dir
                / ".models.joblib.tmp"
            )

            joblib.dump(
                m6_models,
                temporary,
            )

            os.replace(
                temporary,
                model_path,
            )

            manifest = {
                "research_generation": (
                    RESEARCH_GENERATION
                ),

                "model_key": MODEL_KEY,
                "model_name": MODEL_NAME,

                "feature_pack": (
                    FEATURE_PACK
                ),

                "feature_names": list(
                    FEATURE_NAMES
                ),

                "fp3_feature_count": (
                    len(
                        FP3_FEATURE_NAMES
                    )
                ),

                "rich_feature_count": (
                    len(
                        RICH_FEATURE_NAMES
                    )
                ),

                "train_target_count": (
                    len(
                        home_y
                    )
                ),

                "development_target_count": (
                    len(
                        dev_targets
                    )
                ),

                "train_target_id_sha256": (
                    train_digest
                ),

                "development_target_id_sha256": (
                    dev_digest
                ),

                "eligibility": {
                    "minimum_matches": (
                        ELIGIBILITY_MIN_MATCHES
                    ),

                    "lookback_days": (
                        ELIGIBILITY_DAYS
                    ),

                    "aggregation_window": (
                        RICH_WINDOW
                    ),
                },

                "raw_metrics": list(
                    SOURCE_METRICS
                ),

                "derived_metrics": list(
                    RICH_METRICS
                ),

                "goal_models": {
                    "home": (
                        "HistGradientBoostingRegressor"
                    ),

                    "away": (
                        "HistGradientBoostingRegressor"
                    ),

                    "loss": "poisson",

                    "parameters": (
                        HGB_COMMON_PARAMETERS
                    ),
                },

                "lambda_min": (
                    LAMBDA_MIN
                ),

                "lambda_max": (
                    LAMBDA_MAX
                ),

                "same_kickoff_safe": True,

                "uses_bookmaker_data": False,

                "archive_holdout_evaluated": False,

                "model_sha256": (
                    sha256(
                        model_path
                    )
                ),
            }

            atomic_json(
                manifest_path,
                manifest,
            )

        # --------------------------------------------------
        # Frozen M2b comparator.
        # --------------------------------------------------

        self.stdout.write(
            "Loading frozen M2b comparator..."
        )

        (
            m2_models,
            m2_hash,
        ) = load_frozen_m2b(
            frozen_root
        )

        self.stdout.write(
            "Predicting M6..."
        )

        m6_lh, m6_la = (
            predict_lambdas(
                m6_models,
                dev_x,
            )
        )

        p6 = (
            lambdas_to_probabilities(
                m6_lh,
                m6_la,
            )
        )

        self.stdout.write(
            "Predicting frozen M2b "
            "on identical eligible matches..."
        )

        m2_lh, m2_la = (
            predict_lambdas(
                m2_models,
                dev_fp3_x,
            )
        )

        p2 = (
            lambdas_to_probabilities(
                m2_lh,
                m2_la,
            )
        )

        # --------------------------------------------------
        # Metrics.
        # --------------------------------------------------

        m6_metrics = prediction_metrics(
            dev_targets,
            p6,
        )

        m2_metrics = prediction_metrics(
            dev_targets,
            p2,
        )

        m6_basic = basic_metrics(
            dev_targets,
            p6,
        )

        m2_basic = basic_metrics(
            dev_targets,
            p2,
        )

        m6_selectivity = selectivity(
            dev_targets,
            p6,
        )

        m2_selectivity = selectivity(
            dev_targets,
            p2,
        )

        comp = complementarity(
            dev_targets,
            p6,
            p2,
        )

        delta = {
            "accuracy": (
                m6_basic[
                    "accuracy"
                ]
                - m2_basic[
                    "accuracy"
                ]
            ),

            "multiclass_logloss": (
                m6_metrics[
                    "multiclass_logloss"
                ]
                - m2_metrics[
                    "multiclass_logloss"
                ]
            ),

            "multiclass_brier": (
                m6_metrics[
                    "multiclass_brier"
                ]
                - m2_metrics[
                    "multiclass_brier"
                ]
            ),

            "draw_auc": (
                m6_metrics[
                    "draw"
                ][
                    "roc_auc"
                ]
                - m2_metrics[
                    "draw"
                ][
                    "roc_auc"
                ]
            ),

            "home_away_auc": (
                m6_metrics[
                    "home_away"
                ][
                    "roc_auc"
                ]
                - m2_metrics[
                    "home_away"
                ][
                    "roc_auc"
                ]
            ),
        }

        report = {
            "research_generation": (
                RESEARCH_GENERATION
            ),

            "evaluation_policy": {
                "train": (
                    "2023-2024 FP4A eligible"
                ),

                "evaluation": (
                    "2025 Development FP4A eligible"
                ),

                "same_universe_as_m5": True,

                "archive_2026_evaluated": False,
            },

            "data": {
                "complete_fp4a_source_matches": (
                    len(
                        stats_by_match
                    )
                ),

                "train_n": (
                    len(
                        home_y
                    )
                ),

                "development_n": (
                    len(
                        dev_targets
                    )
                ),

                "train_id_sha256": (
                    train_digest
                ),

                "development_id_sha256": (
                    dev_digest
                ),
            },

            "m6": {
                "metrics": (
                    m6_metrics
                ),

                "basic": (
                    m6_basic
                ),

                "selectivity": (
                    m6_selectivity
                ),

                "model_sha256": (
                    sha256(
                        model_path
                    )
                ),
            },

            "m2b_same_segment": {
                "metrics": (
                    m2_metrics
                ),

                "basic": (
                    m2_basic
                ),

                "selectivity": (
                    m2_selectivity
                ),

                "model_sha256": (
                    m2_hash
                ),
            },

            "delta_m6_minus_m2b": (
                delta
            ),

            "complementarity": (
                comp
            ),
        }

        atomic_json(
            report_path,
            report,
        )

        # --------------------------------------------------
        # Immutable Development predictions.
        # --------------------------------------------------

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            for (
                target,
                prob6,
                prob2,
                lh6,
                la6,
                lh2,
                la2,
            ) in zip(
                dev_targets,
                p6,
                p2,
                m6_lh,
                m6_la,
                m2_lh,
                m2_la,
            ):
                stream.write(
                    json.dumps(
                        {
                            "match_id": (
                                target.match_id
                            ),

                            "kickoff": (
                                target.kickoff.isoformat()
                            ),

                            "actual_outcome": (
                                target.outcome
                            ),

                            "home_score": (
                                target.home_score
                            ),

                            "away_score": (
                                target.away_score
                            ),

                            "m6": [
                                float(x)
                                for x in prob6
                            ],

                            "m2b": [
                                float(x)
                                for x in prob2
                            ],

                            "m6_lambda_home": float(
                                lh6
                            ),

                            "m6_lambda_away": float(
                                la6
                            ),

                            "m2b_lambda_home": float(
                                lh2
                            ),

                            "m2b_lambda_away": float(
                                la2
                            ),
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        def metric_line(
            name,
            metrics,
            basic,
        ):
            return (
                f"{name:12s} "
                f"ACC={basic['accuracy']*100:6.2f}% "
                f"LL={metrics['multiclass_logloss']:.6f} "
                f"BR={metrics['multiclass_brier']:.6f} "
                f"DRAW_AUC="
                f"{metrics['draw']['roc_auc']:.6f} "
                f"HA_AUC="
                f"{metrics['home_away']['roc_auc']:.6f} "
                f"CONF="
                f"{basic['mean_confidence']*100:6.2f}% "
                f"CAL_GAP="
                f"{basic['accuracy_minus_confidence']*100:+6.2f}pp"
            )

        lines = [
            "=" * 118,
            (
                "MAGICSCORE MODEL ARENA — "
                "M6 FP4A POISSON RICH-STATS SPECIALIST"
            ),
            "=" * 118,
            "",
            (
                f"Research generation: "
                f"{RESEARCH_GENERATION}"
            ),
            (
                "Archive 2026 evaluated: NO"
            ),
            (
                "M5/M6 eligible universe: IDENTICAL"
            ),
            "",
            (
                "Eligibility: both teams >= "
                f"{ELIGIBILITY_MIN_MATCHES} complete "
                f"FP4A matches within "
                f"{ELIGIBILITY_DAYS} days"
            ),
            (
                "Aggregation: last "
                f"{RICH_WINDOW} rich-stat matches"
            ),
            "",
            (
                f"Complete FP4A source matches: "
                f"{len(stats_by_match)}"
            ),
            (
                f"Eligible TRAIN:       "
                f"{len(home_y)}"
            ),
            (
                f"Eligible DEVELOPMENT: "
                f"{len(dev_targets)}"
            ),
            (
                f"Feature width: "
                f"{len(FP3_FEATURE_NAMES)} FP3 "
                f"+ {len(RICH_FEATURE_NAMES)} rich "
                f"= {len(FEATURE_NAMES)}"
            ),
            "",
            "IDENTICAL DEVELOPMENT SEGMENT",
            "-" * 118,
            metric_line(
                "M2b FP3",
                m2_metrics,
                m2_basic,
            ),
            metric_line(
                "M6 FP4A",
                m6_metrics,
                m6_basic,
            ),
            "",
            "M6 - M2b",
            "-" * 118,
            (
                "Accuracy: "
                f"{delta['accuracy']*100:+.3f} pp"
            ),
            (
                "LogLoss:  "
                f"{delta['multiclass_logloss']:+.6f}"
            ),
            (
                "Brier:    "
                f"{delta['multiclass_brier']:+.6f}"
            ),
            (
                "Draw AUC: "
                f"{delta['draw_auc']:+.6f}"
            ),
            (
                "H/A AUC:  "
                f"{delta['home_away_auc']:+.6f}"
            ),
            "",
            "COMPLEMENTARITY",
            "-" * 118,
            (
                "Argmax agreement: "
                f"{comp['argmax_agreement']*100:.2f}%"
            ),
            (
                "Only M6 correct:   "
                f"{comp['only_m6_correct']}"
            ),
            (
                "Only M2b correct:  "
                f"{comp['only_m2b_correct']}"
            ),
            (
                "Both correct:      "
                f"{comp['both_correct']}"
            ),
            (
                "Both wrong:        "
                f"{comp['both_wrong']}"
            ),
            (
                "Oracle accuracy:   "
                f"{comp['oracle_accuracy']*100:.2f}%"
            ),
            (
                "Agreement N:       "
                f"{comp['agreement_n']}"
            ),
            (
                "Agreement ACC:     "
                + (
                    f"{comp['agreement_accuracy']*100:.2f}%"
                    if comp[
                        "agreement_accuracy"
                    ] is not None
                    else "n/a"
                )
            ),
            (
                "Disagreement N:    "
                f"{comp['disagreement_n']}"
            ),
            (
                "On disagreement:  "
                + (
                    f"M6="
                    f"{comp['m6_accuracy_on_disagreement']*100:.2f}% "
                    f"M2b="
                    f"{comp['m2b_accuracy_on_disagreement']*100:.2f}%"
                    if comp[
                        "m6_accuracy_on_disagreement"
                    ] is not None
                    else "n/a"
                )
            ),
            "",
            "HIGH-CONFIDENCE SELECTIVITY",
            "-" * 118,
            (
                f"{'THRESH':>7s} "
                f"{'M2 N':>8s} "
                f"{'M2 ACC':>9s} "
                f"{'M6 N':>8s} "
                f"{'M6 ACC':>9s}"
            ),
        ]

        for threshold in (
            "0.55",
            "0.60",
            "0.65",
            "0.70",
            "0.75",
            "0.80",
            "0.85",
            "0.90",
        ):
            a = m2_selectivity[
                threshold
            ]

            b = m6_selectivity[
                threshold
            ]

            a_acc = (
                f"{a['accuracy']*100:8.2f}%"
                if a[
                    "accuracy"
                ] is not None
                else "     n/a"
            )

            b_acc = (
                f"{b['accuracy']*100:8.2f}%"
                if b[
                    "accuracy"
                ] is not None
                else "     n/a"
            )

            lines.append(
                f"{threshold:>7s} "
                f"{a['n']:8d} "
                f"{a_acc:>9s} "
                f"{b['n']:8d} "
                f"{b_acc:>9s}"
            )

        lines.extend(
            [
                "",
                (
                    "IMPORTANT: M6 is evaluated "
                    "only on Development 2025."
                ),
                (
                    "The 2026 archive is not used "
                    "for M6 model selection."
                ),
            ]
        )

        text_path.write_text(
            "\n".join(
                lines
            )
            + "\n"
        )

        self.stdout.write("")
        self.stdout.write(
            "\n".join(
                lines
            )
        )

        self.stdout.write("")
        self.stdout.write(
            f"Report: {text_path}"
        )

        self.stdout.write(
            f"JSON:   {report_path}"
        )

        self.stdout.write(
            f"Preds:  {predictions_path}"
        )
