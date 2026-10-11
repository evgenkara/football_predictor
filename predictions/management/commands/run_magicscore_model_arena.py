"""Run participants in Magicscore Model Arena."""

import gzip
import hashlib
import json
import os
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.config import (
    ARENA_VERSION,
)
from predictions.services.model_arena.dataset import (
    build_targets,
    partition_targets,
)
from predictions.services.model_arena.metrics import (
    summarize_predictions,
)
from predictions.services.model_arena.models.league_prior import (
    MODEL_KEY,
    MODEL_NAME,
    LeaguePriorModel,
)
from predictions.services.model_arena.replay import (
    iter_kickoff_batches,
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
    help = "Run Magicscore Model Arena participants."

    def add_arguments(self, parser):
        parser.add_argument(
            "--arena-version",
            default=ARENA_VERSION,
        )
        parser.add_argument(
            "--stage",
            choices=[
                "development",
            ],
            required=True,
        )
        parser.add_argument(
            "--models",
            default="m0",
        )
        parser.add_argument(
            "--output-root",
            default="artifacts/model_arena",
        )

    def handle(self, *args, **options):
        version = options["arena_version"]
        stage = options["stage"]

        if version != ARENA_VERSION:
            raise CommandError(
                f"Unsupported Arena version: {version}"
            )

        requested = {
            item.strip().lower()
            for item
            in options["models"].split(",")
            if item.strip()
        }

        if requested != {"m0"}:
            raise CommandError(
                "Arena manual build currently "
                "supports only --models m0"
            )

        root = (
            Path(options["output_root"])
            .expanduser()
            .resolve()
            / version
        )

        dataset_manifest = (
            root / "dataset_manifest.json"
        )

        if not dataset_manifest.exists():
            raise CommandError(
                "Arena dataset manifest missing. "
                "Run build_magicscore_arena_dataset first."
            )

        model_dir = (
            root
            / "models"
            / MODEL_KEY
        )

        model_path = (
            model_dir / "model.json"
        )

        model_manifest_path = (
            model_dir / "manifest.json"
        )

        report_path = (
            root
            / f"{stage}_{MODEL_KEY}.json"
        )

        text_path = (
            root
            / f"{stage}_{MODEL_KEY}.txt"
        )

        predictions_path = (
            root
            / f"{stage}_{MODEL_KEY}_predictions.jsonl.gz"
        )

        for path in (
            report_path,
            text_path,
            predictions_path,
        ):
            if path.exists():
                raise CommandError(
                    "Refusing to overwrite Arena result: "
                    + str(path)
                )

        self.stdout.write(
            "Loading canonical Arena universe..."
        )

        targets = build_targets()
        partitions = partition_targets(
            targets
        )

        train_targets = (
            partitions["train"]
        )

        evaluation_targets = (
            partitions[stage]
        )

        if not model_path.exists():
            if model_manifest_path.exists():
                raise CommandError(
                    "Partial immutable M0 artifact exists"
                )

            self.stdout.write(
                "Fitting M0 League Prior..."
            )

            model = LeaguePriorModel.fit(
                train_targets
            )

            model_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            _atomic_json(
                model_path,
                model.to_dict(),
            )

            model_manifest = {
                "model_key": MODEL_KEY,
                "model_name": MODEL_NAME,
                "training_target_count": (
                    len(train_targets)
                ),
                "training_period": "train",
                "shrinkage_matches": (
                    model.shrinkage_matches
                ),
                "model_sha256": (
                    _sha256(model_path)
                ),
            }

            _atomic_json(
                model_manifest_path,
                model_manifest,
            )

        else:
            if not model_manifest_path.exists():
                raise CommandError(
                    "M0 model exists without manifest"
                )

            payload = json.loads(
                model_path.read_text()
            )

            model = (
                LeaguePriorModel.from_dict(
                    payload
                )
            )

            manifest = json.loads(
                model_manifest_path.read_text()
            )

            actual_hash = _sha256(
                model_path
            )

            if (
                actual_hash
                != manifest.get(
                    "model_sha256"
                )
            ):
                raise CommandError(
                    "M0 artifact hash mismatch"
                )

        self.stdout.write(
            f"Predicting {stage}: "
            f"{len(evaluation_targets)} targets..."
        )

        metric_rows = []

        predictions_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        kickoff_groups = 0

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:
            for kickoff, batch in (
                iter_kickoff_batches(
                    evaluation_targets
                )
            ):
                kickoff_groups += 1

                # Entire kickoff batch is predicted
                # before any future state update.
                # M0 is static and therefore has
                # no update step.
                batch_predictions = []

                for target in batch:
                    probabilities = (
                        model.predict(
                            target
                        )
                    )

                    batch_predictions.append(
                        (
                            target,
                            probabilities,
                        )
                    )

                for (
                    target,
                    probabilities,
                ) in batch_predictions:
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
            "stage": stage,
            "model_key": MODEL_KEY,
            "model_name": MODEL_NAME,
            "training_target_count": (
                len(train_targets)
            ),
            "evaluation_target_count": (
                len(evaluation_targets)
            ),
            "valid_prediction_count": (
                metrics["n"]
            ),
            "coverage": (
                metrics["n"]
                / len(evaluation_targets)
                if evaluation_targets
                else None
            ),
            "kickoff_groups": (
                kickoff_groups
            ),
            "metrics": metrics,
            "artifact": {
                "model": str(
                    model_path
                ),
                "manifest": str(
                    model_manifest_path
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
            f"Stage: {stage}",
            f"Model: {MODEL_NAME}",
            "",
            (
                "Training targets: "
                f"{len(train_targets)}"
            ),
            (
                "Evaluation targets: "
                f"{len(evaluation_targets)}"
            ),
            (
                "Coverage: "
                f"{report['coverage'] * 100:.2f}%"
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
            "",
            (
                "NOTE: M0 is a static competition-prior "
                "baseline, not a candidate production model."
            ),
        ]

        text_path.write_text(
            "\n".join(lines) + "\n"
        )

        self.stdout.write("")
        self.stdout.write(
            "\n".join(lines)
        )
