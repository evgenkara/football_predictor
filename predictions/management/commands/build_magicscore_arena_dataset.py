"""Build and freeze the canonical Magicscore Arena v1 target universe."""

import hashlib
import json
import os
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from predictions.services.model_arena.config import (
    ARENA_VERSION,
    frozen_config,
)
from predictions.services.model_arena.dataset import (
    build_targets,
    partition_targets,
    statistics_match_ids,
)
from predictions.services.model_arena.replay import (
    same_kickoff_summary,
)


def _id_digest(targets):
    payload = "".join(
        f"{target.match_id}\n"
        for target in targets
    ).encode("ascii")

    return hashlib.sha256(payload).hexdigest()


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
    os.replace(temporary, path)


class Command(BaseCommand):
    help = (
        "Build the frozen canonical target universe "
        "for Magicscore Model Arena."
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
        version = options["arena_version"]

        if version != ARENA_VERSION:
            raise CommandError(
                f"Unsupported Arena version: {version}"
            )

        output_dir = (
            Path(options["output_root"])
            .expanduser()
            .resolve()
            / version
        )
        output_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        manifest_path = (
            output_dir / "dataset_manifest.json"
        )
        ids_path = (
            output_dir / "target_ids.json"
        )

        existing = [
            str(path)
            for path in (
                manifest_path,
                ids_path,
            )
            if path.exists()
        ]
        if existing:
            raise CommandError(
                "Refusing to overwrite frozen Arena dataset: "
                + ", ".join(existing)
            )

        self.stdout.write(
            "Building canonical Arena target universe..."
        )

        targets = build_targets()
        periods = partition_targets(targets)
        stats_ids = statistics_match_ids()

        target_ids_payload = {
            name: [
                target.match_id
                for target in rows
            ]
            for name, rows in periods.items()
        }

        period_manifest = {}

        for name, rows in periods.items():
            covered = sum(
                target.match_id in stats_ids
                for target in rows
            )

            period_manifest[name] = {
                "target_count": len(rows),
                "target_id_sha256": (
                    _id_digest(rows)
                ),
                "statistics_covered": covered,
                "statistics_coverage_pct": (
                    round(
                        100.0 * covered / len(rows),
                        4,
                    )
                    if rows
                    else None
                ),
                "first_kickoff": (
                    rows[0].kickoff.isoformat()
                    if rows
                    else None
                ),
                "last_kickoff": (
                    rows[-1].kickoff.isoformat()
                    if rows
                    else None
                ),
                "same_kickoff": (
                    same_kickoff_summary(rows)
                ),
            }

        all_target_periods = (
            periods["train"]
            + periods["development"]
            + periods["archive_holdout"]
        )

        duplicate_counter = Counter(
            target.match_id
            for target in targets
        )
        duplicate_ids = [
            match_id
            for match_id, count
            in duplicate_counter.items()
            if count > 1
        ]

        if duplicate_ids:
            raise CommandError(
                "Canonical Match universe contains duplicate IDs: "
                f"{duplicate_ids[:20]}"
            )

        manifest = {
            "built_at": timezone.now().isoformat(),
            "config": frozen_config(),
            "all_rows_from_history_start": len(targets),
            "scored_target_count": len(all_target_periods),
            "scored_target_id_sha256": (
                _id_digest(all_target_periods)
            ),
            "periods": period_manifest,
            "data_policy": {
                "target_universe": (
                    "Finished Match rows with non-null scores. "
                    "Normalized statistics are not required "
                    "for inclusion."
                ),
                "statistics_coverage": (
                    "Current API-Football normalized-statistics "
                    "presence is recorded descriptively; "
                    "missing statistics do not silently remove "
                    "Arena targets."
                ),
                "future_feature_rule": (
                    "Model adapters must build every prediction "
                    "only from state preceding the target kickoff."
                ),
                "same_kickoff_rule": (
                    "Every match at one kickoff is predicted "
                    "before any result from that kickoff updates "
                    "model state."
                ),
            },
        }

        _atomic_json(
            ids_path,
            target_ids_payload,
        )
        _atomic_json(
            manifest_path,
            manifest,
        )

        self.stdout.write("")
        self.stdout.write(
            f"Arena dataset frozen: {output_dir}"
        )

        for name in (
            "history",
            "train",
            "development",
            "archive_holdout",
        ):
            info = period_manifest[name]
            self.stdout.write(
                f"{name:16s} "
                f"N={info['target_count']:7d} "
                f"stats={info['statistics_coverage_pct']}% "
                f"kickoff_groups="
                f"{info['same_kickoff']['kickoff_groups']:7d} "
                f"multi="
                f"{info['same_kickoff']['multi_match_kickoff_groups']:7d} "
                f"max_batch="
                f"{info['same_kickoff']['max_batch_size']}"
            )

        self.stdout.write("")
        self.stdout.write(
            "No model was trained."
        )
        self.stdout.write(
            "No production data or workflow was changed."
        )
