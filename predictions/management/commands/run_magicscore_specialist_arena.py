"""Compare M2b/M3b/M4/M5/M6 on identical FP4A Development segment."""

import gzip
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np

from django.core.management.base import (
    BaseCommand,
    CommandError,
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

from predictions.services.model_arena.models.direct_hgb_context import (
    build_train_and_development_rows as build_fp3_rows,
)

from predictions.services.model_arena.models.two_stage import (
    predict_probabilities as predict_m4,
)

from predictions.services.model_arena.prospective_v2 import (
    load_models,
)


MODEL_NAMES = (
    "M2b",
    "M3b",
    "M4",
    "M5",
    "M6",
)


def load_jsonl_gz(path):
    rows = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            if line.strip():
                rows.append(
                    json.loads(line)
                )

    return rows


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
                "outcome": target.outcome,
                "probabilities": (
                    validate_probability_vector(
                        probability
                    )
                ),
            }
        )

    summary = summarize_predictions(
        rows
    )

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

    summary["accuracy"] = float(
        np.mean(
            pred == y
        )
    )

    summary["mean_confidence"] = float(
        np.mean(
            confidence
        )
    )

    return summary


def vote_summary(
    actual,
    predictions,
    probabilities,
):
    n = len(
        actual
    )

    vote_count = np.zeros(
        n,
        dtype=int,
    )

    voted_outcome = np.zeros(
        n,
        dtype=int,
    )

    voted_probability_mean = np.zeros(
        n,
        dtype=float,
    )

    voted_probability_std = np.zeros(
        n,
        dtype=float,
    )

    for i in range(
        n
    ):
        votes = np.asarray(
            [
                predictions[
                    name
                ][i]
                for name in MODEL_NAMES
            ],
            dtype=int,
        )

        counts = np.bincount(
            votes,
            minlength=3,
        )

        winner = int(
            np.argmax(
                counts
            )
        )

        vote_count[i] = int(
            counts[
                winner
            ]
        )

        voted_outcome[i] = (
            winner
        )

        p = np.asarray(
            [
                probabilities[
                    name
                ][i, winner]
                for name in MODEL_NAMES
            ],
            dtype=float,
        )

        voted_probability_mean[i] = float(
            np.mean(
                p
            )
        )

        voted_probability_std[i] = float(
            np.std(
                p
            )
        )

    correct = (
        voted_outcome
        == actual
    )

    output = {}

    for votes in (
        2,
        3,
        4,
        5,
    ):
        mask = (
            vote_count == votes
        )

        count = int(
            np.sum(
                mask
            )
        )

        output[
            f"exact_{votes}_of_5"
        ] = {
            "n": count,

            "coverage": (
                count / n
            ),

            "accuracy": (
                float(
                    np.mean(
                        correct[
                            mask
                        ]
                    )
                )
                if count
                else None
            ),

            "mean_probability": (
                float(
                    np.mean(
                        voted_probability_mean[
                            mask
                        ]
                    )
                )
                if count
                else None
            ),

            "mean_dispersion": (
                float(
                    np.mean(
                        voted_probability_std[
                            mask
                        ]
                    )
                )
                if count
                else None
            ),
        }

    for minimum in (
        3,
        4,
        5,
    ):
        mask = (
            vote_count
            >= minimum
        )

        count = int(
            np.sum(
                mask
            )
        )

        errors = (
            mask
            & ~correct
        )

        missed_draw = int(
            np.sum(
                errors
                & (actual == 1)
                & (voted_outcome != 1)
            )
        )

        wrong_ha = int(
            np.sum(
                errors
                & np.isin(
                    actual,
                    [0, 2],
                )
                & np.isin(
                    voted_outcome,
                    [0, 2],
                )
                & (
                    voted_outcome
                    != actual
                )
            )
        )

        output[
            f"at_least_{minimum}_of_5"
        ] = {
            "n": count,

            "coverage": (
                count / n
            ),

            "accuracy": (
                float(
                    np.mean(
                        correct[
                            mask
                        ]
                    )
                )
                if count
                else None
            ),

            "mean_probability": (
                float(
                    np.mean(
                        voted_probability_mean[
                            mask
                        ]
                    )
                )
                if count
                else None
            ),

            "mean_dispersion": (
                float(
                    np.mean(
                        voted_probability_std[
                            mask
                        ]
                    )
                )
                if count
                else None
            ),

            "errors": int(
                np.sum(
                    errors
                )
            ),

            "missed_draw_errors": (
                missed_draw
            ),

            "wrong_home_away_errors": (
                wrong_ha
            ),
        }

    return (
        output,
        vote_count,
        voted_outcome,
        voted_probability_mean,
        voted_probability_std,
    )


