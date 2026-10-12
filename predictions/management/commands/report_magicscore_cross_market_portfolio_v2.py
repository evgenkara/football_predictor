from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.cross_market_portfolio_v2 import (
    ARMS,
    CANDIDATES,
    CANDIDATE_ROOT,
    DAYS,
    LIVE,
    M13_ROOT,
    M15_ROOT,
    POLICIES,
    ROOT,
    SELECTIONS,
    check_observed,
    checkpoint,
    load_freeze,
    local_date,
    read_jsonl,
)

from predictions.services.model_arena.market_residual_m10 import (
    probability_metrics,
)


OUTCOME_NUMBER = {
    "H": 0,
    "D": 1,
    "A": 2,
}


def fmt(value, n=3):
    return (
        "n/a"
        if value is None
        else f"{value:.{n}f}"
    )


def load_settlements(
    candidate_root=CANDIDATE_ROOT,
    m13_root=M13_ROOT,
    m15_root=M15_ROOT,
    source_freezes=None,
):
    (
        m10,
        m10_hash,
        m12,
        m12_hash,
        m13,
        m13_hash,
        m15,
        m15_hash,
    ) = source_freezes

    result = {}

    for row in read_jsonl(
        Path(candidate_root)
        / "settlements.jsonl"
    ):
        if (
            row.get(
                "freeze_sha256"
            )
            != m10[
                "candidate_outcome_v2"
            ][
                "freeze_sha256"
            ]
        ):
            raise CommandError(
                "1X2 settlement source freeze mismatch"
            )

        outcome = next(
            (
                key
                for key, value
                in OUTCOME_NUMBER.items()
                if value
                == int(
                    row["outcome"]
                )
            ),
            None,
        )

        identity = (
            "1X2",
            int(row["match_id"]),
            outcome,
        )

        if identity in result:
            raise CommandError(
                "Duplicate 1X2 settlement"
            )

        result[
            identity
        ] = {
            "hit": int(
                row["hit"]
            ),
            "profit_units": float(
                row[
                    "profit_units"
                ]
            ),
        }

    for row in read_jsonl(
        Path(m13_root)
        / "prospective_settlements.jsonl"
    ):
        if (
            row.get(
                "m13_freeze_sha256"
            )
            != m13_hash
        ):
            raise CommandError(
                "BTTS settlement source freeze mismatch"
            )

        identity = (
            "BTTS",
            int(
                row["match_id"]
            ),
            row["outcome"],
        )

        if identity in result:
            raise CommandError(
                "Duplicate BTTS settlement"
            )

        result[
            identity
        ] = {
            "hit": int(
                row["hit"]
            ),
            "profit_units": float(
                row[
                    "profit_units"
                ]
            ),
        }

    for row in read_jsonl(
        Path(m15_root)
        / "m15_prospective_settlements.jsonl"
    ):
        identity = (
            "DOUBLE_CHANCE",
            int(
                row["match_id"]
            ),
            row["outcome"],
        )

        if identity in result:
            raise CommandError(
                "Duplicate DC settlement"
            )

        result[
            identity
        ] = {
            "hit": int(
                row["hit"]
            ),
            "profit_units": float(
                row[
                    "profit_units"
                ]
            ),
        }

    return result


