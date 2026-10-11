"""Settle prospective Selection V2 shadow picks."""

import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from django.core.management.base import BaseCommand
from django.utils import timezone

from football.models import Match

from predictions.services.model_arena.prospective_v2 import (
    load_freeze,
)


def wilson(correct, n):
    if not n:
        return None

    z = 1.959963984540054
    p = correct / n

    d = 1.0 + z * z / n

    center = (
        p
        + z * z / (2.0 * n)
    )

    margin = (
        z
        * math.sqrt(
            (
                p * (1.0 - p)
                + z * z / (4.0 * n)
            )
            / n
        )
    )

    return (
        (center - margin) / d,
        (center + margin) / d,
    )


def actual_outcome(match):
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


class Command(BaseCommand):
    help = (
        "Settle prospective Magicscore "
        "Selection V2 shadow picks."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default="artifacts/model_arena/v1",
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

        freeze, _, freeze_hash = (
            load_freeze(
                root
            )
        )

        picks_path = (
            root
            / "selection_v2_prospective_picks.jsonl"
        )

        settlements_path = (
            root
            / "selection_v2_prospective_settlements.jsonl"
        )

        if not picks_path.exists():
            self.stdout.write(
                "No prospective picks yet."
            )
            return

        picks = {}

        with picks_path.open(
            "r",
            encoding="utf-8",
        ) as stream:

            for line in stream:
                line = line.strip()

                if not line:
                    continue

                row = json.loads(
                    line
                )

                key = (
                    row["rule"],
                    int(
                        row["match_id"]
                    ),
                )

                # First frozen observation wins forever.
                picks.setdefault(
                    key,
                    row,
                )

        settled = {}

        if settlements_path.exists():
            with settlements_path.open(
                "r",
                encoding="utf-8",
            ) as stream:

                for line in stream:
                    line = line.strip()

                    if not line:
                        continue

                    row = json.loads(
                        line
                    )

                    key = (
                        row["rule"],
                        int(
                            row["match_id"]
                        ),
                    )

                    settled.setdefault(
                        key,
                        row,
                    )

        pending_ids = {
            match_id
            for (
                rule,
                match_id
            ) in picks
            if (
                rule,
                match_id,
            ) not in settled
        }

        finished = {
            match.id: match
            for match in (
                Match.objects
                .filter(
                    id__in=pending_ids,
                    status="finished",
                    home_score__isnull=False,
                    away_score__isnull=False,
                )
            )
        }

        now = timezone.now()

        new_settlements = []

        for key, pick in picks.items():

            if key in settled:
                continue

            match = finished.get(
                pick["match_id"]
            )

            if match is None:
                continue

            actual = actual_outcome(
                match
            )

            predicted = int(
                pick["pick"]
            )

            correct = (
                predicted == actual
            )

            odds = float(
                pick["odds"]
            )

            profit = (
                odds - 1.0
                if correct
                else -1.0
            )

            row = {
                "schema_version": 1,
                "experiment": (
                    "selection_v2_prospective"
                ),
                "freeze_sha256": (
                    freeze_hash
                ),
                "settled_at": (
                    now.isoformat()
                ),
                "rule": (
                    pick["rule"]
                ),
                "match_id": (
                    pick["match_id"]
                ),
                "kickoff": (
                    pick["kickoff"]
                ),
                "pick": predicted,
                "pick_key": (
                    pick["pick_key"]
                ),
                "actual": actual,
                "home_score": int(
                    match.home_score
                ),
                "away_score": int(
                    match.away_score
                ),
                "correct": correct,
                "odds": odds,
                "profit_units": (
                    profit
                ),
                "min_confidence": (
                    pick[
                        "min_confidence"
                    ]
                ),
                "model_probability": (
                    pick[
                        "model_probability"
                    ]
                ),
                "market_probability": (
                    pick[
                        "market_probability"
                    ]
                ),
                "edge": (
                    pick["edge"]
                ),
            }

            new_settlements.append(
                row
            )

            settled[
                key
            ] = row

        if new_settlements:
            with settlements_path.open(
                "a",
                encoding="utf-8",
            ) as stream:

                for row in (
                    new_settlements
                ):
                    stream.write(
                        json.dumps(
                            row,
                            sort_keys=True,
                        )
                        + "\n"
                    )

                stream.flush()

        print("=" * 105)
        print(
            "MAGICSCORE SELECTION V2 "
            "— PROSPECTIVE STATUS"
        )
        print("=" * 105)

        print()
        print(
            "New settlements:",
            len(new_settlements),
        )

        checkpoints = (
            freeze[
                "validation_policy"
            ][
                "report_checkpoints"
            ]
        )

        by_rule = defaultdict(
            list
        )

        for row in settled.values():
            by_rule[
                row["rule"]
            ].append(
                row
            )

        print()
        print(
            f"{'RULE':12s}"
            f"{'FROZEN':>9s}"
            f"{'SETTLED':>9s}"
            f"{'PENDING':>9s}"
            f"{'ACC':>9s}"
            f"{'95% CI':>18s}"
            f"{'AVG O':>8s}"
            f"{'MED O':>8s}"
            f"{'PROFIT':>10s}"
            f"{'ROI':>9s}"
        )

        print("-" * 105)

        for rule in (
            "V2_PRIMARY",
            "V2_STRICT",
            "V2_VOLUME",
        ):
            frozen_n = sum(
                key[0] == rule
                for key in picks
            )

            rows = by_rule[
                rule
            ]

            n = len(rows)

            pending = (
                frozen_n - n
            )

            if not n:
                print(
                    f"{rule:12s}"
                    f"{frozen_n:9d}"
                    f"{0:9d}"
                    f"{pending:9d}"
                    f"{'n/a':>9s}"
                )
                continue

            correct = sum(
                row["correct"]
                for row in rows
            )

            acc = (
                correct / n
            )

            ci = wilson(
                correct,
                n,
            )

            odds = [
                float(
                    row["odds"]
                )
                for row in rows
            ]

            profit = sum(
                float(
                    row[
                        "profit_units"
                    ]
                )
                for row in rows
            )

            roi = (
                profit / n
            )

            ci_text = (
                f"{ci[0]*100:.1f}"
                f"–"
                f"{ci[1]*100:.1f}%"
            )

            print(
                f"{rule:12s}"
                f"{frozen_n:9d}"
                f"{n:9d}"
                f"{pending:9d}"
                f"{acc*100:8.2f}%"
                f"{ci_text:>18s}"
                f"{np.mean(odds):8.3f}"
                f"{np.median(odds):8.3f}"
                f"{profit:+10.2f}"
                f"{roi*100:+8.2f}%"
            )

            reached = [
                value
                for value in checkpoints
                if n >= value
            ]

            next_checkpoint = next(
                (
                    value
                    for value in checkpoints
                    if n < value
                ),
                None,
            )

            print(
                f"  checkpoints reached: "
                f"{reached or 'none'}"
            )

            print(
                f"  next checkpoint: "
                f"{next_checkpoint or 'complete'}"
            )

            missed_draws = sum(
                (
                    row["actual"] == 1
                    and row["pick"] != 1
                    and not row["correct"]
                )
                for row in rows
            )

            wrong_ha = sum(
                (
                    row["actual"] in (0, 2)
                    and row["pick"] in (0, 2)
                    and row["actual"]
                    != row["pick"]
                )
                for row in rows
            )

            errors = (
                n - correct
            )

            print(
                f"  errors={errors} "
                f"missed_draw={missed_draws} "
                f"wrong_HA={wrong_ha}"
            )

        print()
        print(
            "Frozen ledger:",
            picks_path,
        )

        print(
            "Settlement ledger:",
            settlements_path,
        )
