"""Frozen FP3 models on the Magicscore Arena archive holdout."""

import gzip
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.config import (
    ARCHIVE_HOLDOUT_END,
    ARCHIVE_HOLDOUT_START,
    ARENA_VERSION,
)
from predictions.services.model_arena.dataset import build_targets
from predictions.services.model_arena.metrics import (
    summarize_predictions,
    validate_probability_vector,
)
from predictions.services.model_arena.replay import iter_kickoff_batches
from predictions.services.model_arena.models.context_features import (
    ContextFeatureState,
    FEATURE_NAMES,
)
from predictions.services.model_arena.models.poisson_context import (
    lambdas_to_probabilities,
    predict_lambdas,
)
from predictions.services.model_arena.models.direct_hgb_context import (
    predict_probabilities as predict_m3b,
)
from predictions.services.model_arena.models.two_stage import (
    predict_probabilities as predict_m4,
)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)
    return digest.hexdigest()


def load_verified(path, manifest_path):
    if not path.exists():
        raise CommandError(f"Missing frozen artifact: {path}")

    if not manifest_path.exists():
        raise CommandError(f"Missing artifact manifest: {manifest_path}")

    manifest = json.loads(
        manifest_path.read_text()
    )

    expected = manifest.get("model_sha256")
    actual = sha256(path)

    if expected != actual:
        raise CommandError(
            f"Artifact hash mismatch: {path}"
        )

    return joblib.load(path)


def build_holdout_features(targets):
    state = ContextFeatureState()

    selected_targets = []
    selected_features = []

    for _, batch in iter_kickoff_batches(targets):
        prepared = []

        # Entire same-kickoff batch is built before results.
        for target in batch:
            if (
                ARCHIVE_HOLDOUT_START
                <= target.kickoff
                < ARCHIVE_HOLDOUT_END
            ):
                prepared.append(
                    (
                        target,
                        state.build(target),
                    )
                )

        for target, features in prepared:
            selected_targets.append(target)
            selected_features.append(features)

        # Only after feature construction may this kickoff
        # enter historical state.
        for target in batch:
            state.update(target)

    return (
        selected_targets,
        np.asarray(
            selected_features,
            dtype=float,
        ),
    )


def score_model(
    *,
    name,
    targets,
    probabilities,
    output_path,
):
    metric_rows = []

    with gzip.open(
        output_path,
        "wt",
        encoding="utf-8",
    ) as stream:
        for target, probability in zip(
            targets,
            probabilities,
        ):
            probability = validate_probability_vector(
                probability
            )

            metric_rows.append(
                {
                    "outcome": target.outcome,
                    "probabilities": probability,
                }
            )

            stream.write(
                json.dumps(
                    {
                        "match_id": target.match_id,
                        "kickoff": target.kickoff.isoformat(),
                        "tournament_id": target.tournament_id,
                        "actual_outcome": target.outcome,
                        "p_home": probability[0],
                        "p_draw": probability[1],
                        "p_away": probability[2],
                    },
                    sort_keys=True,
                )
                + "\n"
            )

    return summarize_predictions(
        metric_rows
    )


def selection_summary(
    targets,
    m2,
    m3,
    threshold,
):
    rows = []

    for target, p2, p3 in zip(
        targets,
        m2,
        m3,
    ):
        pred2 = int(np.argmax(p2))
        pred3 = int(np.argmax(p3))

        conf2 = float(np.max(p2))
        conf3 = float(np.max(p3))

        if pred2 != pred3:
            continue

        if min(conf2, conf3) < threshold:
            continue

        rows.append(
            (
                target,
                pred2,
                (conf2 + conf3) / 2.0,
            )
        )

    if not rows:
        return {
            "n": 0,
            "accuracy": None,
        }

    correct = sum(
        prediction == target.outcome
        for target, prediction, _
        in rows
    )

    actual_draws = sum(
        target.outcome == 1
        for target, _, _
        in rows
    )

    missed_draws = sum(
        target.outcome == 1
        and prediction != 1
        for target, prediction, _
        in rows
    )

    wrong_side = sum(
        target.outcome in (0, 2)
        and prediction in (0, 2)
        and target.outcome != prediction
        for target, prediction, _
        in rows
    )

    return {
        "n": len(rows),
        "coverage": len(rows) / len(targets),
        "accuracy": correct / len(rows),
        "mean_confidence": float(
            np.mean(
                [
                    confidence
                    for _, _, confidence
                    in rows
                ]
            )
        ),
        "actual_draw_rate": (
            actual_draws / len(rows)
        ),
        "missed_draws": missed_draws,
        "wrong_ha_side": wrong_side,
    }