class Command(
    BaseCommand
):
    help = (
        "Run five-model Specialist Arena "
        "on identical FP4A Development segment."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--v1-root",
            default=(
                "artifacts/model_arena/v1"
            ),
        )

        parser.add_argument(
            "--fp4-root",
            default=(
                "artifacts/model_arena/fp4a_v2"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        v1_root = (
            Path(
                options[
                    "v1_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        fp4_root = (
            Path(
                options[
                    "fp4_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        m5_path = (
            fp4_root
            / (
                "development_m5_rich_stats_"
                "predictions.jsonl.gz"
            )
        )

        m6_path = (
            fp4_root
            / (
                "development_m6_poisson_rich_stats_"
                "predictions.jsonl.gz"
            )
        )

        output_json = (
            fp4_root
            / "specialist_arena_development.json"
        )

        output_txt = (
            fp4_root
            / "specialist_arena_development.txt"
        )

        output_predictions = (
            fp4_root
            / "specialist_arena_development_predictions.jsonl.gz"
        )

        for path in (
            output_json,
            output_txt,
            output_predictions,
        ):
            if path.exists():
                raise CommandError(
                    "Refusing to overwrite: "
                    + str(path)
                )

        if not m5_path.exists():
            raise CommandError(
                f"Missing M5 predictions: {m5_path}"
            )

        if not m6_path.exists():
            raise CommandError(
                f"Missing M6 predictions: {m6_path}"
            )

        self.stdout.write(
            "Loading M5/M6 prediction artifacts..."
        )

        m5_rows = (
            load_jsonl_gz(
                m5_path
            )
        )

        m6_rows = (
            load_jsonl_gz(
                m6_path
            )
        )

        m5_map = {
            int(
                row["match_id"]
            ): row
            for row in m5_rows
        }

        m6_map = {
            int(
                row["match_id"]
            ): row
            for row in m6_rows
        }

        if (
            set(
                m5_map
            )
            != set(
                m6_map
            )
        ):
            raise CommandError(
                "M5/M6 prediction universes differ"
            )

        match_ids = [
            int(
                row["match_id"]
            )
            for row in m5_rows
        ]

        if len(
            match_ids
        ) != 25790:
            raise CommandError(
                f"Unexpected specialist universe: "
                f"{len(match_ids)}"
            )

        self.stdout.write(
            f"Specialist universe: "
            f"{len(match_ids)}"
        )

        # --------------------------------------------------
        # Build frozen FP3 features so M4 can be evaluated
        # on exactly the same rows.
        # --------------------------------------------------

        self.stdout.write(
            "Rebuilding frozen FP3 Development features..."
        )

        all_targets = [
            target
            for target in build_targets()
            if (
                target.kickoff
                < DEVELOPMENT_END
            )
        ]

        fp3_rows = (
            build_fp3_rows(
                all_targets
            )
        )

        fp3_targets = (
            fp3_rows[
                "development_targets"
            ]
        )

        fp3_x = (
            fp3_rows[
                "development_x"
            ]
        )

        fp3_by_id = {
            target.match_id: (
                target,
                fp3_x[index],
            )
            for index, target
            in enumerate(
                fp3_targets
            )
        }

        missing = [
            match_id
            for match_id
            in match_ids
            if match_id
            not in fp3_by_id
        ]

        if missing:
            raise CommandError(
                f"FP3 missing specialist matches: "
                f"{len(missing)}"
            )

        targets = []

        selected_fp3 = []

        for match_id in match_ids:
            target, features = (
                fp3_by_id[
                    match_id
                ]
            )

            targets.append(
                target
            )

            selected_fp3.append(
                features
            )

        selected_fp3 = (
            np.asarray(
                selected_fp3,
                dtype=float,
            )
        )

        # --------------------------------------------------
        # Verify labels stored in M5/M6.
        # --------------------------------------------------

        for target in targets:

            match_id = (
                target.match_id
            )

            actual = int(
                target.outcome
            )

            if int(
                m5_map[
                    match_id
                ][
                    "actual_outcome"
                ]
            ) != actual:
                raise CommandError(
                    f"M5 label mismatch: "
                    f"{match_id}"
                )

            if int(
                m6_map[
                    match_id
                ][
                    "actual_outcome"
                ]
            ) != actual:
                raise CommandError(
                    f"M6 label mismatch: "
                    f"{match_id}"
                )

        # --------------------------------------------------
        # Existing four matrices.
        # --------------------------------------------------

        p2 = np.asarray(
            [
                m6_map[
                    match_id
                ]["m2b"]
                for match_id
                in match_ids
            ],
            dtype=float,
        )

        p3 = np.asarray(
            [
                m5_map[
                    match_id
                ]["m3b"]
                for match_id
                in match_ids
            ],
            dtype=float,
        )

        p5 = np.asarray(
            [
                m5_map[
                    match_id
                ]["m5"]
                for match_id
                in match_ids
            ],
            dtype=float,
        )

        p6 = np.asarray(
            [
                m6_map[
                    match_id
                ]["m6"]
                for match_id
                in match_ids
            ],
            dtype=float,
        )

        self.stdout.write(
            "Loading frozen M4..."
        )

        _, _, m4_model = (
            load_models(
                v1_root
            )
        )

        self.stdout.write(
            "Predicting M4 on identical segment..."
        )

        p4 = predict_m4(
            m4_model,
            selected_fp3,
        )

        probabilities = {
            "M2b": p2,
            "M3b": p3,
            "M4": p4,
            "M5": p5,
            "M6": p6,
        }

        actual = np.asarray(
            [
                target.outcome
                for target in targets
            ],
            dtype=int,
        )

        predictions = {
            name: np.argmax(
                matrix,
                axis=1,
            )
            for name, matrix
            in probabilities.items()
        }

        correctness = {
            name: (
                predictions[
                    name
                ]
                == actual
            )
            for name in MODEL_NAMES
        }

        # --------------------------------------------------
        # Single model metrics.
        # --------------------------------------------------

        metrics = {
            name: model_metrics(
                targets,
                probabilities[
                    name
                ],
            )
            for name in MODEL_NAMES
        }

        # --------------------------------------------------
        # Agreement matrix.
        # --------------------------------------------------

        agreement = {}

        correction = {}

        for name_a in MODEL_NAMES:

            agreement[
                name_a
            ] = {}

            correction[
                name_a
            ] = {}

            for name_b in MODEL_NAMES:

                agreement[
                    name_a
                ][
                    name_b
                ] = float(
                    np.mean(
                        predictions[
                            name_a
                        ]
                        == predictions[
                            name_b
                        ]
                    )
                )

                correction[
                    name_a
                ][
                    name_b
                ] = int(
                    np.sum(
                        correctness[
                            name_a
                        ]
                        & ~correctness[
                            name_b
                        ]
                    )
                )

        # --------------------------------------------------
        # Five-model voting.
        # --------------------------------------------------

        (
            voting,
            vote_count,
            voted_outcome,
            voted_probability_mean,
            voted_probability_std,
        ) = vote_summary(
            actual,
            predictions,
            probabilities,
        )

        # --------------------------------------------------
        # Oracle and unique contribution.
        # --------------------------------------------------

        correct_matrix = np.column_stack(
            [
                correctness[
                    name
                ]
                for name in MODEL_NAMES
            ]
        )

        any_correct = np.any(
            correct_matrix,
            axis=1,
        )

        all_correct = np.all(
            correct_matrix,
            axis=1,
        )

        unique_correct = {}

        for index, name in enumerate(
            MODEL_NAMES
        ):
            others = np.delete(
                correct_matrix,
                index,
                axis=1,
            )

            unique_correct[
                name
            ] = int(
                np.sum(
                    correct_matrix[
                        :,
                        index
                    ]
                    & ~np.any(
                        others,
                        axis=1,
                    )
                )
            )

        oracle = {
            "any_model_correct_n": int(
                np.sum(
                    any_correct
                )
            ),

            "oracle_accuracy": float(
                np.mean(
                    any_correct
                )
            ),

            "all_models_correct_n": int(
                np.sum(
                    all_correct
                )
            ),

            "all_models_correct_rate": float(
                np.mean(
                    all_correct
                )
            ),

            "all_models_wrong_n": int(
                np.sum(
                    ~any_correct
                )
            ),

            "unique_correct": (
                unique_correct
            ),
        }

        # --------------------------------------------------
        # Vote pattern distribution.
        # --------------------------------------------------

        pattern_counter = Counter()

        for i in range(
            len(
                actual
            )
        ):
            votes = tuple(
                int(
                    predictions[
                        name
                    ][i]
                )
                for name in MODEL_NAMES
            )

            pattern_counter[
                votes
            ] += 1

        top_patterns = [
            {
                "votes": list(
                    pattern
                ),

                "n": count,
            }
            for pattern, count
            in pattern_counter.most_common(
                25
            )
        ]

        report = {
            "segment": (
                "FP4A eligible Development 2025"
            ),

            "n": len(
                targets
            ),

            "models": (
                metrics
            ),

            "pairwise_argmax_agreement": (
                agreement
            ),

            "correction_matrix": (
                correction
            ),

            "voting": (
                voting
            ),

            "oracle": (
                oracle
            ),

            "top_vote_patterns": (
                top_patterns
            ),
        }

        output_json.write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        # --------------------------------------------------
        # Save aligned five-model predictions.
        # --------------------------------------------------

        with gzip.open(
            output_predictions,
            "wt",
            encoding="utf-8",
        ) as stream:

            for i, target in enumerate(
                targets
            ):
                stream.write(
                    json.dumps(
                        {
                            "match_id": (
                                target.match_id
                            ),

                            "kickoff": (
                                target.kickoff
                                .isoformat()
                            ),

                            "actual": int(
                                actual[
                                    i
                                ]
                            ),

                            "M2b": [
                                float(x)
                                for x in p2[
                                    i
                                ]
                            ],

                            "M3b": [
                                float(x)
                                for x in p3[
                                    i
                                ]
                            ],

                            "M4": [
                                float(x)
                                for x in p4[
                                    i
                                ]
                            ],

                            "M5": [
                                float(x)
                                for x in p5[
                                    i
                                ]
                            ],

                            "M6": [
                                float(x)
                                for x in p6[
                                    i
                                ]
                            ],

                            "vote_count": int(
                                vote_count[
                                    i
                                ]
                            ),

                            "voted_outcome": int(
                                voted_outcome[
                                    i
                                ]
                            ),

                            "vote_probability_mean": float(
                                voted_probability_mean[
                                    i
                                ]
                            ),

                            "vote_probability_std": float(
                                voted_probability_std[
                                    i
                                ]
                            ),
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        # --------------------------------------------------
        # Human-readable output.
        # --------------------------------------------------

        lines = [
            "=" * 120,
            (
                "MAGICSCORE SPECIALIST ARENA — "
                "M2b / M3b / M4 / M5 / M6"
            ),
            "=" * 120,
            "",
            (
                "Segment: FP4A eligible "
                "Development 2025"
            ),
            (
                f"N: {len(targets)}"
            ),
            "",
            "MODEL SCORECARD",
            "-" * 120,
        ]

        for name in MODEL_NAMES:
            m = metrics[
                name
            ]

            lines.append(
                f"{name:5s} "
                f"ACC="
                f"{m['accuracy']*100:6.2f}% "
                f"LL="
                f"{m['multiclass_logloss']:.6f} "
                f"BR="
                f"{m['multiclass_brier']:.6f} "
                f"DRAW_AUC="
                f"{m['draw']['roc_auc']:.6f} "
                f"HA_AUC="
                f"{m['home_away']['roc_auc']:.6f} "
                f"CONF="
                f"{m['mean_confidence']*100:6.2f}%"
            )

        lines.extend(
            [
                "",
                "PAIRWISE ARGMAX AGREEMENT",
                "-" * 120,
                (
                    f"{'':8s}"
                    + "".join(
                        f"{name:>10s}"
                        for name
                        in MODEL_NAMES
                    )
                ),
            ]
        )

        for a in MODEL_NAMES:
            lines.append(
                f"{a:8s}"
                + "".join(
                    f"{agreement[a][b]*100:9.2f}%"
                    for b in MODEL_NAMES
                )
            )

        lines.extend(
            [
                "",
                (
                    "CORRECTION MATRIX "
                    "(ROW correct while COLUMN wrong)"
                ),
                "-" * 120,
                (
                    f"{'':8s}"
                    + "".join(
                        f"{name:>10s}"
                        for name
                        in MODEL_NAMES
                    )
                ),
            ]
        )

        for a in MODEL_NAMES:
            lines.append(
                f"{a:8s}"
                + "".join(
                    f"{correction[a][b]:10d}"
                    for b in MODEL_NAMES
                )
            )

        lines.extend(
            [
                "",
                "FIVE-MODEL CONSENSUS",
                "-" * 120,
            ]
        )

        for key in (
            "exact_2_of_5",
            "exact_3_of_5",
            "exact_4_of_5",
            "exact_5_of_5",
            "at_least_3_of_5",
            "at_least_4_of_5",
            "at_least_5_of_5",
        ):
            row = voting[
                key
            ]

            acc = (
                f"{row['accuracy']*100:.2f}%"
                if row[
                    "accuracy"
                ] is not None
                else "n/a"
            )

            mean_p = (
                f"{row['mean_probability']:.4f}"
                if row[
                    "mean_probability"
                ] is not None
                else "n/a"
            )

            dispersion = (
                f"{row['mean_dispersion']:.4f}"
                if row[
                    "mean_dispersion"
                ] is not None
                else "n/a"
            )

            lines.append(
                f"{key:18s} "
                f"N={row['n']:6d} "
                f"COV="
                f"{row['coverage']*100:6.2f}% "
                f"ACC={acc:>7s} "
                f"MEAN_P={mean_p:>7s} "
                f"DISP={dispersion:>7s}"
            )

        lines.extend(
            [
                "",
                "ORACLE / UNIQUE CONTRIBUTION",
                "-" * 120,
                (
                    "Oracle accuracy: "
                    f"{oracle['oracle_accuracy']*100:.2f}%"
                ),
                (
                    "All models correct: "
                    f"{oracle['all_models_correct_n']} "
                    f"("
                    f"{oracle['all_models_correct_rate']*100:.2f}%"
                    f")"
                ),
                (
                    "All models wrong: "
                    f"{oracle['all_models_wrong_n']}"
                ),
                "",
            ]
        )

        for name in MODEL_NAMES:
            lines.append(
                f"Only {name} correct: "
                f"{unique_correct[name]}"
            )

        lines.extend(
            [
                "",
                "ERROR STRUCTURE BY CONSENSUS",
                "-" * 120,
            ]
        )

        for key in (
            "at_least_3_of_5",
            "at_least_4_of_5",
            "at_least_5_of_5",
        ):
            row = voting[
                key
            ]

            lines.append(
                f"{key:18s} "
                f"errors={row['errors']:5d} "
                f"missed_draw="
                f"{row['missed_draw_errors']:5d} "
                f"wrong_HA="
                f"{row['wrong_home_away_errors']:5d}"
            )

        output_txt.write_text(
            "\n".join(
                lines
            )
            + "\n"
        )

        self.stdout.write(
            "\n".join(
                lines
            )
        )

        self.stdout.write("")
        self.stdout.write(
            f"Report: {output_txt}"
        )

        self.stdout.write(
            f"JSON:   {output_json}"
        )

        self.stdout.write(
            f"Preds:  {output_predictions}"
        )
