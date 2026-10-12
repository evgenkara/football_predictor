"""Offline-only multi-expert error learning from the frozen Candidate Matrix v2."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.meta_decision_v2 import digest, experiment, read_jsonl

BASE = Path("artifacts/model_lab/predictability_engine_v2/candidate_matrix_v2_training_freeze_v1")
EXPANDED = Path("artifacts/model_lab/predictability_engine_v2/feature_expansion_v1/enriched_features.jsonl.gz")
OUTPUT = Path("artifacts/model_arena/meta_decision_v2/report.json")


class Command(BaseCommand):
    help = "Train read-only causal multi-expert trust gate; no DB, provider, or product writes"

    def add_arguments(self, parser):
        parser.add_argument("--freeze", type=Path, default=BASE)
        parser.add_argument("--enriched", type=Path, default=EXPANDED)
        parser.add_argument("--output", type=Path, default=OUTPUT)
        parser.add_argument("--base-only", action="store_true", help="Explicitly omit expanded 1X2 experts")

    def handle(self, *args, **options):
        root = options["freeze"]
        try:
            manifest = json.loads((root / "freeze.json").read_text(encoding="utf-8"))
            if manifest.get("status") != "FROZEN_TRAINING_INPUT":
                raise ValueError("Training freeze has wrong status")
            for name in ("features.jsonl.gz", "targets.jsonl.gz"):
                expected = manifest["files"][name]["sha256"]
                if digest(root / name) != expected:
                    raise ValueError(f"Frozen input changed: {name}")
            base = read_jsonl(root / "features.jsonl.gz")
            labels = read_jsonl(root / "targets.jsonl.gz")
            features, enrichment_used = base, False
            if not options["base_only"]:
                enriched_path = options["enriched"]
                if not enriched_path.is_file():
                    if enriched_path != EXPANDED:
                        raise FileNotFoundError(f"Expanded features unavailable: {enriched_path}")
                    # Reuse the existing local-only frozen enrichment, no provider HTTP.
                    from predictions.services.model_arena.candidate_matrix_v2_feature_expansion import run
                    run()
                if not enriched_path.is_file():
                    raise FileNotFoundError(f"Expanded features unavailable: {enriched_path}")
                enriched = read_jsonl(enriched_path)
                by_key = {(r["match_id"], r["decision_asof"]): r for r in base}
                if len(enriched) != len(base) or len(by_key) != len(base):
                    raise ValueError("Expansion population mismatch")
                for row in enriched:
                    key = (row["match_id"], row["decision_asof"])
                    original = by_key.pop(key)
                    stripped = {k: v for k, v in row.items() if k != "feature_expansion"}
                    if stripped != original:
                        raise ValueError(f"Expanded features changed frozen decision: {key}")
                if by_key:
                    raise ValueError("Missing expanded decisions")
                features, enrichment_used = enriched, True
            report = experiment(features, labels)
            report["lineage"] = {
                "freeze_sha256": digest(root / "freeze.json"),
                "features_sha256": manifest["files"]["features.jsonl.gz"]["sha256"],
                "targets_sha256": manifest["files"]["targets.jsonl.gz"]["sha256"],
                "enrichment_sha256": digest(options["enriched"]) if enrichment_used else None,
                "enrichment_used": enrichment_used,
            }
            output = options["output"]
            output.parent.mkdir(parents=True, exist_ok=True)
            temporary = output.with_name(output.name + ".tmp")
            temporary.write_text(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
                                 encoding="utf-8")
            temporary.replace(output)
            self.stdout.write(f"Meta-Decision v2 report: {output}; samples={report['eligible_samples']}")
            for family, details in report["families"].items():
                self.stdout.write(f"{family}: {details['decision']}; split={details['counts']}")
                if "validation" in details:
                    self.stdout.write(
                        f"  VALID reference={details['reference_kind']} "
                        f"LL={details['validation']['reference']['log_loss']:.5f}; "
                        f"gate LL={details['validation']['gate']['log_loss']:.5f}"
                    )
                if "test" in details:
                    self.stdout.write(
                        f"  HISTORICAL TEST reference LL={details['test']['reference']['log_loss']:.5f}; "
                        f"selected LL={details['test']['selected']['log_loss']:.5f}"
                    )
                elif details["decision"] == "DEVELOPMENT_ONLY_NO_TEST":
                    self.stdout.write("  No separated TEST cohort; no promotion permitted")
            self.stdout.write("RESEARCH ONLY / NO PRODUCTION PROMOTION")
        except (KeyError, ValueError, FileNotFoundError, RuntimeError) as error:
            raise CommandError(str(error)) from error
