"""Build outcome-free M20B market timeline artifacts."""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from predictions.models import (
    ApiFootballOddsSnapshot,
)

from predictions.services.model_arena.odds_microstructure_v2 import (
    ERA_START,
    EXPERIMENT,
    LABELS,
    OUTCOMES,
    PAIR_SPECS,
    SCHEMA_VERSION,
    build_movement_row,
    build_snapshot_row,
)


DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/"
    "odds_microstructure_v2"
)


def percentile(values, q):
    values = sorted(values)

    if not values:
        return None

    if len(values) == 1:
        return values[0]

    position = (
        (len(values) - 1)
        * q
    )

    lower = int(position)
    upper = min(
        lower + 1,
        len(values) - 1,
    )

    fraction = (
        position - lower
    )

    return (
        values[lower]
        * (1.0 - fraction)
        + values[upper]
        * fraction
    )


def write_jsonl_gz(path, rows):
    with path.open("wb") as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw,
            mtime=0,
        ) as stream:
            for row in rows:
                stream.write(
                    (
                        json.dumps(
                            row,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                        + "\n"
                    ).encode()
                )


def digest(path):
    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()


class Command(BaseCommand):
    help = (
        "Build outcome-free M20B "
        "T24/T6/T1 market timeline."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--output-dir",
            default=str(
                DEFAULT_OUTPUT
            ),
        )

        parser.add_argument(
            "--as-of",
            help=(
                "Aware ISO timestamp; "
                "default now."
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        if options["as_of"]:
            as_of = parse_datetime(
                options["as_of"]
            )

            if (
                as_of is None
                or timezone.is_naive(as_of)
            ):
                raise ValueError(
                    "--as-of must be "
                    "an aware ISO timestamp"
                )
        else:
            as_of = timezone.now()

        era_start = datetime.fromisoformat(
            ERA_START
        )

        qs = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label__in=LABELS,
                captured_at__gte=era_start,
                captured_at__lte=as_of,
            )
            .values(
                "id",
                "match_id",
                "fixture_id",
                "snapshot_label",
                "kickoff",
                "captured_at",
                "source_updated_at",
                "available",
                "raw_data",
            )
            .order_by(
                "captured_at",
                "id",
            )
        )

        timeline = [
            build_snapshot_row(row)
            for row in qs.iterator(
                chunk_size=100
            )
        ]

        by_match = defaultdict(dict)

        for row in timeline:
            by_match[
                row["match_id"]
            ][
                row["snapshot_label"]
            ] = row

        movements = []

        pair_summary = {}

        for early_label, late_label in PAIR_SPECS:
            pair_rows = []

            for match_id, labels in by_match.items():
                early = labels.get(
                    early_label
                )
                late = labels.get(
                    late_label
                )

                if early is None or late is None:
                    continue

                movement = build_movement_row(
                    early,
                    late,
                )

                if movement is None:
                    continue

                pair_rows.append(
                    movement
                )

            movements.extend(
                pair_rows
            )

            movement_values = [
                row["movement_pp"]
                for row in pair_rows
            ]

            key = (
                f"{early_label}"
                f"->{late_label}"
            )

            pair_summary[key] = {
                "pairs":
                    len(pair_rows),

                "median_movement_pp":
                    (
                        median(
                            movement_values
                        )
                        if movement_values
                        else None
                    ),

                "p90_movement_pp":
                    percentile(
                        movement_values,
                        0.90,
                    ),

                "favorite_flips":
                    sum(
                        bool(
                            row[
                                "favorite_flip"
                            ]
                        )
                        for row
                        in pair_rows
                    ),
            }

        coverage = {}

        for label in LABELS:
            rows = [
                row
                for row in timeline
                if (
                    row[
                        "snapshot_label"
                    ]
                    == label
                )
            ]

            complete = [
                row
                for row in rows
                if row[
                    "market_complete"
                ]
            ]

            errors = [
                row[
                    "abs_timing_error_minutes"
                ]
                for row in rows
            ]

            bookmaker_counts = [
                row["market"][
                    "bookmaker_count"
                ]
                for row in complete
            ]

            coverage[label] = {
                "snapshots":
                    len(rows),

                "available":
                    sum(
                        row["available"]
                        for row in rows
                    ),

                "empty":
                    sum(
                        not row["available"]
                        for row in rows
                    ),

                "complete_1x2":
                    len(complete),

                "median_abs_timing_error_minutes":
                    (
                        median(errors)
                        if errors
                        else None
                    ),

                "p90_abs_timing_error_minutes":
                    percentile(
                        errors,
                        0.90,
                    ),

                "median_bookmakers":
                    (
                        median(
                            bookmaker_counts
                        )
                        if bookmaker_counts
                        else None
                    ),
            }

        complete_triplets = 0

        for labels in by_match.values():
            if not all(
                label in labels
                and labels[label][
                    "market_complete"
                ]
                for label in LABELS
            ):
                continue

            complete_triplets += 1

        report = {
            "experiment":
                EXPERIMENT,

            "schema_version":
                SCHEMA_VERSION,

            "status":
                "COLLECTING",

            "era_start":
                ERA_START,

            "as_of":
                as_of.isoformat(),

            "market":
                "1X2",

            "snapshot_labels":
                list(LABELS),

            "snapshot_rows":
                len(timeline),

            "matches":
                len(by_match),

            "coverage":
                coverage,

            "pairs":
                pair_summary,

            "complete_triplets":
                complete_triplets,

            "methodology": {
                "bookmaker_probability":
                    "inverse decimal odds, "
                    "normalized within bookmaker",

                "consensus":
                    "component-wise median "
                    "bookmaker no-vig probability, "
                    "renormalized to sum to 1",

                "movement":
                    "total-variation distance "
                    "between consensus probability "
                    "vectors, percentage points",

                "result_data_accessed":
                    False,

                "settlement_data_accessed":
                    False,

                "roi_calculated":
                    False,

                "model_signal_accessed":
                    False,
            },
        }

        output = Path(
            options["output_dir"]
        ).expanduser().resolve()

        output.mkdir(
            parents=True,
            exist_ok=True,
        )

        timeline_path = (
            output
            / "timeline.jsonl.gz"
        )

        movement_path = (
            output
            / "movements.jsonl.gz"
        )

        report_path = (
            output
            / "report.json"
        )

        text_path = (
            output
            / "report.txt"
        )

        write_jsonl_gz(
            timeline_path,
            timeline,
        )

        write_jsonl_gz(
            movement_path,
            movements,
        )

        report_path.write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        lines = [
            "MAGICSCORE M20B — MARKET MICROSTRUCTURE v2",
            "",
            f"ERA START: {ERA_START}",
            f"AS OF: {as_of.isoformat()}",
            "MARKET: 1X2",
            "OUTCOME DATA: LOCKED / NOT ACCESSED",
            "",
            (
                f"SNAPSHOTS: {len(timeline)} | "
                f"MATCHES: {len(by_match)} | "
                f"COMPLETE TRIPLETS: "
                f"{complete_triplets}"
            ),
            "",
            "COVERAGE",
        ]

        for label in LABELS:
            row = coverage[label]

            lines.append(
                f"{label:<8} "
                f"N={row['snapshots']} "
                f"available={row['available']} "
                f"empty={row['empty']} "
                f"1X2={row['complete_1x2']} "
                f"books_med="
                f"{row['median_bookmakers']}"
            )

        lines.extend([
            "",
            "MOVEMENT",
        ])

        for key, row in pair_summary.items():
            lines.append(
                f"{key:<18} "
                f"N={row['pairs']} "
                f"median="
                f"{row['median_movement_pp']} "
                f"p90="
                f"{row['p90_movement_pp']} "
                f"favorite_flips="
                f"{row['favorite_flips']}"
            )

        text_path.write_text(
            "\n".join(lines)
            + "\n"
        )

        manifest = {
            "experiment":
                EXPERIMENT,

            "schema_version":
                SCHEMA_VERSION,

            "era_start":
                ERA_START,

            "generated_at":
                as_of.isoformat(),

            "source_model":
                (
                    "predictions."
                    "ApiFootballOddsSnapshot"
                ),

            "allowed_snapshot_labels":
                list(LABELS),

            "market":
                "1X2",

            "outcome_free":
                True,

            "artifact_sha256": {
                path.name:
                    digest(path)
                for path in (
                    timeline_path,
                    movement_path,
                    report_path,
                    text_path,
                )
            },
        }

        manifest_path = (
            output
            / "manifest.json"
        )

        manifest_path.write_text(
            json.dumps(
                manifest,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        self.stdout.write(
            text_path.read_text()
        )

        self.stdout.write(
            f"Artifacts: {output}"
        )