def summary(
    rows,
    dates,
    settlements,
    k=None,
):
    confirmed = [
        (
            row,
            settlements[
                (
                    row["market"],
                    row["match_id"],
                    row["outcome"],
                )
            ],
        )
        for row in rows
        if (
            row["market"],
            row["match_id"],
            row["outcome"],
        )
        in settlements
    ]

    n = len(
        confirmed
    )

    metrics = (
        probability_metrics(
            [
                {
                    **row,
                    "hit": settlement[
                        "hit"
                    ],
                }
                for row, settlement
                in confirmed
            ],
            [
                row[
                    "probability"
                ]
                for row, settlement
                in confirmed
            ],
        )
        if n
        else None
    )

    counts = [
        sum(
            row["local_date"]
            == day
            for row in rows
        )
        for day in dates
    ]

    comp = Counter(
        row["market"]
        for row in rows
    )

    profit = sum(
        settlement[
            "profit_units"
        ]
        for _, settlement
        in confirmed
    )

    return {
        "picks": len(
            rows
        ),
        "settled": n,
        "pending": (
            len(rows)
            - n
        ),
        "accuracy": (
            metrics[
                "actual_hit_rate"
            ]
            if metrics
            else None
        ),
        "mean_probability": (
            metrics[
                "mean_predicted_probability"
            ]
            if metrics
            else None
        ),
        "calibration_gap": (
            metrics[
                "calibration_gap"
            ]
            if metrics
            else None
        ),
        "logloss": (
            metrics[
                "logloss"
            ]
            if metrics
            else None
        ),
        "brier": (
            metrics[
                "brier"
            ]
            if metrics
            else None
        ),
        "average_odds": (
            mean(
                row[
                    "frozen_odds"
                ]
                for row, _
                in confirmed
            )
            if n
            else None
        ),
        "profit_units": (
            profit
        ),
        "roi": (
            profit / n
            if n
            else None
        ),
        "one_x_two": (
            comp["1X2"]
        ),
        "btts": (
            comp["BTTS"]
        ),
        "double_chance": (
            comp[
                "DOUBLE_CHANCE"
            ]
        ),
        "days_full_k": (
            sum(
                value >= k
                for value in counts
            )
            if k
            else None
        ),
        "checkpoint": (
            checkpoint(
                n
            )
        ),
    }


