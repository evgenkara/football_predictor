"""Report frozen Candidate Outcome v2 prospective hypotheses."""

import hashlib
import json
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
    CommandError,
)


class Command(BaseCommand):
    help = (
        "Report frozen Candidate Outcome v2 "
        "prospective shadow hypotheses."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v2"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        root = (
            Path(
                options["root"]
            )
            .expanduser()
            .resolve()
        )

        hypotheses_path = (
            root
            / "frozen_hypotheses.json"
        )

        sha_path = (
            root
            / "frozen_hypotheses.sha256"
        )

        candidates_path = (
            root
            / "candidates.jsonl"
        )

        settlements_path = (
            root
            / "settlements.jsonl"
        )

        if not hypotheses_path.exists():
            raise CommandError(
                "Frozen hypotheses missing"
            )

        expected = (
            sha_path
            .read_text()
            .strip()
            .split()[0]
        )

        actual = hashlib.sha256(
            hypotheses_path.read_bytes()
        ).hexdigest()

        if expected != actual:
            raise CommandError(
                "Frozen hypotheses hash mismatch"
            )

        config = json.loads(
            hypotheses_path.read_text()
        )

        frozen_at = (
            config[
                "frozen_at"
            ]
        )

        candidates = []

        if candidates_path.exists():
            with candidates_path.open() as stream:
                for line in stream:
                    if line.strip():
                        row = json.loads(
                            line
                        )

                        # Only observations frozen AFTER
                        # the hypothesis itself was frozen.
                        if (
                            row["frozen_at"]
                            >= frozen_at
                        ):
                            candidates.append(
                                row
                            )

        settlements = {}

        if settlements_path.exists():
            with settlements_path.open() as stream:
                for line in stream:
                    if line.strip():
                        row = json.loads(
                            line
                        )

                        settlements[
                            (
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
                        ] = row

        print("=" * 108)
        print(
            "MAGICSCORE CANDIDATE OUTCOME V2 "
            "— FROZEN HYPOTHESES"
        )
        print("=" * 108)

        print(
            "Frozen at:",
            frozen_at,
        )

        print(
            "Eligible prospective candidate rows:",
            len(
                candidates
            ),
        )

        print()

        for hypothesis in (
            config[
                "hypotheses"
            ]
        ):
            selected = []

            for row in candidates:

                odds = float(
                    row[
                        "odds"
                    ]
                )

                if not (
                    hypothesis[
                        "odds_min_inclusive"
                    ]
                    <= odds
                    <= hypothesis[
                        "odds_max_inclusive"
                    ]
                ):
                    continue

                rich = row.get(
                    "rich_avg_probability"
                )

                if rich is None:
                    continue

                market = float(
                    row[
                        "market_probability"
                    ]
                )

                edge = (
                    float(rich)
                    - market
                )

                if not (
                    hypothesis[
                        "rich_market_edge_min_inclusive"
                    ]
                    <= edge
                    < hypothesis[
                        "rich_market_edge_max_exclusive"
                    ]
                ):
                    continue

                selected.append(
                    row
                )

            settled = []

            for row in selected:

                result = settlements.get(
                    (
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
                )

                if result is not None:
                    settled.append(
                        (
                            row,
                            result,
                        )
                    )

            n = len(
                settled
            )

            hits = sum(
                bool(
                    result[
                        "hit"
                    ]
                )
                for _, result
                in settled
            )

            profit = sum(
                float(
                    result[
                        "profit_units"
                    ]
                )
                for _, result
                in settled
            )

            print(
                hypothesis["id"]
            )

            print("-" * 108)

            print(
                "Frozen candidates:",
                len(
                    selected
                ),
            )

            print(
                "Settled:",
                n,
            )

            print(
                "Pending:",
                len(
                    selected
                )
                - n,
            )

            if n:
                print(
                    "Hit rate:",
                    f"{hits/n*100:.2f}%",
                )

                print(
                    "Profit:",
                    f"{profit:+.2f}u",
                )

                print(
                    "ROI:",
                    f"{profit/n*100:+.2f}%",
                )

            else:
                print(
                    "Hit rate: n/a"
                )

                print(
                    "ROI: n/a"
                )

            print()
