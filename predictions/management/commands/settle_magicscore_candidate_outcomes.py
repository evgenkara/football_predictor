"""Settle Candidate Outcome Dataset v1."""

import json
from collections import defaultdict
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
)

from django.utils import timezone

from football.models import Match

from predictions.services.model_arena.candidate_outcomes import (
    load_candidate_freeze,
)


def actual_outcome(
    match,
):
    if (
        match.home_score
        > match.away_score
    ):
        return 0

    if (
        match.home_score
        < match.away_score
    ):
        return 2

    return 1


class Command(
    BaseCommand
):
    help = (
        "Settle prospective Candidate "
        "Outcome Dataset v1."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--candidate-root",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v1"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        root = (
            Path(
                options[
                    "candidate_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        freeze, freeze_hash = (
            load_candidate_freeze(
                root
            )
        )

        candidates_path = (
            root
            / "candidates.jsonl"
        )

        settlements_path = (
            root
            / "settlements.jsonl"
        )

        if not candidates_path.exists():
            print(
                "No candidates yet."
            )
            return

        candidates = {}

        with candidates_path.open(
            "r",
            encoding="utf-8",
        ) as stream:

            for line in stream:
                if not line.strip():
                    continue

                row = json.loads(
                    line
                )

                key = (
                    int(
                        row[
                            "match_id"
                        ]
                    ),
                    int(
                        row[
                            "outcome"
                        ]
                    ),
                )

                candidates.setdefault(
                    key,
                    row,
                )

        settlements = {}

        if settlements_path.exists():
            with settlements_path.open(
                "r",
                encoding="utf-8",
            ) as stream:

                for line in stream:
                    if not line.strip():
                        continue

                    row = json.loads(
                        line
                    )

                    key = (
                        int(
                            row[
                                "match_id"
                            ]
                        ),
                        int(
                            row[
                                "outcome"
                            ]
                        ),
                    )

                    settlements.setdefault(
                        key,
                        row,
                    )

        pending_match_ids = {
            match_id
            for (
                match_id,
                outcome,
            ) in candidates
            if (
                match_id,
                outcome,
            ) not in settlements
        }

        finished = {
            match.id: match
            for match in (
                Match.objects
                .filter(
                    id__in=(
                        pending_match_ids
                    ),
                    status="finished",
                    home_score__isnull=False,
                    away_score__isnull=False,
                )
            )
        }

        now = timezone.now()

        new_rows = []

        for key, candidate in (
            candidates.items()
        ):
            if key in settlements:
                continue

            match = finished.get(
                candidate[
                    "match_id"
                ]
            )

            if match is None:
                continue

            actual = actual_outcome(
                match
            )

            hit = (
                actual
                == int(
                    candidate[
                        "outcome"
                    ]
                )
            )

            odds = float(
                candidate[
                    "odds"
                ]
            )

            profit = (
                odds - 1.0
                if hit
                else -1.0
            )

            row = {
                "schema_version": 1,

                "experiment": (
                    "candidate_outcome_v1"
                ),

                "freeze_sha256": (
                    freeze_hash
                ),

                "settled_at": (
                    now.isoformat()
                ),

                "match_id": (
                    candidate[
                        "match_id"
                    ]
                ),

                "outcome": (
                    candidate[
                        "outcome"
                    ]
                ),

                "outcome_key": (
                    candidate[
                        "outcome_key"
                    ]
                ),

                "odds_band": (
                    candidate[
                        "odds_band"
                    ]
                ),

                "odds": odds,

                "actual_outcome": (
                    actual
                ),

                "hit": hit,

                "home_score": int(
                    match.home_score
                ),

                "away_score": int(
                    match.away_score
                ),

                "profit_units": (
                    profit
                ),
            }

            new_rows.append(
                row
            )

            settlements[
                key
            ] = row

        if new_rows:
            with settlements_path.open(
                "a",
                encoding="utf-8",
            ) as stream:

                for row in new_rows:
                    stream.write(
                        json.dumps(
                            row,
                            sort_keys=True,
                        )
                        + "\n"
                    )

                stream.flush()

        print("=" * 100)
        print(
            "MAGICSCORE CANDIDATE OUTCOME v1 "
            "— STATUS"
        )
        print("=" * 100)

        print(
            "Candidates:",
            len(
                candidates
            ),
        )

        print(
            "New settlements:",
            len(
                new_rows
            ),
        )

        by_band = defaultdict(
            list
        )

        for key, candidate in (
            candidates.items()
        ):
            settlement = (
                settlements.get(
                    key
                )
            )

            if settlement is not None:
                by_band[
                    candidate[
                        "odds_band"
                    ]
                ].append(
                    settlement
                )

        print()
        print(
            f"{'BAND':22s}"
            f"{'N':>8s}"
            f"{'HIT':>10s}"
            f"{'AVG ODDS':>12s}"
            f"{'PROFIT':>12s}"
            f"{'ROI':>10s}"
        )

        print("-" * 74)

        for band in (
            "PRIMARY_140_250",
            "SHADOW_250_300",
        ):
            rows = by_band[
                band
            ]

            n = len(
                rows
            )

            if not n:
                print(
                    f"{band:22s}"
                    f"{0:8d}"
                )
                continue

            hit = sum(
                row[
                    "hit"
                ]
                for row in rows
            )

            avg_odds = sum(
                row[
                    "odds"
                ]
                for row in rows
            ) / n

            profit = sum(
                row[
                    "profit_units"
                ]
                for row in rows
            )

            roi = (
                profit / n
            )

            print(
                f"{band:22s}"
                f"{n:8d}"
                f"{hit/n*100:9.2f}%"
                f"{avg_odds:12.3f}"
                f"{profit:+12.2f}"
                f"{roi*100:+9.2f}%"
            )

        pending = (
            len(
                candidates
            )
            - len(
                settlements
            )
        )

        print()
        print(
            "Settled:",
            len(
                settlements
            ),
        )

        print(
            "Pending:",
            pending,
        )

        print()
        print(
            "Candidate ledger:",
            candidates_path,
        )

        print(
            "Settlement ledger:",
            settlements_path,
        )
