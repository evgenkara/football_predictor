"""M16B: Draw Shield audit over actual M12 validation selections."""

from __future__ import annotations

from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path

import numpy as np
from django.core.management.base import BaseCommand, CommandError

from football.models import Match


SOURCE = Path(
    "artifacts/model_arena/daily_selector_m12_v1/"
    "m12_validation_selections.jsonl.gz"
)

INVENTORY = Path(
    "artifacts/model_arena/market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

OUTPUT = Path(
    "artifacts/model_arena/draw_shield_m16b_v1"
)

MIN_ODDS = 1.40
MAX_ODDS = 2.50


def read_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def actual_result(home, away):
    if home > away:
        return "H"
    if home < away:
        return "A"
    return "D"


def shield_for(outcome):
    if outcome == "H":
        return "1X"
    if outcome == "A":
        return "X2"
    return None


def shield_hit(actual, shield):
    if shield == "1X":
        return int(actual in ("H", "D"))
    if shield == "X2":
        return int(actual in ("D", "A"))
    raise ValueError(shield)


def bet_profit(hit, odds):
    return float(odds) - 1.0 if hit else -1.0


def summarize(rows):
    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "avg_odds": None,
            "profit": 0.0,
            "roi": None,
        }

    profit = sum(row["profit"] for row in rows)

    return {
        "n": len(rows),
        "accuracy": float(
            np.mean([row["hit"] for row in rows])
        ),
        "avg_odds": float(
            np.mean([row["odds"] for row in rows])
        ),
        "profit": float(profit),
        "roi": float(profit / len(rows)),
    }


def paired_summary(rows):
    if not rows:
        return {
            "n": 0,
        }

    original_profit = sum(
        row["original_profit"]
        for row in rows
    )

    shield_profit = sum(
        row["shield_profit"]
        for row in rows
    )

    draw_losses = sum(
        row["draw_loss"]
        for row in rows
    )

    rescued = sum(
        row["rescued_draw"]
        for row in rows
    )

    return {
        "n": len(rows),

        "original_accuracy": float(
            np.mean([
                row["original_hit"]
                for row in rows
            ])
        ),

        "shield_accuracy": float(
            np.mean([
                row["shield_hit"]
                for row in rows
            ])
        ),

        "original_avg_odds": float(
            np.mean([
                row["original_odds"]
                for row in rows
            ])
        ),

        "shield_avg_odds": float(
            np.mean([
                row["shield_odds"]
                for row in rows
            ])
        ),

        "original_roi": float(
            original_profit / len(rows)
        ),

        "shield_roi": float(
            shield_profit / len(rows)
        ),

        "draw_losses": int(draw_losses),
        "rescued_draws": int(rescued),

        "draw_rescue_rate": (
            float(rescued / draw_losses)
            if draw_losses
            else None
        ),
    }