class Command(BaseCommand):
    help = (
        "Report prospective Cross-Market Portfolio v2."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default=str(ROOT),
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

        (
            freeze,
            digest,
            sources,
        ) = load_freeze(
            root
        )

        observed = read_jsonl(
            root / CANDIDATES
        )

        check_observed(
            observed,
            freeze,
            digest,
        )

        days = read_jsonl(
            root / DAYS
        )

        selections = read_jsonl(
            root / SELECTIONS
        )

        today = local_date(
            datetime.now(
                timezone.utc
            )
        )

        if any(
            row["local_date"]
            >= today
            or row.get(
                "portfolio_freeze_sha256"
            )
            != digest
            for row in days
        ):
            raise CommandError(
                "Invalid v2 finalized day ledger"
            )

        keys = [
            (
                row["arm"],
                row["policy"],
                row["local_date"],
                row["match_id"],
            )
            for row in selections
        ]

        if len(set(keys)) != len(keys):
            raise CommandError(
                "Duplicate v2 selection"
            )

        settlements = load_settlements(
            source_freezes=sources
        )

        live = (
            json.loads(
                (
                    root
                    / LIVE
                ).read_text()
            )
            if (
                root
                / LIVE
            ).exists()
            else None
        )

        dates = sorted(
            row["local_date"]
            for row in days
        )

        out = self.stdout.write

        out(
            "MAGICSCORE CROSS-MARKET DAILY PORTFOLIO v2"
        )

        out(
            f"FREEZE {freeze['created_at']} "
            f"({digest})"
        )

        out(
            "A_BASE = 1X2 + BTTS"
        )
        out(
            "B_DC_MARKET = A + Double Chance / MARKET score"
        )
        out(
            "C_DC_M15 = A + Double Chance / M15 score"
        )

        out(
            "HARD ODDS: 1.40 <= odds < 2.50"
        )

        out(
            ""
        )

        out(
            "LIVE STATUS — NOT FINALIZED"
        )

        if live:
            out(
                f"DATE {live['local_date']}"
            )

            for arm in ARMS:
                item = live[
                    "arms"
                ][arm]

                out(
                    f"{arm}: "
                    f"1X2={item['eligible_1x2_matches']} "
                    f"BTTS={item['eligible_btts_matches']} "
                    f"DC={item['eligible_dc_matches']} "
                    f"UNION={item['union_matches']}"
                )

                out(
                    "POLICY   N 1X2 BTTS DC WEAKEST"
                )

                for policy in (
                    "TOP1",
                    "TOP3",
                    "TOP5",
                    "TOP10",
                    "TOP20",
                    "P60",
                    "P65",
                ):
                    p = item[
                        "policies"
                    ][policy]

                    out(
                        f"{policy:<7} "
                        f"{p['n']:2d} "
                        f"{p['one_x_two']:3d} "
                        f"{p['btts']:4d} "
                        f"{p['double_chance']:2d} "
                        f"{fmt(p['weakest_probability'])}"
                    )

        out("")
        out(
            f"FINALIZED days={len(days)} "
            f"selection_rows={len(selections)}"
        )

        out(
            "ARM          POLICY PICKS SETT PEND "
            "ACC MEAN_P CAL LL BRIER ODDS ROI "
            "1X2 BTTS DC FULL"
        )

        summaries = {}

        for arm in ARMS:
            for policy in POLICIES:
                rows = [
                    row
                    for row in selections
                    if (
                        row["arm"]
                        == arm
                        and row["policy"]
                        == policy
                    )
                ]

                k = (
                    int(
                        policy.removeprefix(
                            "TOP"
                        )
                    )
                    if policy.startswith(
                        "TOP"
                    )
                    else None
                )

                s = summary(
                    rows,
                    dates,
                    settlements,
                    k,
                )

                summaries[
                    (
                        arm,
                        policy,
                    )
                ] = s

                out(
                    f"{arm:<12} "
                    f"{policy:<6} "
                    f"{s['picks']:4d} "
                    f"{s['settled']:4d} "
                    f"{s['pending']:4d} "
                    f"{fmt(s['accuracy'])} "
                    f"{fmt(s['mean_probability'])} "
                    f"{fmt(s['calibration_gap'])} "
                    f"{fmt(s['logloss'],4)} "
                    f"{fmt(s['brier'],4)} "
                    f"{fmt(s['average_odds'])} "
                    f"{fmt(s['roi'])} "
                    f"{s['one_x_two']:3d} "
                    f"{s['btts']:4d} "
                    f"{s['double_chance']:2d} "
                    f"{s['days_full_k']}"
                )

        out("")
        out(
            "INCREMENTAL DOUBLE CHANCE — B/C vs A"
        )

        out(
            "POLICY ARM PICKS ΔPICKS FULL ΔFULL DC ACC ROI"
        )

        for policy in (
            "TOP1",
            "TOP3",
            "TOP5",
            "TOP10",
            "TOP20",
        ):
            base = summaries[
                (
                    "A_BASE",
                    policy,
                )
            ]

            for arm in (
                "B_DC_MARKET",
                "C_DC_M15",
            ):
                item = summaries[
                    (
                        arm,
                        policy,
                    )
                ]

                out(
                    f"{policy:<6} "
                    f"{arm:<11} "
                    f"{item['picks']:4d} "
                    f"{item['picks']-base['picks']:+6d} "
                    f"{item['days_full_k']} "
                    f"{(
                        item['days_full_k']
                        - base['days_full_k']
                        if item['days_full_k'] is not None
                        and base['days_full_k'] is not None
                        else 0
                    ):+5d} "
                    f"{item['double_chance']:3d} "
                    f"{fmt(item['accuracy'])} "
                    f"{fmt(item['roi'])}"
                )

        out("")
        out(
            "CHECKPOINTS — no winner/loser before 50 settled selections per arm/policy"
        )

        for arm in ARMS:
            for policy in (
                "TOP3",
                "TOP5",
                "TOP10",
                "TOP20",
            ):
                cp = summaries[
                    (
                        arm,
                        policy,
                    )
                ][
                    "checkpoint"
                ]

                out(
                    f"{arm:<12} "
                    f"{policy:<6} "
                    f"{cp['progress']} "
                    f"{cp['status']}"
                )
