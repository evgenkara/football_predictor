"""Run M2b Poisson Context in Magicscore Model Arena."""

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
from predictions.services.model_arena.models.poisson_context import (
    FEATURE_NAMES,
    FEATURE_PACK,
    LAMBDA_MAX,
    LAMBDA_MIN,
    MODEL_KEY,
    MODEL_NAME,
    build_train_and_development_rows,
    fit_models,
    lambdas_to_probabilities,
    predict_lambdas,
)


def _sha256(path):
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


def _atomic_json(path, payload):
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


class Command(BaseCommand):
    help = (
        "Run M2b Poisson Context "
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
            / "development_m2b_poisson_context.json"
        )

        text_path = (
            root
            / "development_m2b_poisson_context.txt"
        )

        predictions_path = (
            root
            / (
                "development_m2b_poisson_context_"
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
            "Loading Arena universe..."
        )

        targets = [
            target
            for target in build_targets()
            if target.kickoff
            < DEVELOPMENT_END
        ]

        self.stdout.write(
            "Building leakage-safe M2b "
            "FP3 context goal-model features..."
        )

        rows = (
            build_train_and_development_rows(
                targets
            )
        )

        train_x = rows["train_x"]

        home_y = rows[
            "train_home_y"
        ]

        away_y = rows[
            "train_away_y"
        ]

        train_match_ids = rows[
            "train_match_ids"
        ]

        development_targets = rows[
            "development_targets"
        ]

        development_x = rows[
            "development_x"
        ]

        expected_train = (
            dataset_manifest[
                "periods"
            ]["train"][
                "target_count"
            ]
        )

        expected_development = (
            dataset_manifest[
                "periods"
            ]["development"][
                "target_count"
            ]
        )

        if len(home_y) != expected_train:
            raise CommandError(
                "M2b training universe mismatch: "
                f"{len(home_y)} "
                f"!= {expected_train}"
            )

        if (
            len(development_targets)
            != expected_development
        ):
            raise CommandError(
                "M2b development universe mismatch: "
                f"{len(development_targets)} "
                f"!= {expected_development}"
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
                "M2b training target digest mismatch"
            )

        if model_path.exists():
            if not manifest_path.exists():
                raise CommandError(
                    "M2b model exists without manifest"
                )

            manifest = json.loads(
                manifest_path.read_text()
            )

            if (
                _sha256(model_path)
                != manifest.get(
                    "model_sha256"
                )
            ):
                raise CommandError(
                    "M2b artifact hash mismatch"
                )

            self.stdout.write(
                "Loading frozen M2b artifact..."
            )

            models = joblib.load(
                model_path
            )

        else:
            if manifest_path.exists():
                raise CommandError(
                    "Partial M2b artifact exists"
                )

            self.stdout.write(
                "Fitting M2b Poisson Context..."
            )

            models = fit_models(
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
                    len(home_y)
                ),
                "training_target_id_sha256": (
                    target_digest
                ),
                "feature_pack": FEATURE_PACK,
                "features": list(
                    FEATURE_NAMES
                ),
                "goal_models": {
                    "home": (
                        "HistGradientBoostingRegressor"
                    ),
                    "away": (
                        "HistGradientBoostingRegressor"
                    ),
                    "loss": "poisson",
                },
                "aggregation": (
                    "exact Skellam goal-difference distribution"
                ),
                "lambda_min": (
                    LAMBDA_MIN
                ),
                "lambda_max": (
                    LAMBDA_MAX
                ),
                "same_kickoff_safe": True,
                "uses_bookmaker_data": False,
                "model_sha256": (
                    _sha256(
                        model_path
                    )
                ),
            }

            _atomic_json(
                manifest_path,
                manifest,
            )

        self.stdout.write(
            "Predicting development lambdas..."
        )

        (
            lambda_home,
            lambda_away,
        ) = predict_lambdas(
            models,
            development_x,
        )

        probability_matrix = (
            lambdas_to_probabilities(
                lambda_home,
                lambda_away,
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
                home_lambda,
                away_lambda,
            ) in zip(
                development_targets,
                probability_matrix,
                lambda_home,
                lambda_away,
            ):
                probabilities = (
                    validate_probability_vector(
                        probabilities
                    )
                )

                metric_rows.append(
                    {
                        "outcome": (
                            target.outcome
                        ),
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
                            "lambda_home": (
                                float(
                                    home_lambda
                                )
                            ),
                            "lambda_away": (
                                float(
                                    away_lambda
                                )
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

        coverage = (
            metrics["n"]
            / expected_development
        )

        lambda_summary = {
            "home_mean": float(
                np.mean(
                    lambda_home
                )
            ),
            "away_mean": float(
                np.mean(
                    lambda_away
                )
            ),
            "home_p95": float(
                np.quantile(
                    lambda_home,
                    0.95,
                )
            ),
            "away_p95": float(
                np.quantile(
                    lambda_away,
                    0.95,
                )
            ),
        }

        report = {
            "arena_version": version,
            "stage": "development",
            "model_key": MODEL_KEY,
            "model_name": MODEL_NAME,
            "training_target_count": (
                len(home_y)
            ),
            "evaluation_target_count": (
                expected_development
            ),
            "valid_prediction_count": (
                metrics["n"]
            ),
            "coverage": coverage,
            "lambda_summary": (
                lambda_summary
            ),
            "metrics": metrics,
            "artifact": {
                "model": str(
                    model_path
                ),
                "manifest": str(
                    manifest_path
                ),
                "predictions": str(
                    predictions_path
                ),
            },
        }

        _atomic_json(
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
            "",
            (
                "Training targets: "
                f"{len(home_y)}"
            ),
            (
                "Evaluation targets: "
                f"{expected_development}"
            ),
            (
                "Coverage: "
                f"{coverage * 100:.2f}%"
            ),
            "",
            (
                "Accuracy: "
                f"{metrics['accuracy'] * 100:.2f}%"
            ),
            (
                "Logloss: "
                f"{metrics['multiclass_logloss']:.6f}"
            ),
            (
                "Brier: "
                f"{metrics['multiclass_brier']:.6f}"
            ),
            (
                "Mean confidence: "
                f"{metrics['mean_confidence'] * 100:.2f}%"
            ),
            (
                "Calibration gap: "
                f"{metrics['calibration_gap'] * 100:+.2f} pp"
            ),
            "",
            (
                "Predicted H/D/A: "
                f"{metrics['predicted_counts']}"
            ),
            "",
            (
                "Mean lambda H/A: "
                f"{lambda_summary['home_mean']:.3f} / "
                f"{lambda_summary['away_mean']:.3f}"
            ),
            "",
            (
                "Actual draw rate: "
                f"{draw['prevalence'] * 100:.2f}%"
            ),
            (
                "Draw AUC: "
                f"{draw['roc_auc']:.6f}"
            ),
            (
                "Draw AP: "
                f"{draw['average_precision']:.6f}"
            ),
            (
                "P(D)|draw: "
                f"{draw['mean_p_draw_actual_draw']:.6f}"
            ),
            (
                "P(D)|non-draw: "
                f"{draw['mean_p_draw_non_draw']:.6f}"
            ),
            "",
            (
                "H/A N: "
                f"{ha['n']}"
            ),
            (
                "H/A accuracy: "
                f"{ha['accuracy'] * 100:.2f}%"
            ),
            (
                "H/A AUC: "
                f"{ha['roc_auc']:.6f}"
            ),
            (
                "H/A logloss: "
                f"{ha['logloss']:.6f}"
            ),
            (
                "H/A Brier: "
                f"{ha['brier']:.6f}"
            ),
        ]

        text_path.write_text(
            "\n".join(lines)
            + "\n"
        )

        self.stdout.write("")
        self.stdout.write(
            "\n".join(lines)
        )