def main():
    if not SOURCE.is_file():
        raise CommandError(
            f"Missing M12 source: {SOURCE}"
        )

    if not INVENTORY.is_file():
        raise CommandError(
            f"Missing market inventory: {INVENTORY}"
        )

    selections = [
        row
        for row in read_gz(SOURCE)
        if str(
            row.get("universe", "")
        ).upper() == "PRIMARY"
    ]

    if not selections:
        raise CommandError(
            "M12 selection ledger empty"
        )

    # ------------------------------------------------------
    # Real Double Chance prices.
    # ------------------------------------------------------
    dc = {}

    for row in read_gz(INVENTORY):
        if row.get("pre_match_valid") is not True:
            continue

        if str(
            row.get("market_family", "")
        ).upper() != "DOUBLE_CHANCE":
            continue

        outcome = str(
            row.get("outcome", "")
        ).upper()

        if outcome not in ("1X", "X2"):
            continue

        try:
            match_id = int(row["match_id"])
            odds = float(row["median_odds"])
            books = int(
                row.get("bookmaker_count", 0)
                or 0
            )
        except (
            KeyError,
            TypeError,
            ValueError,
        ):
            continue

        if not (
            MIN_ODDS
            <= odds
            < MAX_ODDS
        ):
            continue

        key = (
            match_id,
            outcome,
        )

        previous = dc.get(key)

        if (
            previous is None
            or books
            > int(
                previous.get(
                    "bookmaker_count",
                    0,
                )
                or 0
            )
        ):
            dc[key] = row

    # ------------------------------------------------------
    # Finished matches only.
    # ------------------------------------------------------
    ids = {
        int(row["match_id"])
        for row in selections
    }

    matches = {
        int(row["id"]): row
        for row in (
            Match.objects
            .filter(
                id__in=ids,
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .values(
                "id",
                "home_score",
                "away_score",
            )
        )
    }

    audit = []
    quality = Counter()

    for row in selections:
        match_id = int(
            row["match_id"]
        )

        match = matches.get(
            match_id
        )

        if match is None:
            quality[
                "not_finished"
            ] += 1
            continue

        outcome = str(
            row["outcome_key"]
        ).upper()

        if outcome not in (
            "H",
            "A",
        ):
            quality[
                "non_side_pick"
            ] += 1
            continue

        shield = shield_for(
            outcome
        )

        actual = actual_result(
            int(match["home_score"]),
            int(match["away_score"]),
        )

        original_odds = float(
            row["odds"]
        )

        original_hit = int(
            actual == outcome
        )

        original_profit = bet_profit(
            original_hit,
            original_odds,
        )

        dc_row = dc.get(
            (
                match_id,
                shield,
            )
        )

        shield_available = (
            dc_row is not None
        )

        item = {
            "selector": row["selector"],
            "policy": row["policy"],
            "rank_in_day": int(
                row["rank_in_day"]
            ),
            "local_date": row[
                "local_date"
            ],

            "match_id": match_id,
            "kickoff": row["kickoff"],

            "outcome": outcome,
            "actual": actual,

            "m10r_probability": float(
                row["m10r_probability"]
            ),
            "market_probability": float(
                row["market_probability"]
            ),

            "original_odds": (
                original_odds
            ),
            "original_hit": (
                original_hit
            ),
            "original_profit": (
                original_profit
            ),

            "shield_outcome": shield,
            "shield_available": (
                shield_available
            ),

            "draw_loss": int(
                actual == "D"
                and not original_hit
            ),
        }

        if dc_row is not None:
            shield_odds = float(
                dc_row["median_odds"]
            )

            sh_hit = shield_hit(
                actual,
                shield,
            )

            sh_profit = bet_profit(
                sh_hit,
                shield_odds,
            )

            item.update({
                "shield_odds": (
                    shield_odds
                ),
                "shield_hit": (
                    sh_hit
                ),
                "shield_profit": (
                    sh_profit
                ),
                "rescued_draw": int(
                    item["draw_loss"]
                    and sh_hit
                ),

                # Hybrid uses DC whenever
                # qualifying shield exists.
                "hybrid_odds": (
                    shield_odds
                ),
                "hybrid_hit": (
                    sh_hit
                ),
                "hybrid_profit": (
                    sh_profit
                ),
            })

        else:
            item.update({
                "shield_odds": None,
                "shield_hit": None,
                "shield_profit": None,
                "rescued_draw": 0,

                "hybrid_odds": (
                    original_odds
                ),
                "hybrid_hit": (
                    original_hit
                ),
                "hybrid_profit": (
                    original_profit
                ),
            })

        audit.append(item)

    if not audit:
        raise CommandError(
            "No settled M12 rows for M16B"
        )

    # ------------------------------------------------------
    # Report per selector + policy.
    # ------------------------------------------------------
    groups = defaultdict(list)

    for row in audit:
        groups[
            (
                row["selector"],
                row["policy"],
            )
        ].append(row)

    group_report = {}

    for (
        selector,
        policy,
    ), rows in sorted(
        groups.items()
    ):
        original = [
            {
                "hit": r["original_hit"],
                "odds": r["original_odds"],
                "profit": r["original_profit"],
            }
            for r in rows
        ]

        hybrid = [
            {
                "hit": r["hybrid_hit"],
                "odds": r["hybrid_odds"],
                "profit": r["hybrid_profit"],
            }
            for r in rows
        ]

        shieldable = [
            r
            for r in rows
            if r["shield_available"]
        ]

        draw_losses = sum(
            r["draw_loss"]
            for r in rows
        )

        shieldable_draw_losses = sum(
            r["draw_loss"]
            and r["shield_available"]
            for r in rows
        )

        rescued = sum(
            r["rescued_draw"]
            for r in rows
        )

        key = (
            f"{selector}::{policy}"
        )

        group_report[key] = {
            "selector": selector,
            "policy": policy,

            "rows": len(rows),
            "unique_matches": len({
                r["match_id"]
                for r in rows
            }),

            "H": sum(
                r["outcome"] == "H"
                for r in rows
            ),

            "A": sum(
                r["outcome"] == "A"
                for r in rows
            ),

            "shield_available": len(
                shieldable
            ),

            "shield_availability_rate": (
                len(shieldable)
                / len(rows)
            ),

            "draw_losses": int(
                draw_losses
            ),

            "shieldable_draw_losses": int(
                shieldable_draw_losses
            ),

            "rescued_draws": int(
                rescued
            ),

            "rescue_rate_all_draw_losses": (
                rescued / draw_losses
                if draw_losses
                else None
            ),

            "original": summarize(
                original
            ),

            "hybrid": summarize(
                hybrid
            ),

            "same_match_shield_subset": (
                paired_summary(
                    shieldable
                )
            ),
        }

    selectors = Counter(
        row["selector"]
        for row in audit
    )

    policies = Counter(
        row["policy"]
        for row in audit
    )

    outcomes = Counter(
        row["outcome"]
        for row in audit
    )

    report = {
        "experiment": (
            "draw_shield_m16b_v1"
        ),

        "warning": (
            "RETROSPECTIVE AUDIT / "
            "NO TRAINING / "
            "NOT FRESH VALIDATION"
        ),

        "source": str(
            SOURCE
        ),

        "hard_minimum_dc_odds": (
            MIN_ODDS
        ),

        "counts": {
            "source_rows": len(
                selections
            ),
            "settled_rows": len(
                audit
            ),
            "unique_matches": len({
                row["match_id"]
                for row in audit
            }),
            "selectors": dict(
                selectors
            ),
            "policies": dict(
                policies
            ),
            "outcomes": dict(
                outcomes
            ),
        },

        "groups": group_report,

        "data_quality": dict(
            quality
        ),
    }

    OUTPUT.mkdir(
        parents=True,
        exist_ok=True,
    )

    (
        OUTPUT
        / "m16b_report.json"
    ).write_text(
        json.dumps(
            report,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    with gzip.open(
        OUTPUT
        / "m16b_rows.jsonl.gz",
        "wt",
        encoding="utf-8",
    ) as f:
        for row in audit:
            f.write(
                json.dumps(
                    row,
                    sort_keys=True,
                )
                + "\n"
            )

    lines = [
        "MAGICSCORE M16B DRAW SHIELD OVER M12",
        "RETROSPECTIVE / NO TRAINING",
        "",
        "RULE:",
        "H -> 1X",
        "A -> X2",
        "only when 1.40 <= DC median odds < 2.50",
        "",
        f"Source rows: {len(selections)}",
        f"Settled rows: {len(audit)}",
        (
            f"Unique matches: "
            f"{report['counts']['unique_matches']}"
        ),
        (
            f"Outcomes: "
            f"{dict(outcomes)}"
        ),
        "",
        "SELECTORS",
    ]

    for name, n in sorted(
        selectors.items()
    ):
        lines.append(
            f"  {name}: {n}"
        )

    lines += [
        "",
        "RESULTS BY SELECTOR / POLICY",
    ]

    for key, item in group_report.items():
        o = item["original"]
        h = item["hybrid"]
        s = item[
            "same_match_shield_subset"
        ]

        lines += [
            "",
            key,
            (
                f"  N={item['rows']} "
                f"H={item['H']} "
                f"A={item['A']} "
                f"shield={item['shield_available']} "
                f"({item['shield_availability_rate']:.1%})"
            ),
            (
                f"  draws lost={item['draw_losses']} "
                f"shieldable={item['shieldable_draw_losses']} "
                f"rescued={item['rescued_draws']}"
            ),
            (
                f"  ORIGINAL "
                f"ACC={o['accuracy']} "
                f"ODDS={o['avg_odds']} "
                f"ROI={o['roi']}"
            ),
            (
                f"  HYBRID   "
                f"ACC={h['accuracy']} "
                f"ODDS={h['avg_odds']} "
                f"ROI={h['roi']}"
            ),
        ]

        if s.get("n"):
            lines.append(
                "  SAME MATCHES "
                f"N={s['n']} "
                f"ACC {s['original_accuracy']:.4f}"
                f" -> {s['shield_accuracy']:.4f} | "
                f"ODDS {s['original_avg_odds']:.3f}"
                f" -> {s['shield_avg_odds']:.3f} | "
                f"ROI {s['original_roi']:.4f}"
                f" -> {s['shield_roi']:.4f}"
            )

    text = "\n".join(
        lines
    ) + "\n"

    (
        OUTPUT
        / "m16b_report.txt"
    ).write_text(
        text,
        encoding="utf-8",
    )

    return text


class Command(BaseCommand):
    help = (
        "Audit Draw Shield over actual M12 selections."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        self.stdout.write(
            main()
        )
