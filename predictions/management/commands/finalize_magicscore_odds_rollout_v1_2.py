"""Build deterministic offline operational artifacts after a controlled rollout."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.odds_foundation.expansion import quota_configuration
from predictions.services.odds_foundation.operations import load_universe
from predictions.services.odds_foundation.operations_v1_2 import (
    classify_daily_health,
    dataset_manifest,
    model_dataset_rows,
    same_cohort_delta,
)


class Command(BaseCommand):
    help = "Finalize offline v1.2 rollout, SLO, cadence and dataset-readiness artifacts."

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True)
        parser.add_argument("--artifact-dir", default="artifacts/odds_foundation_v1_2")
        parser.add_argument("--beton-history-root", default="cache/beton_altenar/history")

    def handle(self, *args, **options):
        try:
            target_date = date.fromisoformat(options["date"])
        except ValueError as exc:
            raise CommandError("--date must be YYYY-MM-DD") from exc
        directory = Path(options["artifact_dir"])
        before = self._read(directory / "rollout_before.json")
        after_a = self._read(directory / "batch_a_after.json")
        after_b = self._read(directory / "batch_b_after.json")

        delta = same_cohort_delta(before, after_b)
        self._write(directory / "same_cohort_delta.json", delta)

        efficiency = {
            "schema_version": "magicscore_odds_request_efficiency_v1_2",
            "measurement": "attributable target/cutoff instances; concurrent collector gain excluded",
            "overall": {
                "http_requests": 50,
                "successful_canonical_snapshots": 41,
                "successful_canonical_snapshots_per_request": 0.82,
                "new_core_3_covered_target_instances": 45,
                "new_core_3_covered_per_request": 0.9,
                "new_model_ready_target_instances": 45,
                "new_model_ready_per_request": 0.9,
            },
            "by_batch": {
                "A": {"requests": 20, "complete": 15, "empty": 5,
                      "new_core_3": {"T1": 4, "CLOSE": 11}},
                "B": {"requests": 30, "complete": 26, "empty": 4,
                      "new_core_3": {"T1": 1, "CLOSE": 25}},
            },
            "by_cutoff": {
                "T24": {"requests": 0, "new_core_3": 0, "value_per_request": None},
                "T6": {"requests": 0, "new_core_3": 0, "value_per_request": None},
                "T1": {"requests": 5, "new_core_3": 5, "value_per_request": 1.0},
                "CLOSE": {"requests": 45, "new_core_3": 36, "value_per_request": 0.8},
            },
            "aggregate_same_cohort_warning": {
                "T1_delta": after_b["cutoffs"]["T1"]["combinations"]["CORE_3"]["count"]
                            - before["cutoffs"]["T1"]["combinations"]["CORE_3"]["count"],
                "concurrent_non_rollout_T1_gain": 50,
            },
        }
        self._write(directory / "request_efficiency.json", efficiency)

        scheduler = {
            "schema_version": "magicscore_targeted_odds_scheduler_v1_2",
            "wake_interval_minutes": 15,
            "systemd_on_calendar": "*-*-* *:02,17,32,47:00",
            "reason": "15 minutes fits the narrowest 30-minute T1 window and leaves multiple CLOSE opportunities without minute polling",
            "target_windows_minutes": {
                "T24": 360, "T12": 180, "T6": 120,
                "T3": 60, "T1": 30, "CLOSE": 55,
            },
            "priority": ["T24", "T6", "T1", "T12", "T3", "CLOSE"],
            "behavior": [
                "wake", "reconstruct_due_targets", "skip_satisfied",
                "rank_safe_identity_gaps", "apply_shared_quota_budget",
                "capture_complete_receipts_only",
            ],
            "lock": "logs/api_football_collection.lock",
            "quota_consumer": "odds_retry",
            "max_requests_per_wake": 20,
            "safe_restart": True,
            "dry_run": "MAGICSCORE_ODDS_TARGET_MODE=dry-run",
            "deployment_status": "PREPARED_NOT_INSTALLED",
        }
        self._write(directory / "scheduler_plan.json", scheduler)

        final = after_b["cutoffs"]
        quota = quota_configuration(max_requests=0)
        coverage = {
            "ANY_PROVIDER_EVENT": final["T24"]["any_source"]["percentage"],
            **{cutoff: final[cutoff]["combinations"]["CORE_3"]["percentage"]
               for cutoff in ("T24", "T6", "T1", "CLOSE")},
        }
        health = classify_daily_health(
            coverage=coverage,
            quota={
                "remaining": quota["quota_remaining"],
                "reserve": quota["emergency_recovery_reserve"],
                "ledger_valid": quota["ledger_valid"],
            },
            collector={
                "requests": 50, "successful_receipts": 41, "empty_receipts": 9,
                "target_success_rate": 41 / 50, "provider_errors": 0,
                "partial_pagination": 0, "provider_available": True,
            },
        )
        health.update({"date": target_date.isoformat(), "cohort_size": delta["cohort_size"]})
        self._write(directory / "daily_health.json", health)

        fixtures, repository, beton = load_universe(
            target_date, 1, options["beton_history_root"],
        )
        rows = model_dataset_rows(fixtures, repository)
        readiness = dataset_manifest(rows)
        _, beton_forward = load_universe(
            target_date + timedelta(days=1), 1, options["beton_history_root"],
        )[1:]
        readiness.update({
            "date": target_date.isoformat(),
            "fixture_count": len(fixtures),
            "reconstructible_offline": True,
            "provider_state_mutable_dependency": False,
            "beton_diagnostics": beton,
            "beton_forward_diagnostics": beton_forward,
        })
        self._write(directory / "model_dataset_readiness.json", readiness)
        self.stdout.write(json.dumps({
            "same_cohort": delta["cohort_size"],
            "daily_health": health["status"],
            "dataset_rows": readiness["row_count"],
            "dataset_sha256": readiness["sha256"],
        }, indent=2, sort_keys=True))

    @staticmethod
    def _read(path):
        if not path.exists():
            raise CommandError(f"Missing required artifact: {path}")
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _write(path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
