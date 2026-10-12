from __future__ import annotations

import gzip
import json

from collections import Counter
from pathlib import Path
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import F, Q

from predictions.models import CanonicalOddsQuote
from predictions.services.odds_foundation.multi_provider_consensus_v1 import (
    EXPERIMENT,
    PROVIDERS,
    build_match_consensus_rows,
)


DEFAULT_OUTPUT = Path(
    "artifacts/odds_foundation_v1/"
    "multi_provider_consensus_v1"
)


class Command(BaseCommand):
    help = (
        "Build outcome-free multi-provider "
        "1X2/OU2.5/BTTS consensus timeline."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=str(DEFAULT_OUTPUT),
        )
        parser.add_argument(
            "--limit-matches",
            type=int,
            default=None,
        )

    def handle(self, *args, **options):
        output_dir = Path(
            options["output_dir"]
        )

        output_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        qs = (
            CanonicalOddsQuote.objects
            .filter(
                provider__in=PROVIDERS,
                period="FULL_TIME",
                team_scope="NONE",
                source_snapshot_key__isnull=False,
                captured_at__lt=F(
                    "match__start_timestamp"
                ),
            )
            .filter(
                Q(
                    market_family__in=(
                        "RESULT_1X2",
                        "BTTS",
                    )
                )
                |
                Q(
                    market_family="TOTALS",
                    line=Decimal("2.500"),
                )
            )
            .values(
                "match_id",
                "match__start_timestamp",
                "provider",
                "source_snapshot_key",
                "captured_at",
                "bookmaker",
                "market_family",
                "selection",
                "decimal_odds",
            )
            .order_by(
                "match_id",
                "provider",
                "captured_at",
                "source_snapshot_key",
                "market_family",
                "bookmaker",
                "selection",
            )
        )

        limit_matches = options[
            "limit_matches"
        ]

        output_path = (
            output_dir
            / "consensus.jsonl.gz"
        )

        counts_market = Counter()
        counts_cutoff = Counter()
        counts_provider_n = Counter()
        counts_source_set = Counter()

        matches = 0
        rows_written = 0

        current_match = None
        current_kickoff = None
        current_rows = []

        def flush(handle):
            nonlocal matches
            nonlocal rows_written
            nonlocal current_rows

            if current_match is None:
                return False

            built = build_match_consensus_rows(
                match_id=current_match,
                kickoff=current_kickoff,
                source_rows=current_rows,
            )

            for row in built:
                handle.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

                rows_written += 1

                counts_market[
                    row["market"]
                ] += 1

                counts_cutoff[
                    row["cutoff"]
                ] += 1

                counts_provider_n[
                    row["provider_count"]
                ] += 1

                counts_source_set[
                    row["source_set"]
                ] += 1

            matches += 1
            current_rows = []

            return (
                limit_matches is not None
                and matches >= limit_matches
            )

        stop = False

        with gzip.open(
            output_path,
            "wt",
            encoding="utf-8",
        ) as handle:
            for row in qs.iterator(
                chunk_size=10000
            ):
                match_id = row[
                    "match_id"
                ]

                if (
                    current_match
                    is not None
                    and match_id
                    != current_match
                ):
                    if flush(handle):
                        stop = True
                        break

                if current_match != match_id:
                    current_match = match_id
                    current_kickoff = row[
                        "match__start_timestamp"
                    ]

                current_rows.append(row)

            if not stop:
                flush(handle)

        report = {
            "experiment": EXPERIMENT,
            "matches_processed":
                matches,
            "consensus_rows":
                rows_written,
            "by_market":
                dict(
                    sorted(
                        counts_market.items()
                    )
                ),
            "by_cutoff":
                dict(
                    sorted(
                        counts_cutoff.items()
                    )
                ),
            "by_provider_count":
                dict(
                    sorted(
                        counts_provider_n.items()
                    )
                ),
            "by_source_set":
                dict(
                    sorted(
                        counts_source_set.items()
                    )
                ),
            "outcome_free": True,
            "notes": [
                (
                    "Strict causal cutoff: "
                    "latest complete provider "
                    "state captured at or before "
                    "target time."
                ),
                (
                    "API-Football bookmakers "
                    "are aggregated before "
                    "cross-provider consensus."
                ),
                (
                    "Each provider contributes "
                    "one probability vector."
                ),
                (
                    "No settlement/result data "
                    "is accessed."
                ),
            ],
        }

        report_json = (
            output_dir / "report.json"
        )

        report_json.write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        lines = [
            "MAGICSCORE MULTI-PROVIDER CONSENSUS v1",
            "=" * 76,
            f"matches: {matches}",
            f"rows: {rows_written}",
            "",
            "BY MARKET",
        ]

        for key, value in sorted(
            counts_market.items()
        ):
            lines.append(
                f"{key:<20} {value}"
            )

        lines += [
            "",
            "BY CUTOFF",
        ]

        for key, value in sorted(
            counts_cutoff.items()
        ):
            lines.append(
                f"{key:<20} {value}"
            )

        lines += [
            "",
            "BY PROVIDER COUNT",
        ]

        for key, value in sorted(
            counts_provider_n.items()
        ):
            lines.append(
                f"{key:<20} {value}"
            )

        lines += [
            "",
            "BY SOURCE SET",
        ]

        for key, value in (
            counts_source_set.most_common()
        ):
            lines.append(
                f"{key:<50} {value}"
            )

        report_txt = (
            output_dir / "report.txt"
        )

        report_txt.write_text(
            "\n".join(lines) + "\n"
        )

        self.stdout.write(
            "\n".join(lines)
        )

        self.stdout.write("")
        self.stdout.write(
            f"dataset: {output_path}"
        )
        self.stdout.write(
            f"report:  {report_json}"
        )
