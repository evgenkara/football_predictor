"""Run M5 FP4A Rich-Stats Specialist.

Important:
- training: Arena TRAIN 2023-2024
- evaluation: DEVELOPMENT 2025 only
- archive holdout 2026 is deliberately NOT evaluated here
- comparison M3b uses exactly the same eligible development matches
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

from predictions.services.model_arena.models.context_features import (
    FEATURE_NAMES as FP3_FEATURE_NAMES,
)

from predictions.services.model_arena.models.direct_hgb_context import (
    predict_probabilities as predict_m3b,
)

from predictions.services.model_arena.models.direct_hgb_rich_stats import (
    FEATURE_NAMES,
    FEATURE_PACK,
    MODEL_KEY,
    MODEL_NAME,
    build_train_and_development_rows,
    fit_model,
    predict_probabilities,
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


RESEARCH_GENERATION = (
    "fp4a_v2"
)


def sha256(
    path,
):
    digest = hashlib.sha256()

    with path.open(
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


def ids_digest(
    ids,
):
    return hashlib.sha256(
        "".join(
            f"{match_id}\n"
            for match_id in ids
        ).encode(
            "ascii"
        )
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


def model_metrics(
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
                "outcome": (
                    target.outcome
                ),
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

    conf = np.max(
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
            conf
        )
    )

    return {
        "accuracy": accuracy,
        "mean_confidence": (
            mean_confidence
        ),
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

    conf = np.max(
        probabilities,
        axis=1,
    )

    output = {}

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
            conf >= threshold
        )

        n = int(
            np.sum(
                mask
            )
        )

        if not n:
            output[
                f"{threshold:.2f}"
            ] = {
                "n": 0,
                "accuracy": None,
                "mean_confidence": None,
            }
            continue

        output[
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
                    conf[mask]
                )
            ),
        }

    return output


def complementarity(
    targets,
    m5,
    m3,
):
    y = np.asarray(
        [
            target.outcome
            for target in targets
        ],
        dtype=int,
    )

    p5 = np.argmax(
        m5,
        axis=1,
    )

    p3 = np.argmax(
        m3,
        axis=1,
    )

    c5 = (
        p5 == y
    )

    c3 = (
        p3 == y
    )

    agree = (
        p5 == p3
    )

    disagree = ~agree

    oracle = (
        c5 | c3
    )

    output = {
        "n": int(
            len(y)
        ),

        "argmax_agreement": float(
            np.mean(
                agree
            )
        ),

        "only_m5_correct": int(
            np.sum(
                c5 & ~c3
            )
        ),

        "only_m3b_correct": int(
            np.sum(
                c3 & ~c5
            )
        ),

        "both_correct": int(
            np.sum(
                c5 & c3
            )
        ),

        "both_wrong": int(
            np.sum(
                ~c5 & ~c3
            )
        ),

        "oracle_accuracy": float(
            np.mean(
                oracle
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

    if np.any(
        agree
    ):
        output[
            "agreement_accuracy"
        ] = float(
            np.mean(
                c5[agree]
            )
        )
    else:
        output[
            "agreement_accuracy"
        ] = None

    if np.any(
        disagree
    ):
        output[
            "m5_accuracy_on_disagreement"
        ] = float(
            np.mean(
                c5[
                    disagree
                ]
            )
        )

        output[
            "m3b_accuracy_on_disagreement"
        ] = float(
            np.mean(
                c3[
                    disagree
                ]
            )
        )

    else:
        output[
            "m5_accuracy_on_disagreement"
        ] = None

        output[
            "m3b_accuracy_on_disagreement"
        ] = None

    return output


def load_frozen_m3b(
    root,
):
    model_path = (
        root
        / "models"
        / "m3b_direct_hgb_context"
        / "model.joblib"
    )

    manifest_path = (
        root
        / "models"
        / "m3b_direct_hgb_context"
        / "manifest.json"
    )

    if not model_path.exists():
        raise CommandError(
            "Frozen M3b model missing"
        )

    if not manifest_path.exists():
        raise CommandError(
            "Frozen M3b manifest missing"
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
            "Frozen M3b artifact hash mismatch"
        )

    return (
        joblib.load(
            model_path
        ),
        actual,
    )


class Command(
    BaseCommand
):
    help = (
        "Run M5 FP4A Rich-Stats Specialist "
        "against frozen M3b on Development."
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
            / "model.joblib"
        )

        manifest_path = (
            model_dir
            / "manifest.json"
        )

        report_path = (
            output_root
            / "development_m5_rich_stats.json"
        )

        text_path = (
            output_root
            / "development_m5_rich_stats.txt"
        )

        predictions_path = (
            output_root
            / (
                "development_m5_rich_stats_"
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
                    + str(
                        path
                    )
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
            "Loading complete historical "
            "FP4A statistics..."
        )

        stats_by_match = (
            load_complete_fp4a_stats()
        )

        self.stdout.write(
            "Complete FP4A source matches: "
            f"{len(stats_by_match)}"
        )

        self.stdout.write(
            "Building leakage-safe "
            "Rich-Stats features..."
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

        train_y = rows[
            "train_y"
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

        self.stdout.write(
            f"Eligible TRAIN: "
            f"{len(train_y)}"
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

        if len(
            train_y
        ) < 30000:
            raise CommandError(
                "Unexpectedly small "
                "M5 training universe"
            )

        if len(
            dev_targets
        ) < 15000:
            raise CommandError(
                "Unexpectedly small "
                "M5 development universe"
            )

        train_digest = ids_digest(
            train_ids
        )

        dev_digest = ids_digest(
            dev_ids
        )

        # --------------------------------------------------
        # M5 artifact
        # --------------------------------------------------

        if model_path.exists():

            if not manifest_path.exists():
                raise CommandError(
                    "M5 model exists "
                    "without manifest"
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
                    "M5 artifact hash mismatch"
                )

            if (
                manifest.get(
                    "train_target_id_sha256"
                )
                != train_digest
            ):
                raise CommandError(
                    "M5 training universe "
                    "digest mismatch"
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
                    "M5 feature schema mismatch"
                )

            self.stdout.write(
                "Loading frozen M5 artifact..."
            )

            m5_model = (
                joblib.load(
                    model_path
                )
            )

        else:

            if manifest_path.exists():
                raise CommandError(
                    "Partial M5 artifact exists"
                )

            self.stdout.write(
                "Fitting M5 Direct HGB "
                "Rich-Stats Specialist..."
            )

            m5_model = fit_model(
                train_x,
                train_y,
            )

            model_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            temporary = (
                model_dir
                / ".model.joblib.tmp"
            )

            joblib.dump(
                m5_model,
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
                        train_y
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

                "hgb_parameters": (
                    HGB_COMMON_PARAMETERS
                ),

                "archive_holdout_evaluated": (
                    False
                ),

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
        # Frozen M3b comparator
        # --------------------------------------------------

        self.stdout.write(
            "Loading frozen M3b comparator..."
        )

        (
            m3_model,
            m3_hash,
        ) = load_frozen_m3b(
            frozen_root
        )

        self.stdout.write(
            "Predicting M5..."
        )

        p5 = predict_probabilities(
            m5_model,
            dev_x,
        )

        self.stdout.write(
            "Predicting frozen M3b "
            "on identical eligible matches..."
        )

        p3 = predict_m3b(
            m3_model,
            dev_fp3_x,
        )

        # --------------------------------------------------
        # Metrics
        # --------------------------------------------------

        m5_metrics = model_metrics(
            dev_targets,
            p5,
        )

        m3_metrics = model_metrics(
            dev_targets,
            p3,
        )

        m5_basic = basic_metrics(
            dev_targets,
            p5,
        )

        m3_basic = basic_metrics(
            dev_targets,
            p3,
        )

        m5_selectivity = (
            selectivity(
                dev_targets,
                p5,
            )
        )

        m3_selectivity = (
            selectivity(
                dev_targets,
                p3,
            )
        )

        comp = complementarity(
            dev_targets,
            p5,
            p3,
        )

        report = {
            "research_generation": (
                RESEARCH_GENERATION
            ),

            "evaluation_policy": {
                "train": (
                    "2023-2024 eligible "
                    "rich-stat targets"
                ),

                "evaluation": (
                    "2025 DEVELOPMENT "
                    "eligible targets only"
                ),

                "archive_2026_evaluated": (
                    False
                ),

                "note": (
                    "2026 archive was already "
                    "observed during earlier Arena "
                    "research and is deliberately "
                    "not used to select M5."
                ),
            },

            "eligibility": {
                "minimum_complete_fp4a_matches": (
                    ELIGIBILITY_MIN_MATCHES
                ),

                "lookback_days": (
                    ELIGIBILITY_DAYS
                ),

                "aggregation_window": (
                    RICH_WINDOW
                ),
            },

            "data": {
                "complete_fp4a_source_matches": (
                    len(
                        stats_by_match
                    )
                ),

                "train_n": (
                    len(
                        train_y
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

            "features": {
                "feature_pack": (
                    FEATURE_PACK
                ),

                "fp3_count": (
                    len(
                        FP3_FEATURE_NAMES
                    )
                ),

                "rich_count": (
                    len(
                        RICH_FEATURE_NAMES
                    )
                ),

                "total_count": (
                    len(
                        FEATURE_NAMES
                    )
                ),
            },

            "m5": {
                "metrics": (
                    m5_metrics
                ),

                "basic": (
                    m5_basic
                ),

                "selectivity": (
                    m5_selectivity
                ),

                "model_sha256": (
                    sha256(
                        model_path
                    )
                ),
            },

            "m3b_same_segment": {
                "metrics": (
                    m3_metrics
                ),

                "basic": (
                    m3_basic
                ),

                "selectivity": (
                    m3_selectivity
                ),

                "model_sha256": (
                    m3_hash
                ),
            },

            "delta_m5_minus_m3b": {
                "accuracy": (
                    m5_basic[
                        "accuracy"
                    ]
                    - m3_basic[
                        "accuracy"
                    ]
                ),

                "multiclass_logloss": (
                    m5_metrics[
                        "multiclass_logloss"
                    ]
                    - m3_metrics[
                        "multiclass_logloss"
                    ]
                ),

                "multiclass_brier": (
                    m5_metrics[
                        "multiclass_brier"
                    ]
                    - m3_metrics[
                        "multiclass_brier"
                    ]
                ),

                "draw_auc": (
                    m5_metrics[
                        "draw"
                    ][
                        "roc_auc"
                    ]
                    - m3_metrics[
                        "draw"
                    ][
                        "roc_auc"
                    ]
                ),

                "home_away_auc": (
                    m5_metrics[
                        "home_away"
                    ][
                        "roc_auc"
                    ]
                    - m3_metrics[
                        "home_away"
                    ][
                        "roc_auc"
                    ]
                ),
            },

            "complementarity": (
                comp
            ),
        }

        atomic_json(
            report_path,
            report,
        )

        # --------------------------------------------------
        # Immutable predictions
        # --------------------------------------------------

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            for (
                target,
                a,
                b,
            ) in zip(
                dev_targets,
                p5,
                p3,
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

                            "m5": [
                                float(x)
                                for x in a
                            ],

                            "m3b": [
                                float(x)
                                for x in b
                            ],
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        # --------------------------------------------------
        # Human-readable report
        # --------------------------------------------------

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
                "M5 FP4A RICH-STATS SPECIALIST"
            ),
            "=" * 118,
            "",
            (
                "Research generation: "
                f"{RESEARCH_GENERATION}"
            ),
            (
                "Archive 2026 evaluated: NO"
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
                f"{RICH_WINDOW} eligible rich-stat matches"
            ),
            "",
            (
                f"Complete FP4A source matches: "
                f"{len(stats_by_match)}"
            ),
            (
                f"Eligible TRAIN:       "
                f"{len(train_y)}"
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
                "M3b FP3",
                m3_metrics,
                m3_basic,
            ),
            metric_line(
                "M5 FP4A",
                m5_metrics,
                m5_basic,
            ),
            "",
            "M5 - M3b",
            "-" * 118,
            (
                "Accuracy: "
                f"{report['delta_m5_minus_m3b']['accuracy']*100:+.3f} pp"
            ),
            (
                "LogLoss:  "
                f"{report['delta_m5_minus_m3b']['multiclass_logloss']:+.6f}"
            ),
            (
                "Brier:    "
                f"{report['delta_m5_minus_m3b']['multiclass_brier']:+.6f}"
            ),
            (
                "Draw AUC: "
                f"{report['delta_m5_minus_m3b']['draw_auc']:+.6f}"
            ),
            (
                "H/A AUC:  "
                f"{report['delta_m5_minus_m3b']['home_away_auc']:+.6f}"
            ),
            "",
            "COMPLEMENTARITY",
            "-" * 118,
            (
                f"Argmax agreement: "
                f"{comp['argmax_agreement']*100:.2f}%"
            ),
            (
                f"Only M5 correct:   "
                f"{comp['only_m5_correct']}"
            ),
            (
                f"Only M3b correct:  "
                f"{comp['only_m3b_correct']}"
            ),
            (
                f"Both correct:      "
                f"{comp['both_correct']}"
            ),
            (
                f"Both wrong:        "
                f"{comp['both_wrong']}"
            ),
            (
                f"Oracle accuracy:   "
                f"{comp['oracle_accuracy']*100:.2f}%"
            ),
            (
                f"Agreement N:       "
                f"{comp['agreement_n']} "
                f"ACC="
                f"{comp['agreement_accuracy']*100:.2f}%"
                if comp[
                    "agreement_accuracy"
                ] is not None
                else "Agreement N: 0"
            ),
            (
                f"Disagreement N:    "
                f"{comp['disagreement_n']}"
            ),
            (
                "On disagreement: "
                f"M5="
                f"{comp['m5_accuracy_on_disagreement']*100:.2f}% "
                f"M3b="
                f"{comp['m3b_accuracy_on_disagreement']*100:.2f}%"
                if comp[
                    "m5_accuracy_on_disagreement"
                ] is not None
                else "On disagreement: n/a"
            ),
            "",
            "HIGH-CONFIDENCE SELECTIVITY",
            "-" * 118,
            (
                f"{'THRESH':>7s} "
                f"{'M3 N':>8s} "
                f"{'M3 ACC':>9s} "
                f"{'M5 N':>8s} "
                f"{'M5 ACC':>9s}"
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
            a = m3_selectivity[
                threshold
            ]

            b = m5_selectivity[
                threshold
            ]

            a_acc = (
                f"{a['accuracy']*100:8.2f}%"
                if a["accuracy"] is not None
                else "     n/a"
            )

            b_acc = (
                f"{b['accuracy']*100:8.2f}%"
                if b["accuracy"] is not None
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
                    "IMPORTANT: this experiment "
                    "does not use Archive 2026."
                ),
                (
                    "M5 should be judged against "
                    "frozen M3b on this identical "
                    "rich-history segment, not "
                    "against M3b's all-match score."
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
