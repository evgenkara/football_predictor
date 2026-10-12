"""Run M4 Two-Stage model in Magicscore Model Arena."""

import gzip
import hashlib
import json
import os
from pathlib import Path

import joblib

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.magicscore_v091.constants import (
    HGB_COMMON_PARAMETERS,
)
from predictions.services.model_arena.config import (
    ARENA_VERSION,
    DEVELOPMENT_END,
)
from predictions.services.model_arena.dataset import (
    build_targets,
)
from predictions.services.model_arena.metrics import (
    summarize_predictions,
    validate_probability_vector,
)
from predictions.services.model_arena.models.two_stage import (
    FEATURE_NAMES,
    FEATURE_PACK,
    MODEL_KEY,
    MODEL_NAME,
    build_train_and_development_rows,
    fit_models,
    predict_probabilities,
)


def sha256(path):
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(
                1024 * 1024
            ),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def atomic_json(path, payload):
    temporary = path.with_name(
        "." + path.name + ".tmp"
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


class Command(BaseCommand):
    help = (
        "Run M4 Two-Stage Draw/H-A "
        "in Magicscore Model Arena."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--arena-version",
            default=ARENA_VERSION,
        )

        parser.add_argument(
            "--output-root",
            default="artifacts/model_arena",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        version = options[
            "arena_version"
        ]

        if version != ARENA_VERSION:
            raise CommandError(
                f"Unsupported Arena version: {version}"
            )

        root = (
            Path(
                options["output_root"]
            )
            .expanduser()
            .resolve()
            / version
        )

        dataset_manifest_path = (
            root
            / "dataset_manifest.json"
        )

        if not dataset_manifest_path.exists():
            raise CommandError(
                "Arena dataset manifest missing"
            )

        dataset_manifest = json.loads(
            dataset_manifest_path.read_text()
        )

        model_dir = (
            root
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
            root
            / "development_m4_two_stage.json"
        )

        text_path = (
            root
            / "development_m4_two_stage.txt"
        )

        predictions_path = (
            root
            / (
                "development_m4_two_stage_"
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
                    "Refusing to overwrite: "
                    + str(path)
                )

        self.stdout.write(
            "Loading Arena universe..."
        )

        targets = [
            target
            for target in build_targets()
            if (
                target.kickoff
                < DEVELOPMENT_END
            )
        ]

        self.stdout.write(
            "Building leakage-safe FP3 "
            "two-stage features..."
        )

        rows = (
            build_train_and_development_rows(
                targets
            )
        )

        train_x = rows[
            "train_x"
        ]

        train_outcomes = rows[
            "train_outcomes"
        ]

        train_match_ids = rows[
            "train_match_ids"
        ]

        development_x = rows[
            "development_x"
        ]

        development_targets = rows[
            "development_targets"
        ]

        expected_train = (
            dataset_manifest[
                "periods"
            ]["train"][
                "target_count"
            ]
        )

        expected_dev = (
            dataset_manifest[
                "periods"
            ]["development"][
                "target_count"
            ]
        )

        if len(train_outcomes) != expected_train:
            raise CommandError(
                "M4 training universe mismatch"
            )

        if (
            len(development_targets)
            != expected_dev
        ):
            raise CommandError(
                "M4 development universe mismatch"
            )

        target_digest = hashlib.sha256(
            "".join(
                f"{match_id}\n"
                for match_id
                in train_match_ids
            ).encode("ascii")
        ).hexdigest()

        expected_digest = (
            dataset_manifest[
                "periods"
            ]["train"][
                "target_id_sha256"
            ]
        )

        if target_digest != expected_digest:
            raise CommandError(
                "M4 target digest mismatch"
            )

        if model_path.exists():
            if not manifest_path.exists():
                raise CommandError(
                    "M4 artifact without manifest"
                )

            manifest = json.loads(
                manifest_path.read_text()
            )

            if (
                sha256(model_path)
                != manifest.get(
                    "model_sha256"
                )
            ):
                raise CommandError(
                    "M4 artifact hash mismatch"
                )

            self.stdout.write(
                "Loading frozen M4 artifact..."
            )

            models = joblib.load(
                model_path
            )

        else:
            self.stdout.write(
                "Fitting M4 Draw specialist..."
            )

            models = fit_models(
                train_x,
                train_outcomes,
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
                models,
                temporary,
            )

            os.replace(
                temporary,
                model_path,
            )

            manifest = {
                "model_key": MODEL_KEY,
                "model_name": MODEL_NAME,
                "feature_pack": FEATURE_PACK,
                "training_target_count": (
                    len(train_outcomes)
                ),
                "side_training_count": (
                    models[
                        "side_training_count"
                    ]
                ),
                "training_target_id_sha256": (
                    target_digest
                ),
                "features": list(
                    FEATURE_NAMES
                ),
                "architecture": {
                    "stage_1": (
                        "binary draw vs non-draw HGB"
                    ),
                    "stage_2": (
                        "binary home vs away HGB "
                        "trained on non-draws"
                    ),
                },
                "parameters": dict(
                    HGB_COMMON_PARAMETERS
                ),
                "same_kickoff_safe": True,
                "uses_bookmaker_data": False,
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

        self.stdout.write(
            "Predicting development..."
        )

        probability_matrix = (
            predict_probabilities(
                models,
                development_x,
            )
        )

        metric_rows = []

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            for (
                target,
                probabilities,
            ) in zip(
                development_targets,
                probability_matrix,
            ):
                probabilities = (
                    validate_probability_vector(
                        probabilities
                    )
                )

                metric_rows.append(
                    {
                        "outcome": target.outcome,
                        "probabilities": (
                            probabilities
                        ),
                    }
                )

                stream.write(
                    json.dumps(
                        {
                            "match_id": (
                                target.match_id
                            ),
                            "kickoff": (
                                target.kickoff.isoformat()
                            ),
                            "tournament_id": (
                                target.tournament_id
                            ),
                            "actual_outcome": (
                                target.outcome
                            ),
                            "p_home": (
                                probabilities[0]
                            ),
                            "p_draw": (
                                probabilities[1]
                            ),
                            "p_away": (
                                probabilities[2]
                            ),
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        metrics = summarize_predictions(
            metric_rows
        )

        report = {
            "arena_version": version,
            "stage": "development",
            "model_key": MODEL_KEY,
            "model_name": MODEL_NAME,
            "feature_pack": FEATURE_PACK,
            "training_target_count": (
                len(train_outcomes)
            ),
            "evaluation_target_count": (
                expected_dev
            ),
            "coverage": (
                metrics["n"]
                / expected_dev
            ),
            "metrics": metrics,
        }

        atomic_json(
            report_path,
            report,
        )

        draw = metrics["draw"]
        ha = metrics["home_away"]

        lines = [
            "MAGICSCORE MODEL ARENA",
            "",
            "Stage: development",
            f"Model: {MODEL_NAME}",
            f"Feature pack: {FEATURE_PACK}",
            "",
            f"Training targets: {len(train_outcomes)}",
            f"Evaluation targets: {expected_dev}",
            "",
            f"Accuracy: {metrics['accuracy']*100:.2f}%",
            f"Logloss: {metrics['multiclass_logloss']:.6f}",
            f"Brier: {metrics['multiclass_brier']:.6f}",
            f"Mean confidence: {metrics['mean_confidence']*100:.2f}%",
            f"Calibration gap: {metrics['calibration_gap']*100:+.2f} pp",
            "",
            f"Predicted H/D/A: {metrics['predicted_counts']}",
            "",
            f"Actual draw rate: {draw['prevalence']*100:.2f}%",
            f"Draw AUC: {draw['roc_auc']:.6f}",
            f"Draw AP: {draw['average_precision']:.6f}",
            f"P(D)|draw: {draw['mean_p_draw_actual_draw']:.6f}",
            f"P(D)|non-draw: {draw['mean_p_draw_non_draw']:.6f}",
            "",
            f"H/A N: {ha['n']}",
            f"H/A accuracy: {ha['accuracy']*100:.2f}%",
            f"H/A AUC: {ha['roc_auc']:.6f}",
            f"H/A logloss: {ha['logloss']:.6f}",
            f"H/A Brier: {ha['brier']:.6f}",
        ]

        text_path.write_text(
            "\n".join(lines)
            + "\n"
        )

        self.stdout.write("")
        self.stdout.write(
            "\n".join(lines)
        )
