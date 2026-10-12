"""Run one frozen, local-only prospective Error Learning training/evaluation."""
from __future__ import annotations

from pathlib import Path
import json
import os

import joblib
from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.meta_error_learning_v1 import experiment
from predictions.services.model_arena.prospective_union_v1 import read_jsonl, sha_file

DEFAULT = Path("artifacts/model_arena/prospective_union_v1/training_t1")
OUTPUT = Path("artifacts/model_arena/meta_error_learning_v1/t1")


class Command(BaseCommand):
    help = "Fit expert-error and excess-loss models on frozen Arena T1; no DB or external API"

    def add_arguments(self, parser):
        parser.add_argument("--freeze", type=Path, default=DEFAULT)
        parser.add_argument("--output", type=Path, default=OUTPUT)

    def handle(self, *args, **options):
        root, output = options["freeze"], options["output"]
        try:
            manifest_path = root / "freeze.json"
            freeze = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (freeze.get("status") != "FROZEN_TRAINING_INPUT"
                    or freeze.get("source") != "PROSPECTIVE_UNION_RESEARCH"
                    or freeze.get("horizon") != "T1"):
                raise ValueError("Only frozen real prospective T1 inputs accepted")
            for name in ("features.jsonl.gz", "targets.jsonl.gz"):
                if sha_file(root / name) != freeze["files"][name]["sha256"]:
                    raise ValueError(f"Frozen input hash mismatch: {name}")
            features = list(read_jsonl(root / "features.jsonl.gz"))
            targets = list(read_jsonl(root / "targets.jsonl.gz"))
            report, fitted = experiment(features, targets)
            report["lineage"] = {
                "freeze_manifest_sha256": sha_file(manifest_path),
                "training_features_sha256": freeze["files"]["features.jsonl.gz"]["sha256"],
                "training_targets_sha256": freeze["files"]["targets.jsonl.gz"]["sha256"],
                "horizon": "T1",
            }
            if not fitted:
                raise RuntimeError("No eligible market fitted; refuse empty model artifact")
            output.mkdir(parents=True, exist_ok=True)
            model_tmp = output / "models.joblib.tmp"
            report_tmp = output / "report.json.tmp"
            joblib.dump({
                "version": report["version"],
                "reference": "frozen T1 prospective",
                "lineage": report["lineage"],
                "fitted": fitted,
                "accepted_policies": {
                    market: item["decision"] == "POLICY_RESEARCH"
                    for market, item in report["markets"].items()
                },
            }, model_tmp)
            report["model_sha256"] = sha_file(model_tmp)
            report_tmp.write_text(
                json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            os.replace(model_tmp, output / "models.joblib")
            os.replace(report_tmp, output / "report.json")
            self.stdout.write(f"META ERROR LEARNING: {report['samples']} market samples")
            for market, item in report["markets"].items():
                self.stdout.write(f"  {market}: {item['decision']}; {item['counts']}")
                if "validation_raw_policy" in item:
                    val = item["validation_raw_policy"]
                    test = item["historical_test_selected"]
                    self.stdout.write(
                        f"    VALID coverage={val['coverage']:.3f} "
                        f"actions={val['actions']} "
                        f"LL selected={val['selected_log_loss']!s} "
                        f"matched_market={val['matched_market_log_loss']!s}"
                    )
                    self.stdout.write(
                        f"    HISTORICAL TEST coverage={test['coverage']:.3f} "
                        f"actions={test['actions']} "
                        f"LL selected={test['selected_log_loss']!s} "
                        f"matched_market={test['matched_market_log_loss']!s}"
                    )
            self.stdout.write(f"Research report: {output / 'report.json'}")
            self.stdout.write("NO AUTO PROMOTION / NO PRODUCTION OR API")
        except (OSError, KeyError, ValueError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc
