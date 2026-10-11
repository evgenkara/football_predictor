"""Report frozen M7R prospective shadow results."""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from django.core.management.base import (
    BaseCommand,
)

from sklearn.metrics import (
    brier_score_loss,
    log_loss,
    roc_auc_score,
)


class Command(BaseCommand):
    help = (
        "Report prospective frozen M7R "
        "candidate scorer shadow."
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
        root = (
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

        shadow_path = (
            root
            / "prospective_shadow.jsonl"
        )

        settlements_path = (
            candidate_root
            / "settlements.jsonl"
        )

        if not shadow_path.exists():
            print(
                "No M7R prospective "
                "shadow candidates yet."
            )

            return

        shadows = []

        with shadow_path.open(
            encoding="utf-8"
        ) as stream:

            for line in stream:
                if line.strip():
                    shadows.append(
                        json.loads(
                            line
                        )
                    )

        settlements = {}

        if settlements_path.exists():

            with settlements_path.open(
                encoding="utf-8"
            ) as stream:

                for line in stream:
                    if not line.strip():
                        continue

                    row = json.loads(
                        line
                    )

                    settlements[
                        (
                            int(
                                row["match_id"]
                            ),
                            int(
                                row["outcome"]
                            ),
                        )
                    ] = row

        settled_rows = []

        for row in shadows:

            result = settlements.get(
                (
                    int(
                        row["match_id"]
                    ),
                    int(
                        row["outcome"]
                    ),
                )
            )

            if result is not None:

                settled_rows.append(
                    (
                        row,
                        result,
                    )
                )

        print("=" * 116)

        print(
            "MAGICSCORE M7R "
            "PROSPECTIVE SHADOW"
        )

        print("=" * 116)

        print(
            "Scored rich candidates:",
            len(
                shadows
            ),
        )

        print(
            "Settled candidate rows:",
            len(
                settled_rows
            ),
        )

        print(
            "Pending candidate rows:",
            len(
                shadows
            )
            - len(
                settled_rows
            ),
        )

        # --------------------------------------------------
        # Proper scoring across ALL rich candidate outcomes.
        # --------------------------------------------------

        if settled_rows:

            y = np.asarray(
                [
                    int(
                        bool(
                            result[
                                "hit"
                            ]
                        )
                    )
                    for _, result
                    in settled_rows
                ],
                dtype=int,
            )

            models = {
                "MARKET": np.asarray(
                    [
                        row[
                            "market_probability"
                        ]
                        for row, _
                        in settled_rows
                    ],
                    dtype=float,
                ),

                "RICH_AVG": np.asarray(
                    [
                        row[
                            "rich_avg_probability"
                        ]
                        for row, _
                        in settled_rows
                    ],
                    dtype=float,
                ),

                "ALL5_AVG": np.asarray(
                    [
                        row[
                            "all5_avg_probability"
                        ]
                        for row, _
                        in settled_rows
                    ],
                    dtype=float,
                ),

                "M7R": np.asarray(
                    [
                        row[
                            "m7r_probability"
                        ]
                        for row, _
                        in settled_rows
                    ],
                    dtype=float,
                ),
            }

            print()
            print(
                "PROBABILITY QUALITY — "
                "ALL SETTLED RICH CANDIDATES"
            )

            print("-" * 116)

            print(
                f"{'MODEL':12s}"
                f"{'N':>8s}"
                f"{'HIT':>10s}"
                f"{'MEAN_P':>10s}"
                f"{'CAL':>10s}"
                f"{'LL':>12s}"
                f"{'BRIER':>12s}"
                f"{'AUC':>10s}"
            )

            for name, probabilities in (
                models.items()
            ):

                p = np.clip(
                    probabilities,
                    1e-9,
                    1 - 1e-9,
                )

                actual_rate = float(
                    np.mean(y)
                )

                mean_p = float(
                    np.mean(p)
                )

                ll = float(
                    log_loss(
                        y,
                        p,
                        labels=[
                            0,
                            1,
                        ],
                    )
                )

                br = float(
                    brier_score_loss(
                        y,
                        p,
                    )
                )

                auc = (
                    float(
                        roc_auc_score(
                            y,
                            p,
                        )
                    )
                    if len(
                        np.unique(y)
                    ) == 2
                    else None
                )

                print(
                    f"{name:12s}"
                    f"{len(y):8d}"
                    f"{actual_rate*100:9.2f}%"
                    f"{mean_p*100:9.2f}%"
                    f"{(actual_rate-mean_p)*100:+9.2f}pp"
                    f"{ll:12.6f}"
                    f"{br:12.6f}"
                    + (
                        f"{auc:10.6f}"
                        if auc is not None
                        else f"{'n/a':>10s}"
                    )
                )

        # --------------------------------------------------
        # Product-like selection:
        # highest predicted EV per match, then threshold.
        # --------------------------------------------------

        groups = defaultdict(
            list
        )

        for row in shadows:

            groups[
                int(
                    row[
                        "match_id"
                    ]
                )
            ].append(
                row
            )

        print()
        print(
            "FROZEN PRODUCT SHADOW RULES"
        )

        print("-" * 116)

        print(
            f"{'RULE':14s}"
            f"{'TOTAL':>8s}"
            f"{'SETTLED':>10s}"
            f"{'PENDING':>10s}"
            f"{'HIT':>10s}"
            f"{'ODDS':>10s}"
            f"{'PROFIT':>12s}"
            f"{'ROI':>10s}"
        )

        rules = {
            "M7R_EV05": 0.05,
            "M7R_EV10": 0.10,
        }

        for name, threshold in (
            rules.items()
        ):
            selected = []

            for match_id, rows in (
                groups.items()
            ):

                best = max(
                    rows,
                    key=lambda row: (
                        float(
                            row[
                                "predicted_ev"
                            ]
                        ),
                        float(
                            row[
                                "m7r_probability"
                            ]
                        ),
                    ),
                )

                if (
                    float(
                        best[
                            "predicted_ev"
                        ]
                    )
                    >= threshold
                ):
                    selected.append(
                        best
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

            pending = (
                len(selected)
                - n
            )

            if n:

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

                odds = (
                    sum(
                        float(
                            row[
                                "odds"
                            ]
                        )
                        for row, _
                        in settled
                    )
                    / n
                )

                print(
                    f"{name:14s}"
                    f"{len(selected):8d}"
                    f"{n:10d}"
                    f"{pending:10d}"
                    f"{hits/n*100:9.2f}%"
                    f"{odds:10.3f}"
                    f"{profit:+12.2f}"
                    f"{profit/n*100:+9.2f}%"
                )

            else:
                print(
                    f"{name:14s}"
                    f"{len(selected):8d}"
                    f"{0:10d}"
                    f"{pending:10d}"
                )