class Command(BaseCommand):
    help = (
        "Run frozen FP3 Arena models on "
        "2026 archive holdout."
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

    def handle(self, *args, **options):
        if options["arena_version"] != ARENA_VERSION:
            raise CommandError(
                "Unsupported Arena version"
            )

        root = (
            Path(options["output_root"])
            .expanduser()
            .resolve()
            / ARENA_VERSION
        )

        dataset_manifest_path = (
            root / "dataset_manifest.json"
        )

        if not dataset_manifest_path.exists():
            raise CommandError(
                "Arena dataset manifest missing"
            )

        dataset_manifest = json.loads(
            dataset_manifest_path.read_text()
        )

        expected_n = (
            dataset_manifest[
                "periods"
            ]["archive_holdout"][
                "target_count"
            ]
        )

        expected_digest = (
            dataset_manifest[
                "periods"
            ]["archive_holdout"][
                "target_id_sha256"
            ]
        )

        output_files = [
            root / "archive_holdout_m2b_poisson_context_predictions.jsonl.gz",
            root / "archive_holdout_m3b_direct_hgb_context_predictions.jsonl.gz",
            root / "archive_holdout_m4_two_stage_predictions.jsonl.gz",
            root / "archive_holdout_summary.json",
            root / "archive_holdout_summary.txt",
        ]

        existing = [
            str(path)
            for path in output_files
            if path.exists()
        ]

        if existing:
            raise CommandError(
                "Refusing to overwrite holdout results: "
                + ", ".join(existing)
            )

        self.stdout.write(
            "Loading frozen artifacts..."
        )

        m2 = load_verified(
            root
            / "models"
            / "m2b_poisson_context"
            / "models.joblib",
            root
            / "models"
            / "m2b_poisson_context"
            / "manifest.json",
        )

        m3 = load_verified(
            root
            / "models"
            / "m3b_direct_hgb_context"
            / "model.joblib",
            root
            / "models"
            / "m3b_direct_hgb_context"
            / "manifest.json",
        )

        m4 = load_verified(
            root
            / "models"
            / "m4_two_stage"
            / "models.joblib",
            root
            / "models"
            / "m4_two_stage"
            / "manifest.json",
        )

        self.stdout.write(
            "Replaying chronology through archive holdout..."
        )

        targets = [
            target
            for target in build_targets()
            if target.kickoff < ARCHIVE_HOLDOUT_END
        ]

        holdout_targets, holdout_x = (
            build_holdout_features(
                targets
            )
        )

        if len(holdout_targets) != expected_n:
            raise CommandError(
                "Archive holdout target-count mismatch: "
                f"{len(holdout_targets)} != {expected_n}"
            )

        digest = hashlib.sha256(
            "".join(
                f"{target.match_id}\n"
                for target in holdout_targets
            ).encode("ascii")
        ).hexdigest()

        if digest != expected_digest:
            raise CommandError(
                "Archive holdout target digest mismatch"
            )

        if holdout_x.shape[1] != len(FEATURE_NAMES):
            raise CommandError(
                "FP3 feature-width mismatch"
            )

        self.stdout.write(
            f"Holdout targets: {len(holdout_targets)}"
        )

        self.stdout.write(
            "Predicting M2b..."
        )

        lambda_home, lambda_away = predict_lambdas(
            m2,
            holdout_x,
        )

        p2 = lambdas_to_probabilities(
            lambda_home,
            lambda_away,
        )

        self.stdout.write(
            "Predicting M3b..."
        )

        p3 = predict_m3b(
            m3,
            holdout_x,
        )

        self.stdout.write(
            "Predicting M4..."
        )

        p4 = predict_m4(
            m4,
            holdout_x,
        )

        metrics = {}

        metrics["M2b"] = score_model(
            name="M2b",
            targets=holdout_targets,
            probabilities=p2,
            output_path=output_files[0],
        )

        metrics["M3b"] = score_model(
            name="M3b",
            targets=holdout_targets,
            probabilities=p3,
            output_path=output_files[1],
        )

        metrics["M4"] = score_model(
            name="M4",
            targets=holdout_targets,
            probabilities=p4,
            output_path=output_files[2],
        )

        tiers = {
            "CORE_090": selection_summary(
                holdout_targets,
                p2,
                p3,
                0.90,
            ),
            "ELITE_092": selection_summary(
                holdout_targets,
                p2,
                p3,
                0.92,
            ),
            "MAGIC_094": selection_summary(
                holdout_targets,
                p2,
                p3,
                0.94,
            ),
        }

        report = {
            "label": (
                "ARCHIVE HOLDOUT — "
                "NOT FINAL PROSPECTIVE VALIDATION"
            ),
            "period": {
                "start": (
                    ARCHIVE_HOLDOUT_START.isoformat()
                ),
                "end_exclusive": (
                    ARCHIVE_HOLDOUT_END.isoformat()
                ),
            },
            "target_count": (
                len(holdout_targets)
            ),
            "target_id_sha256": digest,
            "metrics": metrics,
            "frozen_selection_tiers": tiers,
            "selection_note": (
                "Thresholds 0.90/0.92/0.94 were "
                "frozen before archive-holdout evaluation."
            ),
            "odds_note": (
                "No bookmaker odds are used in this "
                "probability-model holdout. Product odds "
                "filter remains a separate Selection Arena."
            ),
        }

        output_files[3].write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        lines = [
            "MAGICSCORE MODEL ARENA",
            "ARCHIVE HOLDOUT — NOT FINAL PROSPECTIVE VALIDATION",
            "",
            f"N={len(holdout_targets)}",
            "",
        ]

        for name in (
            "M2b",
            "M3b",
            "M4",
        ):
            m = metrics[name]

            lines.append(
                f"{name:4s} "
                f"ACC={m['accuracy']*100:6.2f}% "
                f"LL={m['multiclass_logloss']:.6f} "
                f"BR={m['multiclass_brier']:.6f} "
                f"DRAW_AUC={m['draw']['roc_auc']:.6f} "
                f"HA_AUC={m['home_away']['roc_auc']:.6f}"
            )

        lines.extend(
            [
                "",
                "FROZEN CONSENSUS TIERS",
            ]
        )

        for name, tier in tiers.items():
            if tier["n"] == 0:
                lines.append(
                    f"{name}: N=0"
                )
                continue

            lines.append(
                f"{name:10s} "
                f"N={tier['n']:5d} "
                f"COVERAGE={tier['coverage']*100:6.3f}% "
                f"ACC={tier['accuracy']*100:6.2f}% "
                f"CONF={tier['mean_confidence']*100:6.2f}% "
                f"DRAW={tier['actual_draw_rate']*100:5.2f}% "
                f"MISS-D={tier['missed_draws']:4d} "
                f"WRONG-HA={tier['wrong_ha_side']:4d}"
            )

        output_files[4].write_text(
            "\n".join(lines)
            + "\n"
        )

        self.stdout.write("")
        self.stdout.write(
            "\n".join(lines)
        )
