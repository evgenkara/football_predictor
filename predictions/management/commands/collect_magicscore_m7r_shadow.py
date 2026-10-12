"""Collect prospective frozen M7R shadow scores."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.services.model_arena.candidate_scorer_m7 import (
    load_frozen_m7r,
    predict_m7r,
)


class Command(BaseCommand):
    help = (
        "Score newly frozen Candidate Outcome v2 "
        "rich candidates with frozen M7R."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--m7-root",
            default=(
                "artifacts/model_arena/"
                "candidate_scorer_m7_v1"
            ),
        )

        parser.add_argument(
            "--candidate-root",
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
        m7_root = (
            Path(
                options["m7_root"]
            )
            .expanduser()
            .resolve()
        )

        candidate_root = (
            Path(
                options[
                    "candidate_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        freeze_path = (
            m7_root
            / "prospective_freeze.json"
        )

        freeze_sha_path = (
            m7_root
            / "prospective_freeze.sha256"
        )

        candidate_path = (
            candidate_root
            / "candidates.jsonl"
        )

        ledger_path = (
            m7_root
            / "prospective_shadow.jsonl"
        )

        if not freeze_path.exists():
            raise CommandError(
                "M7 prospective freeze missing"
            )

        expected_sha = (
            freeze_sha_path
            .read_text()
            .strip()
            .split()[0]
        )

        actual_sha = hashlib.sha256(
            freeze_path.read_bytes()
        ).hexdigest()

        if (
            actual_sha
            != expected_sha
        ):
            raise CommandError(
                "M7 prospective freeze hash mismatch"
            )

        freeze = json.loads(
            freeze_path.read_text()
        )

        freeze_time = (
            datetime.fromisoformat(
                freeze[
                    "frozen_at"
                ]
            )
        )

        model, manifest = (
            load_frozen_m7r(
                m7_root
            )
        )

        existing = set()

        if ledger_path.exists():
            with ledger_path.open(
                encoding="utf-8"
            ) as stream:

                for line in stream:
                    if not line.strip():
                        continue

                    row = json.loads(
                        line
                    )

                    existing.add(
                        (
                            int(
                                row["match_id"]
                            ),
                            int(
                                row["outcome"]
                            ),
                        )
                    )

        candidates = []

        if candidate_path.exists():

            with candidate_path.open(
                encoding="utf-8"
            ) as stream:

                for line in stream:
                    if not line.strip():
                        continue

                    row = json.loads(
                        line
                    )

                    key = (
                        int(
                            row["match_id"]
                        ),
                        int(
                            row["outcome"]
                        ),
                    )

                    if key in existing:
                        continue

                    candidate_time = (
                        datetime.fromisoformat(
                            row[
                                "frozen_at"
                            ]
                        )
                    )

                    if (
                        candidate_time
                        < freeze_time
                    ):
                        continue

                    if (
                        row.get(
                            "rich_avg_probability"
                        )
                        is None
                    ):
                        continue

                    candidates.append(
                        row
                    )

        probabilities = predict_m7r(
            model,
            candidates,
        )

        new_rows = []

        for row, probability in zip(
            candidates,
            probabilities,
        ):
            odds = float(
                row["odds"]
            )

            predicted_ev = (
                float(probability)
                * odds
                - 1.0
            )

            shadow = {
                "schema_version": 1,

                "experiment": (
                    "m7r_candidate_scorer_shadow_v1"
                ),

                "m7_freeze_sha256": (
                    actual_sha
                ),

                "candidate_freeze_time": (
                    row["frozen_at"]
                ),

                "match_id": int(
                    row["match_id"]
                ),

                "outcome": int(
                    row["outcome"]
                ),

                "outcome_key": (
                    row["outcome_key"]
                ),

                "kickoff": (
                    row["kickoff"]
                ),

                "odds": odds,

                "market_probability": float(
                    row[
                        "market_probability"
                    ]
                ),

                "rich_avg_probability": float(
                    row[
                        "rich_avg_probability"
                    ]
                ),

                "all5_avg_probability": float(
                    row[
                        "all5_avg_probability"
                    ]
                ),

                "m7r_probability": float(
                    probability
                ),

                "predicted_ev": float(
                    predicted_ev
                ),

                "M7R_EV05": (
                    predicted_ev
                    >= 0.05
                ),

                "M7R_EV10": (
                    predicted_ev
                    >= 0.10
                ),
            }

            new_rows.append(
                shadow
            )

        if new_rows:

            with ledger_path.open(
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

        print("=" * 108)

        print(
            "MAGICSCORE M7R "
            "PROSPECTIVE SHADOW COLLECTOR"
        )

        print("=" * 108)

        print(
            "New rich candidates scored:",
            len(
                new_rows
            ),
        )

        print(
            "EV >= 5%:",
            sum(
                row[
                    "M7R_EV05"
                ]
                for row
                in new_rows
            ),
        )

        print(
            "EV >= 10%:",
            sum(
                row[
                    "M7R_EV10"
                ]
                for row
                in new_rows
            ),
        )

        print(
            "Ledger:",
            ledger_path,
        )
