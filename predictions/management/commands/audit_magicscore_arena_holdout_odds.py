"""Audit frozen Arena holdout tiers against historical pre-match 1X2 odds."""

import gzip
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from django.core.management.base import BaseCommand, CommandError

from predictions.models import ApiFootballOddsSnapshot
from predictions.management.commands.report_magicscore_v091 import (
    _predicted_outcome_median_odds,
)


TIERS = {
    "CORE_090": 0.90,
    "ELITE_092": 0.92,
    "MAGIC_094": 0.94,
}

OUTCOME_KEYS = {
    0: "H",
    1: "D",
    2: "A",
}


def load_predictions(path):
    rows = {}

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            row = json.loads(line)

            p = np.asarray(
                [
                    row["p_home"],
                    row["p_draw"],
                    row["p_away"],
                ],
                dtype=float,
            )

            rows[int(row["match_id"])] = {
                "match_id": int(row["match_id"]),
                "kickoff": row["kickoff"],
                "actual": int(row["actual_outcome"]),
                "p": p,
                "pred": int(np.argmax(p)),
                "conf": float(np.max(p)),
            }

    return rows


def summarize(rows):
    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "mean_odds": None,
            "median_odds": None,
            "flat_roi": None,
        }

    correct = sum(
        row["correct"]
        for row in rows
    )

    odds = np.asarray(
        [row["odds"] for row in rows],
        dtype=float,
    )

    profits = np.asarray(
        [
            row["odds"] - 1.0
            if row["correct"]
            else -1.0
            for row in rows
        ],
        dtype=float,
    )

    return {
        "n": len(rows),
        "accuracy": correct / len(rows),
        "mean_odds": float(
            np.mean(odds)
        ),
        "median_odds": float(
            np.median(odds)
        ),
        # Descriptive proxy only:
        # median bookmaker price is not necessarily
        # a single executable bookmaker quote.
        "flat_roi": float(
            np.sum(profits) / len(rows)
        ),
    }


