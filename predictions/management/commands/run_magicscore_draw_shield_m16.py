"""M16 Draw Shield retrospective audit. No training."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from django.core.management.base import BaseCommand, CommandError

from football.models import Match
from predictions.services.model_arena.prospective_v2 import sha256


DEFAULT_INVENTORY = Path(
    "artifacts/model_arena/market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/draw_shield_m16_v1"
)

ARTIFACT_ROOT = Path("artifacts/model_arena")

CUTOFF = datetime.fromisoformat(
    "2026-09-15T00:00:00+00:00"
)

MIN_ODDS = 1.40
MAX_ODDS = 2.50

K_VALUES = (1, 3, 5, 10, 20)

KYIV = ZoneInfo("Europe/Kyiv")

PROBABILITY_KEYS = (
    "m10r_probability",
    "m10_probability",
    "m10r_prob",
)

OUTCOME_KEYS = (
    "outcome",
    "candidate_outcome",
    "pick",
)

ODDS_KEYS = (
    "odds",
    "median_odds",
)

KICKOFF_KEYS = (
    "kickoff",
    "start_timestamp",
)


def read_gzip_jsonl(path):
    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def first_key(row, keys):
    for key in keys:
        if key in row:
            return key
    return None


def detect_schema(rows):
    for row in rows:
        probability = first_key(
            row,
            PROBABILITY_KEYS,
        )
        outcome = first_key(
            row,
            OUTCOME_KEYS,
        )
        odds = first_key(
            row,
            ODDS_KEYS,
        )
        kickoff = first_key(
            row,
            KICKOFF_KEYS,
        )

        if (
            probability
            and outcome
            and odds
            and kickoff
            and "match_id" in row
        ):
            return {
                "probability": probability,
                "outcome": outcome,
                "odds": odds,
                "kickoff": kickoff,
            }

    return None


def discover_source():
    candidates = []

    for path in sorted(
        ARTIFACT_ROOT.rglob(
            "*.jsonl.gz"
        )
    ):
        path_text = str(path).lower()

        # Obvious non-candidate ledgers.
        if any(
            token in path_text
            for token in (
                "replay_features",
                "market_inventory",
                "microstructure",
            )
        ):
            continue

        sample = []

        try:
            for index, row in enumerate(
                read_gzip_jsonl(path)
            ):
                sample.append(row)

                if index >= 199:
                    break
        except Exception:
            continue

        if not sample:
            continue

        schema = detect_schema(
            sample
        )

        if schema is None:
            continue

        matched = sum(
            schema["probability"] in row
            and schema["outcome"] in row
            and schema["odds"] in row
            and "match_id" in row
            for row in sample
        )

        score = matched

        if "m10" in path_text:
            score += 1000

        if "m12" in path_text:
            score += 500

        if "validation" in path_text:
            score += 100

        candidates.append(
            (
                score,
                path,
                schema,
                len(sample),
            )
        )

    if not candidates:
        raise CommandError(
            "Could not auto-discover M10/M12 JSONL "
            "containing m10r_probability."
        )

    candidates.sort(
        key=lambda item: (
            -item[0],
            str(item[1]),
        )
    )

    winner = candidates[0]

    # Avoid silently picking an ambiguous artifact.
    if (
        len(candidates) > 1
        and candidates[1][0]
        == winner[0]
    ):
        lines = [
            "Ambiguous M10 sources:"
        ]

        for score, path, schema, n in candidates[:10]:
            lines.append(
                f"{score}: {path} "
                f"schema={schema} sample={n}"
            )

        raise CommandError(
            "\n".join(lines)
        )

    return (
        winner[1],
        winner[2],
        candidates[:10],
    )


def normalize_outcome(value):
    text = str(
        value
    ).strip().upper()

    mapping = {
        "H": "H",
        "HOME": "H",
        "1": "H",

        "D": "D",
        "DRAW": "D",
        "X": "D",

        "A": "A",
        "AWAY": "A",
        "2": "A",
    }

    return mapping.get(text)


def actual_result(home, away):
    if home > away:
        return "H"

    if home < away:
        return "A"

    return "D"


def shield_outcome(outcome):
    if outcome == "H":
        return "1X"

    if outcome == "A":
        return "X2"

    return None


def shield_hit(actual, shield):
    if shield == "1X":
        return int(
            actual in ("H", "D")
        )

    if shield == "X2":
        return int(
            actual in ("D", "A")
        )

    raise ValueError(
        f"Unsupported shield: {shield}"
    )


def profit(hit, odds):
    return (
        float(odds) - 1.0
        if hit
        else -1.0
    )


def stats(rows, prefix):
    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "average_odds": None,
            "profit_units": 0.0,
            "roi": None,
        }

    hits = [
        row[f"{prefix}_hit"]
        for row in rows
    ]

    odds = [
        row[f"{prefix}_odds"]
        for row in rows
    ]

    profits = [
        row[f"{prefix}_profit"]
        for row in rows
    ]

    total_profit = float(
        sum(profits)
    )

    return {
        "n": len(rows),
        "accuracy": float(
            np.mean(hits)
        ),
        "average_odds": float(
            np.mean(odds)
        ),
        "profit_units": (
            total_profit
        ),
        "roi": float(
            total_profit
            / len(rows)
        ),
    }


def shield_subset_stats(rows):
    shieldable = [
        row
        for row in rows
        if row["shield_available"]
    ]

    if not shieldable:
        return {
            "n": 0,
            "original_accuracy": None,
            "shield_accuracy": None,
            "original_average_odds": None,
            "shield_average_odds": None,
            "original_roi": None,
            "shield_roi": None,
            "draw_losses": 0,
            "rescued_draws": 0,
            "rescue_rate": None,
            "average_odds_cost": None,
        }

    original_profit = sum(
        row["original_profit"]
        for row in shieldable
    )

    shield_profit = sum(
        row["shield_profit"]
        for row in shieldable
    )

    draw_losses = sum(
        row["draw_loss"]
        for row in shieldable
    )

    rescued = sum(
        row["rescued_draw"]
        for row in shieldable
    )

    return {
        "n": len(
            shieldable
        ),
        "original_accuracy": float(
            np.mean(
                [
                    row["original_hit"]
                    for row in shieldable
                ]
            )
        ),
        "shield_accuracy": float(
            np.mean(
                [
                    row["shield_hit"]
                    for row in shieldable
                ]
            )
        ),
        "original_average_odds": float(
            np.mean(
                [
                    row["original_odds"]
                    for row in shieldable
                ]
            )
        ),
        "shield_average_odds": float(
            np.mean(
                [
                    row["shield_odds"]
                    for row in shieldable
                ]
            )
        ),
        "original_roi": float(
            original_profit
            / len(shieldable)
        ),
        "shield_roi": float(
            shield_profit
            / len(shieldable)
        ),
        "draw_losses": (
            draw_losses
        ),
        "rescued_draws": (
            rescued
        ),
        "rescue_rate": (
            float(
                rescued
                / draw_losses
            )
            if draw_losses
            else None
        ),
        "average_odds_cost": float(
            np.mean(
                [
                    row["original_odds"]
                    - row["shield_odds"]
                    for row in shieldable
                ]
            )
        ),
    }


def top_k_by_day(rows, k):
    by_day = defaultdict(list)

    for row in rows:
        by_day[
            row["local_date"]
        ].append(row)

    picks = []

    for day in sorted(by_day):
        ranked = sorted(
            by_day[day],
            key=lambda row: (
                -row[
                    "m10r_probability"
                ],
                -row[
                    "original_ev"
                ],
                row[
                    "match_id"
                ],
            ),
        )

        picks.extend(
            ranked[:k]
        )

    return picks


def report_text(report):
    lines = [
        "MAGICSCORE M16 DRAW SHIELD AUDIT v1",
        "RETROSPECTIVE / NO TRAINING",
        "",
        "HYPOTHESIS",
        "H -> 1X, A -> X2 when real Double Chance median odds >= 1.40.",
        "Draw picks remain unchanged.",
        "",
        "HARD ODDS POLICY",
        "1.40 <= Double Chance median odds < 2.50",
        "",
        "SOURCE",
        f"M10/M12: {report['source']['m10_path']}",
        f"SHA256: {report['source']['m10_sha256']}",
        f"Schema: {report['source']['schema']}",
        f"DC inventory: {report['source']['inventory_path']}",
        "",
        "COUNTS",
        (
            f"Input PRIMARY candidates: "
            f"{report['counts']['primary_candidate_rows']}"
        ),
        (
            f"M10 top-one matches: "
            f"{report['counts']['top_one_matches']}"
        ),
        (
            f"Settled top-one matches: "
            f"{report['counts']['settled_top_one_matches']}"
        ),
        (
            f"H picks: {report['counts']['H']} | "
            f"D picks: {report['counts']['D']} | "
            f"A picks: {report['counts']['A']}"
        ),
        (
            f"Shield available: "
            f"{report['counts']['shield_available']}"
        ),
        "",
        "DRAW RESCUE",
        (
            f"Original H/A losses caused by DRAW: "
            f"{report['draw_rescue']['all_draw_losses']}"
        ),
        (
            f"Those with DC >=1.40: "
            f"{report['draw_rescue']['shieldable_draw_losses']}"
        ),
        (
            f"Rescued by 1X/X2: "
            f"{report['draw_rescue']['rescued_draws']}"
        ),
        (
            f"Rescue rate among all draw losses: "
            f"{report['draw_rescue']['rescue_rate_all']}"
        ),
        (
            f"Rescue rate among shieldable draw losses: "
            f"{report['draw_rescue']['rescue_rate_shieldable']}"
        ),
        "",
        "ALL TOP-ONE — ORIGINAL vs HYBRID",
    ]

    for name in (
        "ORIGINAL",
        "HYBRID",
    ):
        item = report[
            "overall"
        ][name]

        lines.append(
            f"{name:<10} "
            f"N={item['n']} "
            f"ACC={item['accuracy']} "
            f"ODDS={item['average_odds']} "
            f"PROFIT={item['profit_units']:.2f} "
            f"ROI={item['roi']}"
        )

    s = report[
        "shield_only_subset"
    ]

    lines += [
        "",
        "SHIELDABLE H/A SUBSET — SAME MATCHES",
        (
            f"N={s['n']} "
            f"original_ACC={s['original_accuracy']} "
            f"shield_ACC={s['shield_accuracy']}"
        ),
        (
            f"original_odds={s['original_average_odds']} "
            f"shield_odds={s['shield_average_odds']} "
            f"avg_odds_cost={s['average_odds_cost']}"
        ),
        (
            f"original_ROI={s['original_roi']} "
            f"shield_ROI={s['shield_roi']}"
        ),
        (
            f"draw_losses={s['draw_losses']} "
            f"rescued={s['rescued_draws']} "
            f"rescue_rate={s['rescue_rate']}"
        ),
        "",
        "DAILY TOP-K — M10 SELECTION, THEN OPTIONAL DRAW SHIELD",
    ]

    for k, item in report[
        "top_k"
    ].items():
        lines += [
            f"TOP{k}",
            (
                f"  ORIGINAL N={item['original']['n']} "
                f"ACC={item['original']['accuracy']} "
                f"ODDS={item['original']['average_odds']} "
                f"ROI={item['original']['roi']}"
            ),
            (
                f"  HYBRID   N={item['hybrid']['n']} "
                f"ACC={item['hybrid']['accuracy']} "
                f"ODDS={item['hybrid']['average_odds']} "
                f"ROI={item['hybrid']['roi']}"
            ),
            (
                f"  SHIELDABLE={item['shield_available']} "
                f"DRAW_LOSSES={item['draw_losses']} "
                f"RESCUED={item['rescued_draws']}"
            ),
        ]

    lines += [
        "",
        "BY ORIGINAL PICK",
    ]

    for outcome in (
        "H",
        "D",
        "A",
    ):
        item = report[
            "by_original_outcome"
        ][outcome]

        lines.append(
            f"{outcome}: {item}"
        )

    return "\n".join(
        lines
    ) + "\n"


class Command(BaseCommand):
    help = (
        "Audit whether Double Chance >=1.40 could rescue "
        "M10/M12 1X2 losses caused by draws."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--source",
            default=None,
        )

        parser.add_argument(
            "--inventory",
            default=str(
                DEFAULT_INVENTORY
            ),
        )

        parser.add_argument(
            "--output-dir",
            default=str(
                DEFAULT_OUTPUT
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        if options[
            "source"
        ]:
            source = (
                Path(
                    options[
                        "source"
                    ]
                )
                .expanduser()
                .resolve()
            )

            sample = []

            for index, row in enumerate(
                read_gzip_jsonl(
                    source
                )
            ):
                sample.append(row)

                if index >= 199:
                    break

            schema = detect_schema(
                sample
            )

            if schema is None:
                raise CommandError(
                    "Specified source does not contain required M10 fields."
                )

            discovered = []

        else:
            (
                source,
                schema,
                discovered,
            ) = discover_source()

            source = (
                source
                .expanduser()
                .resolve()
            )

        inventory_path = (
            Path(
                options[
                    "inventory"
                ]
            )
            .expanduser()
            .resolve()
        )

        if not inventory_path.is_file():
            raise CommandError(
                f"Missing inventory: {inventory_path}"
            )

        # --------------------------------
        # Load M10 candidate universe.
        # --------------------------------
        raw = list(
            read_gzip_jsonl(
                source
            )
        )

        probability_key = schema[
            "probability"
        ]
        outcome_key = schema[
            "outcome"
        ]
        odds_key = schema[
            "odds"
        ]
        kickoff_key = schema[
            "kickoff"
        ]

        candidates = []

        quality = Counter()

        for row in raw:
            try:
                kickoff = datetime.fromisoformat(
                    str(
                        row[
                            kickoff_key
                        ]
                    )
                )

                odds = float(
                    row[
                        odds_key
                    ]
                )

                probability = float(
                    row[
                        probability_key
                    ]
                )

                match_id = int(
                    row[
                        "match_id"
                    ]
                )

            except (
                KeyError,
                TypeError,
                ValueError,
            ):
                quality[
                    "invalid_candidate"
                ] += 1
                continue

            if kickoff < CUTOFF:
                continue

            if (
                "mode" in row
                and str(
                    row["mode"]
                ).upper()
                != "CLOSE"
            ):
                continue

            if (
                "rich_available"
                in row
                and row[
                    "rich_available"
                ] is not True
            ):
                continue

            if not (
                MIN_ODDS
                <= odds
                < MAX_ODDS
            ):
                continue

            outcome = normalize_outcome(
                row[
                    outcome_key
                ]
            )

            if outcome is None:
                quality[
                    "unknown_outcome"
                ] += 1
                continue

            candidates.append({
                "match_id": match_id,
                "kickoff": kickoff,
                "local_date": (
                    kickoff
                    .astimezone(KYIV)
                    .date()
                    .isoformat()
                ),
                "outcome": outcome,
                "original_odds": odds,
                "m10r_probability": probability,
                "original_ev": (
                    probability
                    * odds
                    - 1.0
                ),
            })

        if not candidates:
            raise CommandError(
                "No PRIMARY M10 candidates after filters."
            )

        # --------------------------------
        # M12-style one top candidate/match.
        # --------------------------------
        by_match = defaultdict(list)

        for row in candidates:
            by_match[
                row["match_id"]
            ].append(row)

        top_one = []

        outcome_order = {
            "H": 0,
            "D": 1,
            "A": 2,
        }

        for match_id in sorted(
            by_match
        ):
            ranked = sorted(
                by_match[
                    match_id
                ],
                key=lambda row: (
                    -row[
                        "m10r_probability"
                    ],
                    -row[
                        "original_ev"
                    ],
                    outcome_order[
                        row["outcome"]
                    ],
                ),
            )

            top_one.append(
                ranked[0]
            )

        # --------------------------------
        # Final results.
        # --------------------------------
        ids = {
            row["match_id"]
            for row in top_one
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

        # --------------------------------
        # Real Double Chance prices.
        # --------------------------------
        dc = {}

        for row in read_gzip_jsonl(
            inventory_path
        ):
            if (
                row.get(
                    "pre_match_valid"
                )
                is not True
            ):
                continue

            if str(
                row.get(
                    "market_family",
                    ""
                )
            ).upper() != "DOUBLE_CHANCE":
                continue

            outcome = str(
                row.get(
                    "outcome",
                    ""
                )
            ).upper()

            if outcome not in (
                "1X",
                "X2",
            ):
                continue

            try:
                odds = float(
                    row[
                        "median_odds"
                    ]
                )

                match_id = int(
                    row[
                        "match_id"
                    ]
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

            previous = dc.get(
                key
            )

            if (
                previous is None
                or int(
                    row.get(
                        "bookmaker_count",
                        0,
                    )
                    or 0
                )
                > int(
                    previous.get(
                        "bookmaker_count",
                        0,
                    )
                    or 0
                )
            ):
                dc[key] = row

        # --------------------------------
        # Build paired audit.
        # --------------------------------
        audit_rows = []

        for row in top_one:
            match = matches.get(
                row[
                    "match_id"
                ]
            )

            if match is None:
                quality[
                    "missing_final_result"
                ] += 1
                continue

            actual = actual_result(
                int(
                    match[
                        "home_score"
                    ]
                ),
                int(
                    match[
                        "away_score"
                    ]
                ),
            )

            original_hit = int(
                actual
                == row[
                    "outcome"
                ]
            )

            item = dict(
                row
            )

            item.update({
                "actual": actual,
                "home_goals": int(
                    match[
                        "home_score"
                    ]
                ),
                "away_goals": int(
                    match[
                        "away_score"
                    ]
                ),
                "original_hit": (
                    original_hit
                ),
                "original_profit": profit(
                    original_hit,
                    row[
                        "original_odds"
                    ],
                ),
            })

            wanted_shield = shield_outcome(
                row[
                    "outcome"
                ]
            )

            shield_row = (
                dc.get(
                    (
                        row[
                            "match_id"
                        ],
                        wanted_shield,
                    )
                )
                if wanted_shield
                else None
            )

            shield_available = (
                shield_row
                is not None
            )

            item[
                "shield_outcome"
            ] = (
                wanted_shield
            )

            item[
                "shield_available"
            ] = (
                shield_available
            )

            item[
                "draw_loss"
            ] = int(
                row[
                    "outcome"
                ]
                in (
                    "H",
                    "A",
                )
                and actual == "D"
            )

            if shield_available:
                shield_odds = float(
                    shield_row[
                        "median_odds"
                    ]
                )

                sh_hit = shield_hit(
                    actual,
                    wanted_shield,
                )

                item.update({
                    "shield_odds": (
                        shield_odds
                    ),
                    "shield_hit": (
                        sh_hit
                    ),
                    "shield_profit": profit(
                        sh_hit,
                        shield_odds,
                    ),
                    "rescued_draw": int(
                        item[
                            "draw_loss"
                        ]
                        and sh_hit
                    ),
                })

                # Hybrid = use DC whenever eligible.
                item[
                    "hybrid_outcome"
                ] = (
                    wanted_shield
                )
                item[
                    "hybrid_odds"
                ] = (
                    shield_odds
                )
                item[
                    "hybrid_hit"
                ] = (
                    sh_hit
                )
                item[
                    "hybrid_profit"
                ] = profit(
                    sh_hit,
                    shield_odds,
                )

            else:
                item.update({
                    "shield_odds": None,
                    "shield_hit": None,
                    "shield_profit": None,
                    "rescued_draw": 0,

                    "hybrid_outcome": (
                        row[
                            "outcome"
                        ]
                    ),
                    "hybrid_odds": (
                        row[
                            "original_odds"
                        ]
                    ),
                    "hybrid_hit": (
                        original_hit
                    ),
                    "hybrid_profit": (
                        item[
                            "original_profit"
                        ]
                    ),
                })

            audit_rows.append(
                item
            )

        if not audit_rows:
            raise CommandError(
                "No settled M16 audit rows."
            )

        # --------------------------------
        # Summary.
        # --------------------------------
        original_stats = stats(
            audit_rows,
            "original",
        )

        hybrid_stats = stats(
            audit_rows,
            "hybrid",
        )

        draw_losses = [
            row
            for row in audit_rows
            if row[
                "draw_loss"
            ]
        ]

        shieldable_draw_losses = [
            row
            for row in draw_losses
            if row[
                "shield_available"
            ]
        ]

        rescued = [
            row
            for row
            in shieldable_draw_losses
            if row[
                "rescued_draw"
            ]
        ]

        top_k = {}

        for k in K_VALUES:
            picks = top_k_by_day(
                audit_rows,
                k,
            )

            top_k[
                str(k)
            ] = {
                "original": stats(
                    picks,
                    "original",
                ),
                "hybrid": stats(
                    picks,
                    "hybrid",
                ),
                "shield_available": sum(
                    row[
                        "shield_available"
                    ]
                    for row in picks
                ),
                "draw_losses": sum(
                    row[
                        "draw_loss"
                    ]
                    for row in picks
                ),
                "rescued_draws": sum(
                    row[
                        "rescued_draw"
                    ]
                    for row in picks
                ),
            }

        by_original_outcome = {}

        for outcome in (
            "H",
            "D",
            "A",
        ):
            group = [
                row
                for row in audit_rows
                if row[
                    "outcome"
                ]
                == outcome
            ]

            by_original_outcome[
                outcome
            ] = {
                "n": len(
                    group
                ),
                "accuracy": (
                    float(
                        np.mean(
                            [
                                row[
                                    "original_hit"
                                ]
                                for row in group
                            ]
                        )
                    )
                    if group
                    else None
                ),
                "draw_losses": sum(
                    row[
                        "draw_loss"
                    ]
                    for row in group
                ),
                "shield_available": sum(
                    row[
                        "shield_available"
                    ]
                    for row in group
                ),
                "rescued_draws": sum(
                    row[
                        "rescued_draw"
                    ]
                    for row in group
                ),
            }

        report = {
            "experiment": (
                "draw_shield_m16_v1"
            ),
            "warning": (
                "RETROSPECTIVE AUDIT / NO TRAINING / "
                "NOT FRESH VALIDATION"
            ),
            "hard_minimum_dc_odds": (
                MIN_ODDS
            ),
            "source": {
                "m10_path": (
                    str(
                        source
                    )
                ),
                "m10_sha256": (
                    sha256(
                        source
                    )
                ),
                "schema": (
                    schema
                ),
                "inventory_path": (
                    str(
                        inventory_path
                    )
                ),
                "inventory_sha256": (
                    sha256(
                        inventory_path
                    )
                ),
                "auto_discovery_candidates": [
                    {
                        "score": score,
                        "path": str(path),
                        "schema": item_schema,
                        "sample_rows": n,
                    }
                    for (
                        score,
                        path,
                        item_schema,
                        n,
                    )
                    in discovered
                ],
            },
            "counts": {
                "primary_candidate_rows": (
                    len(
                        candidates
                    )
                ),
                "top_one_matches": (
                    len(
                        top_one
                    )
                ),
                "settled_top_one_matches": (
                    len(
                        audit_rows
                    )
                ),
                "H": sum(
                    row[
                        "outcome"
                    ]
                    == "H"
                    for row in audit_rows
                ),
                "D": sum(
                    row[
                        "outcome"
                    ]
                    == "D"
                    for row in audit_rows
                ),
                "A": sum(
                    row[
                        "outcome"
                    ]
                    == "A"
                    for row in audit_rows
                ),
                "shield_available": sum(
                    row[
                        "shield_available"
                    ]
                    for row in audit_rows
                ),
            },
            "draw_rescue": {
                "all_draw_losses": (
                    len(
                        draw_losses
                    )
                ),
                "shieldable_draw_losses": (
                    len(
                        shieldable_draw_losses
                    )
                ),
                "rescued_draws": (
                    len(
                        rescued
                    )
                ),
                "rescue_rate_all": (
                    len(
                        rescued
                    )
                    / len(
                        draw_losses
                    )
                    if draw_losses
                    else None
                ),
                "rescue_rate_shieldable": (
                    len(
                        rescued
                    )
                    / len(
                        shieldable_draw_losses
                    )
                    if shieldable_draw_losses
                    else None
                ),
            },
            "overall": {
                "ORIGINAL": (
                    original_stats
                ),
                "HYBRID": (
                    hybrid_stats
                ),
            },
            "shield_only_subset": (
                shield_subset_stats(
                    audit_rows
                )
            ),
            "top_k": (
                top_k
            ),
            "by_original_outcome": (
                by_original_outcome
            ),
            "data_quality": dict(
                quality
            ),
        }

        output = (
            Path(
                options[
                    "output_dir"
                ]
            )
            .expanduser()
            .resolve()
        )

        output.mkdir(
            parents=True,
            exist_ok=True,
        )

        with gzip.open(
            output
            / "m16_draw_shield_rows.jsonl.gz",
            "wt",
            encoding="utf-8",
        ) as stream:
            for row in audit_rows:
                stream.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                        default=str,
                    )
                    + "\n"
                )

        (
            output
            / "m16_draw_shield_report.json"
        ).write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        text = report_text(
            report
        )

        (
            output
            / "m16_draw_shield_report.txt"
        ).write_text(
            text,
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