class Command(BaseCommand):
    help = (
        "Audit frozen Arena archive-holdout "
        "consensus tiers against API-Football odds."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--root",
            default="artifacts/model_arena/v1",
        )

    def handle(self, *args, **options):
        root = Path(
            options["root"]
        ).expanduser().resolve()

        m2_path = (
            root
            / "archive_holdout_m2b_poisson_context_predictions.jsonl.gz"
        )

        m3_path = (
            root
            / "archive_holdout_m3b_direct_hgb_context_predictions.jsonl.gz"
        )

        if not m2_path.exists() or not m3_path.exists():
            raise CommandError(
                "Frozen holdout prediction files are missing"
            )

        m2 = load_predictions(m2_path)
        m3 = load_predictions(m3_path)

        common_ids = sorted(
            set(m2) & set(m3)
        )

        tier_rows = defaultdict(list)
        selected_match_ids = set()

        # ------------------------------------------------------
        # Reconstruct frozen tiers exactly.
        # ------------------------------------------------------

        for match_id in common_ids:
            a = m2[match_id]
            b = m3[match_id]

            if a["pred"] != b["pred"]:
                continue

            min_conf = min(
                a["conf"],
                b["conf"],
            )

            consensus_probability = (
                float(
                    a["p"][a["pred"]]
                    + b["p"][b["pred"]]
                )
                / 2.0
            )

            for tier_name, threshold in TIERS.items():
                if min_conf < threshold:
                    continue

                tier_rows[tier_name].append(
                    {
                        "match_id": match_id,
                        "kickoff": a["kickoff"],
                        "actual": a["actual"],
                        "pred": a["pred"],
                        "min_conf": min_conf,
                        "consensus_probability": (
                            consensus_probability
                        ),
                    }
                )

                selected_match_ids.add(
                    match_id
                )

        # ------------------------------------------------------
        # Latest AVAILABLE pre-kickoff snapshot per match.
        # This mirrors existing Magicscore V091 odds semantics.
        # ------------------------------------------------------

        latest_snapshot = {}

        snapshots = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                match_id__in=selected_match_ids,
                available=True,
            )
            .order_by(
                "match_id",
                "-captured_at",
            )
        )

        for snapshot in snapshots.iterator(
            chunk_size=1000
        ):
            match_id = snapshot.match_id

            if match_id in latest_snapshot:
                continue

            if snapshot.captured_at is None:
                continue

            if snapshot.kickoff is None:
                continue

            if (
                snapshot.captured_at
                >= snapshot.kickoff
            ):
                continue

            latest_snapshot[
                match_id
            ] = snapshot

        report = {}

        print("=" * 105)
        print("MAGICSCORE ARENA — ARCHIVE HOLDOUT ODDS AUDIT")
        print("=" * 105)
        print()
        print(
            "Odds source: API-Football historical "
            "pre-match Match Winner / 1X2"
        )
        print(
            "Price: median bookmaker odds for "
            "the predicted outcome"
        )
        print()

        for tier_name in (
            "CORE_090",
            "ELITE_092",
            "MAGIC_094",
        ):
            base = tier_rows[
                tier_name
            ]

            priced = []

            for row in base:
                snapshot = latest_snapshot.get(
                    row["match_id"]
                )

                if snapshot is None:
                    continue

                outcome_key = OUTCOME_KEYS[
                    row["pred"]
                ]

                odds = (
                    _predicted_outcome_median_odds(
                        snapshot,
                        outcome_key,
                    )
                )

                if odds is None:
                    continue

                odds = float(odds)

                if not np.isfinite(odds):
                    continue

                if odds <= 1.0:
                    continue

                priced.append(
                    {
                        **row,
                        "odds": odds,
                        "correct": (
                            row["pred"]
                            == row["actual"]
                        ),
                        "captured_at": (
                            snapshot.captured_at.isoformat()
                        ),
                        "hours_to_kickoff": (
                            snapshot.hours_to_kickoff
                        ),
                    }
                )

            main = [
                row
                for row in priced
                if row["odds"] >= 1.40
            ]

            express = [
                row
                for row in priced
                if (
                    1.15
                    <= row["odds"]
                    < 1.40
                )
            ]

            sub_115 = [
                row
                for row in priced
                if row["odds"] < 1.15
            ]

            all_summary = summarize(
                priced
            )
            main_summary = summarize(
                main
            )
            express_summary = summarize(
                express
            )
            low_summary = summarize(
                sub_115
            )

            report[tier_name] = {
                "frozen_threshold": (
                    TIERS[tier_name]
                ),
                "tier_n": len(base),
                "odds_available_n": (
                    len(priced)
                ),
                "odds_coverage": (
                    len(priced) / len(base)
                    if base
                    else None
                ),
                "all_priced": (
                    all_summary
                ),
                "main_odds_gte_1_40": (
                    main_summary
                ),
                "express_odds_1_15_1_39": (
                    express_summary
                ),
                "odds_below_1_15": (
                    low_summary
                ),
            }

            print("-" * 105)
            print(tier_name)
            print(
                f"Frozen tier:       "
                f"N={len(base)}"
            )
            print(
                f"Odds available:    "
                f"N={len(priced)} "
                f"coverage="
                f"{len(priced)/len(base)*100 if base else 0:.2f}%"
            )

            def show(
                label,
                rows,
                result,
            ):
                if not rows:
                    print(
                        f"{label:20s} N=0"
                    )
                    return

                print(
                    f"{label:20s} "
                    f"N={result['n']:4d} "
                    f"ACC={result['accuracy']*100:6.2f}% "
                    f"AVG_ODDS={result['mean_odds']:.3f} "
                    f"MED_ODDS={result['median_odds']:.3f} "
                    f"ROI_PROXY={result['flat_roi']*100:+7.2f}%"
                )

            show(
                "ALL PRICED",
                priced,
                all_summary,
            )

            show(
                "ODDS >= 1.40",
                main,
                main_summary,
            )

            show(
                "ODDS 1.15-1.39",
                express,
                express_summary,
            )

            show(
                "ODDS < 1.15",
                sub_115,
                low_summary,
            )

        output_path = (
            root
            / "archive_holdout_odds_audit.json"
        )

        output_path.write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        print()
        print(
            "Saved:",
            output_path,
        )
        print()
        print(
            "NOTE: ROI_PROXY uses median bookmaker odds "
            "and is descriptive, not an executable "
            "single-bookmaker backtest."
        )
