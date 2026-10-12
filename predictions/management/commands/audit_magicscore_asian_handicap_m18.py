"""Leakage-safe real-market audit for Magicscore M18 Asian Handicap."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path
import gzip
import hashlib
import json
import math
from statistics import mean

import numpy as np

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.asian_handicap_m18 import (
    SETTLEMENT_STATES,
    evaluate_asian_handicap,
    settle_asian_handicap,
)
from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)
from predictions.services.model_arena.models.context_features import (
    ContextFeatureState,
)
from predictions.services.model_arena.models.poisson_context import (
    FEATURE_NAMES,
    predict_lambdas,
)
from predictions.services.model_arena.prospective_v2 import (
    load_verified_model,
)


ROOT = Path(
    "artifacts/model_arena/asian_handicap_m18_v1"
)

INVENTORY = Path(
    "artifacts/model_arena/market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

M2B_MODEL = Path(
    "artifacts/model_arena/v1/models/"
    "m2b_poisson_context/models.joblib"
)

M2B_MANIFEST = Path(
    "artifacts/model_arena/v1/models/"
    "m2b_poisson_context/manifest.json"
)

TARGET_ABS_LINES = {
    0.0,
    0.25,
    0.50,
    0.75,
}

PRIMARY_MIN = 1.40
PRIMARY_MAX = 2.50

EV_BUCKETS = (
    ("EV_LT_M10", float("-inf"), -0.10),
    ("EV_M10_M05", -0.10, -0.05),
    ("EV_M05_0", -0.05, 0.00),
    ("EV_0_02", 0.00, 0.02),
    ("EV_02_05", 0.02, 0.05),
    ("EV_05_10", 0.05, 0.10),
    ("EV_10_PLUS", 0.10, float("inf")),
)

POLICIES = (
    ("BEST_ALL", None),
    ("EV00", 0.00),
    ("EV02", 0.02),
    ("EV05", 0.05),
    ("EV10", 0.10),
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def load_inventory() -> list[dict]:
    if not INVENTORY.exists():
        raise CommandError(
            f"Missing inventory: {INVENTORY}"
        )

    rows = []
    seen = set()

    with gzip.open(
        INVENTORY,
        "rt",
        encoding="utf-8",
    ) as stream:
        for raw in stream:
            row = json.loads(raw)

            if (
                row.get("market_family")
                != "ASIAN_HANDICAP"
            ):
                continue

            if not row.get(
                "pre_match_valid",
                False,
            ):
                continue

            try:
                line = float(
                    row["line"]
                )
                odds = float(
                    row["median_odds"]
                )
            except (
                TypeError,
                ValueError,
                KeyError,
            ):
                continue

            if (
                round(abs(line), 2)
                not in TARGET_ABS_LINES
            ):
                continue

            if not (
                PRIMARY_MIN
                <= odds
                < PRIMARY_MAX
            ):
                continue

            side = str(
                row.get("outcome")
            ).upper()

            if side not in {
                "HOME",
                "AWAY",
            }:
                continue

            identity = (
                int(row["match_id"]),
                round(line, 2),
                side,
            )

            if identity in seen:
                raise CommandError(
                    "Duplicate normalized AH "
                    f"candidate: {identity}"
                )

            seen.add(
                identity
            )

            rows.append(
                {
                    **row,
                    "match_id": int(
                        row["match_id"]
                    ),
                    "line": line,
                    "median_odds": odds,
                    "bookmaker_count": int(
                        row["bookmaker_count"]
                    ),
                    "outcome": side,
                }
            )

    rows.sort(
        key=lambda row: (
            row["match_id"],
            row["line"],
            row["outcome"],
        )
    )

    return rows


def chronological_m2b_replay(
    *,
    target_match_ids: set[int],
    max_target_kickoff,
    model,
):
    """Replay FP3 chronology with strict same-kickoff safety."""

    # build_post_holdout_targets() reconstructs the complete
    # chronological Arena-style history from HISTORY_START through
    # ``as_of``.  Its upper bound is exclusive, so advance by one
    # microsecond to include every finished match at max_target_kickoff.
    from datetime import timedelta

    as_of = (
        max_target_kickoff
        + timedelta(
            microseconds=1
        )
    )

    targets = sorted(
        build_post_holdout_targets(
            as_of
        ),
        key=lambda target: (
            target.kickoff,
            target.match_id,
        ),
    )

    state = ContextFeatureState()

    feature_match_ids = []
    feature_rows = []
    result_by_match = {}

    replayed_targets = 0
    kickoff_groups = 0
    target_kickoff_groups = 0

    for kickoff, iterator in groupby(
        targets,
        key=lambda target: target.kickoff,
    ):
        group = list(
            iterator
        )

        kickoff_groups += 1

        selected = [
            target
            for target in group
            if int(target.match_id)
            in target_match_ids
        ]

        if selected:
            target_kickoff_groups += 1

            # CRITICAL:
            # Build every target at this kickoff BEFORE
            # applying any result from this kickoff.
            for target in selected:
                features = np.asarray(
                    state.build(
                        target
                    ),
                    dtype=float,
                )

                if features.shape != (
                    len(FEATURE_NAMES),
                ):
                    raise CommandError(
                        "Unexpected FP3 feature width "
                        f"for match {target.match_id}: "
                        f"{features.shape}"
                    )

                # FP3 intentionally uses NaN for unavailable
                # historical/context values (for example cold-start
                # teams or missing previous-match information).
                # HistGradientBoostingRegressor supports NaN natively.
                # Only +/- infinity is invalid here.
                if np.any(
                    np.isinf(features)
                ):
                    raise CommandError(
                        "Infinite FP3 feature for "
                        f"match {target.match_id}"
                    )

                match_id = int(
                    target.match_id
                )

                feature_match_ids.append(
                    match_id
                )

                feature_rows.append(
                    features
                )

                result_by_match[
                    match_id
                ] = {
                    "kickoff": (
                        target.kickoff
                    ),
                    "home_goals": int(
                        target.home_score
                    ),
                    "away_goals": int(
                        target.away_score
                    ),
                }

        # Same-kickoff safety:
        # update only after all features above were frozen.
        for target in group:
            state.update(
                target
            )
            replayed_targets += 1

    if not feature_rows:
        raise CommandError(
            "No M18 matches were found in Arena targets"
        )

    matrix = np.asarray(
        feature_rows,
        dtype=float,
    )

    lambda_home, lambda_away = (
        predict_lambdas(
            model,
            matrix,
        )
    )

    lambda_by_match = {}

    for index, match_id in enumerate(
        feature_match_ids
    ):
        lh = float(
            lambda_home[index]
        )
        la = float(
            lambda_away[index]
        )

        if (
            not math.isfinite(lh)
            or not math.isfinite(la)
            or lh < 0.0
            or la < 0.0
        ):
            raise CommandError(
                f"Invalid M2b lambdas: {match_id}"
            )

        lambda_by_match[
            match_id
        ] = (
            lh,
            la,
        )

    return {
        "lambda_by_match": lambda_by_match,
        "result_by_match": result_by_match,
        "replayed_targets": replayed_targets,
        "kickoff_groups": kickoff_groups,
        "target_kickoff_groups": (
            target_kickoff_groups
        ),
    }


def evaluate_rows(
    inventory: list[dict],
    replay: dict,
) -> tuple[list[dict], Counter]:
    output = []
    reasons = Counter()

    lambdas = replay[
        "lambda_by_match"
    ]
    results = replay[
        "result_by_match"
    ]

    for source in inventory:
        match_id = int(
            source["match_id"]
        )

        if match_id not in lambdas:
            reasons[
                "missing_time_safe_m2b"
            ] += 1
            continue

        if match_id not in results:
            reasons[
                "missing_finished_result"
            ] += 1
            continue

        lh, la = lambdas[
            match_id
        ]

        result = results[
            match_id
        ]

        side = source[
            "outcome"
        ]
        provider_line = float(
            source["line"]
        )
        odds = float(
            source["median_odds"]
        )

        valuation = (
            evaluate_asian_handicap(
                lambda_home=lh,
                lambda_away=la,
                side=side,
                provider_line=provider_line,
                decimal_odds=odds,
            )
        )

        actual = (
            settle_asian_handicap(
                side=side,
                provider_line=provider_line,
                home_goals=result[
                    "home_goals"
                ],
                away_goals=result[
                    "away_goals"
                ],
                decimal_odds=odds,
            )
        )

        output.append(
            {
                "match_id": match_id,
                "kickoff": (
                    result[
                        "kickoff"
                    ].isoformat()
                ),
                "local_date": source[
                    "local_date"
                ],
                "side": side,
                "provider_line": (
                    provider_line
                ),
                "effective_line": (
                    valuation
                    .effective_handicap
                ),
                "median_odds": odds,
                "best_odds": float(
                    source["best_odds"]
                ),
                "bookmaker_count": int(
                    source[
                        "bookmaker_count"
                    ]
                ),
                "m2b_lambda_home": lh,
                "m2b_lambda_away": la,
                "p_win": valuation.p_win,
                "p_half_win": (
                    valuation.p_half_win
                ),
                "p_push": (
                    valuation.p_push
                ),
                "p_half_loss": (
                    valuation.p_half_loss
                ),
                "p_loss": (
                    valuation.p_loss
                ),
                "fair_odds": (
                    valuation.fair_odds
                ),
                "predicted_ev": (
                    valuation
                    .expected_profit_units
                ),
                "home_goals": result[
                    "home_goals"
                ],
                "away_goals": result[
                    "away_goals"
                ],
                "actual_result": (
                    actual.result
                ),
                "actual_profit_units": (
                    actual.profit_units
                ),
            }
        )

    output.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
            row["provider_line"],
            row["side"],
        )
    )

    return output, reasons


def summary(
    rows: list[dict],
) -> dict:
    if not rows:
        return {
            "n": 0,
            "matches": 0,
            "days": 0,
            "avg_predicted_ev": None,
            "actual_roi": None,
            "ev_calibration_gap": None,
            "avg_odds": None,
            "states": {
                state: 0
                for state
                in SETTLEMENT_STATES
            },
        }

    predicted = mean(
        float(row["predicted_ev"])
        for row in rows
    )

    actual = mean(
        float(
            row[
                "actual_profit_units"
            ]
        )
        for row in rows
    )

    counts = Counter(
        row["actual_result"]
        for row in rows
    )

    return {
        "n": len(rows),
        "matches": len(
            {
                int(row["match_id"])
                for row in rows
            }
        ),
        "days": len(
            {
                row["local_date"]
                for row in rows
            }
        ),
        "avg_predicted_ev": predicted,
        "actual_roi": actual,
        "ev_calibration_gap": (
            actual - predicted
        ),
        "avg_odds": mean(
            float(row["median_odds"])
            for row in rows
        ),
        "states": {
            state: counts[
                state
            ]
            for state in SETTLEMENT_STATES
        },
    }


def ev_bucket(
    value: float,
) -> str:
    value = float(
        value
    )

    for name, lower, upper in EV_BUCKETS:
        if (
            lower
            <= value
            < upper
        ):
            return name

    raise RuntimeError(
        f"Unbucketed EV {value}"
    )


def best_per_match(
    rows: list[dict],
) -> list[dict]:
    grouped = defaultdict(
        list
    )

    for row in rows:
        grouped[
            int(row["match_id"])
        ].append(
            row
        )

    selected = []

    for match_id in sorted(
        grouped
    ):
        candidates = grouped[
            match_id
        ]

        candidates.sort(
            key=lambda row: (
                -float(
                    row[
                        "predicted_ev"
                    ]
                ),
                -int(
                    row[
                        "bookmaker_count"
                    ]
                ),
                abs(
                    float(
                        row[
                            "effective_line"
                        ]
                    )
                ),
                str(
                    row["side"]
                ),
                float(
                    row[
                        "provider_line"
                    ]
                ),
            )
        )

        selected.append(
            candidates[0]
        )

    selected.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
        )
    )

    return selected


def bookmaker_depth(
    count: int,
) -> str:
    if count == 1:
        return "1"
    if count == 2:
        return "2"
    if count <= 4:
        return "3-4"
    return "5+"


def format_pct(
    value,
) -> str:
    if value is None:
        return "n/a"

    return (
        f"{100.0 * value:+.2f}%"
    )


def render_table(
    title: str,
    items: list[
        tuple[str, dict]
    ],
) -> list[str]:
    lines = [
        "",
        title,
        (
            f"{'GROUP':<16} "
            f"{'N':>7} "
            f"{'MATCH':>7} "
            f"{'PRED_EV':>10} "
            f"{'ROI':>10} "
            f"{'GAP':>10} "
            f"{'ODDS':>7} "
            f"{'W':>6} "
            f"{'HW':>6} "
            f"{'P':>6} "
            f"{'HL':>6} "
            f"{'L':>6}"
        ),
        "-" * 112,
    ]

    for name, item in items:
        states = item[
            "states"
        ]

        lines.append(
            f"{name:<16} "
            f"{item['n']:>7d} "
            f"{item['matches']:>7d} "
            f"{format_pct(item['avg_predicted_ev']):>10} "
            f"{format_pct(item['actual_roi']):>10} "
            f"{format_pct(item['ev_calibration_gap']):>10} "
            f"{item['avg_odds'] if item['avg_odds'] is not None else 0:>7.3f} "
            f"{states['WIN']:>6d} "
            f"{states['HALF_WIN']:>6d} "
            f"{states['PUSH']:>6d} "
            f"{states['HALF_LOSS']:>6d} "
            f"{states['LOSS']:>6d}"
        )

    return lines


class Command(BaseCommand):
    help = (
        "Leakage-safe real-market audit for "
        "Magicscore M18 Asian Handicap."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        if not M2B_MODEL.exists():
            raise CommandError(
                f"Missing M2b model: {M2B_MODEL}"
            )

        inventory = (
            load_inventory()
        )

        if not inventory:
            raise CommandError(
                "No PRIMARY Asian Handicap candidates"
            )

        self.stdout.write(
            "Loading verified frozen M2b..."
        )

        model = load_verified_model(
            M2B_MODEL,
            M2B_MANIFEST,
        )

        target_ids = {
            int(row["match_id"])
            for row in inventory
        }

        # Inventory contains future matches as well.
        # The normalized inventory also contains future matches.
        # Restrict evaluation to canonical finished matches with scores;
        # chronological FP3 replay itself uses the complete
        # post-holdout target history through the final settled kickoff.
        from football.models import Match

        finished_info = list(
            Match.objects.filter(
                id__in=target_ids,
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            ).values_list(
                "id",
                "start_timestamp",
            )
        )

        if not finished_info:
            raise CommandError(
                "No finished M18 matches"
            )

        finished_ids = {
            int(match_id)
            for match_id, _kickoff
            in finished_info
        }

        max_kickoff = max(
            kickoff
            for _match_id, kickoff
            in finished_info
        )

        self.stdout.write(
            "Replaying FP3 chronology "
            "with same-kickoff safety..."
        )

        replay = (
            chronological_m2b_replay(
                target_match_ids=finished_ids,
                max_target_kickoff=max_kickoff,
                model=model,
            )
        )

        self.stdout.write(
            "Valuing real AH quotes..."
        )

        settled_inventory = [
            row
            for row in inventory
            if int(row["match_id"])
            in finished_ids
        ]

        rows, reasons = (
            evaluate_rows(
                settled_inventory,
                replay,
            )
        )

        if not rows:
            raise CommandError(
                "No M18 evaluated rows"
            )

        # ----------------------------------------------------------
        # ALL QUOTES: EV monotonicity / calibration diagnostic
        # ----------------------------------------------------------

        by_ev = defaultdict(
            list
        )

        for row in rows:
            by_ev[
                ev_bucket(
                    row[
                        "predicted_ev"
                    ]
                )
            ].append(
                row
            )

        ev_items = [
            (
                name,
                summary(
                    by_ev.get(
                        name,
                        [],
                    )
                ),
            )
            for name, _low, _high
            in EV_BUCKETS
        ]

        # ----------------------------------------------------------
        # ONE DECISION PER MATCH
        # ----------------------------------------------------------

        best = best_per_match(
            rows
        )

        policy_items = []

        for policy, floor in POLICIES:
            if floor is None:
                selected = best
            else:
                selected = [
                    row
                    for row in best
                    if float(
                        row[
                            "predicted_ev"
                        ]
                    )
                    >= floor
                ]

            policy_items.append(
                (
                    policy,
                    summary(
                        selected
                    ),
                )
            )

        # ----------------------------------------------------------
        # Effective handicap line
        # ----------------------------------------------------------

        by_line = defaultdict(
            list
        )

        for row in rows:
            by_line[
                round(
                    float(
                        row[
                            "effective_line"
                        ]
                    ),
                    2,
                )
            ].append(
                row
            )

        line_items = [
            (
                f"{line:+.2f}",
                summary(
                    by_line[line]
                ),
            )
            for line in sorted(
                by_line
            )
        ]

        # ----------------------------------------------------------
        # Bookmaker depth
        # ----------------------------------------------------------

        by_books = defaultdict(
            list
        )

        for row in rows:
            by_books[
                bookmaker_depth(
                    int(
                        row[
                            "bookmaker_count"
                        ]
                    )
                )
            ].append(
                row
            )

        books_items = [
            (
                bucket,
                summary(
                    by_books.get(
                        bucket,
                        [],
                    )
                ),
            )
            for bucket in (
                "1",
                "2",
                "3-4",
                "5+",
            )
        ]

        # ----------------------------------------------------------
        # Artifacts
        # ----------------------------------------------------------

        ROOT.mkdir(
            parents=True,
            exist_ok=True,
        )

        evaluated_path = (
            ROOT
            / "evaluated_candidates.jsonl.gz"
        )

        with gzip.open(
            evaluated_path,
            "wt",
            encoding="utf-8",
        ) as stream:
            for row in rows:
                stream.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                        separators=(
                            ",",
                            ":",
                        ),
                        allow_nan=False,
                    )
                    + "\n"
                )

        payload = {
            "experiment": (
                "asian_handicap_m18_real_market_audit_v1"
            ),
            "research_only": True,
            "prospective_freeze": False,
            "provider_line_semantics": (
                "API-Football bet id=4 line is HOME-axis; "
                "AWAY effective handicap = -provider_line"
            ),
            "odds_universe": (
                "1.40 <= median_odds < 2.50"
            ),
            "provider_abs_lines": sorted(
                TARGET_ABS_LINES
            ),
            "model": {
                "name": (
                    "M2b Poisson Context"
                ),
                "path": str(
                    M2B_MODEL
                ),
                "sha256": sha256(
                    M2B_MODEL
                ),
                "training_period": (
                    "2023-01-01 through 2024-12-31"
                ),
                "bookmaker_data_used": False,
            },
            "replay": {
                "same_kickoff_safe": True,
                "feature_policy": (
                    "build entire kickoff group before "
                    "updating any result at that kickoff"
                ),
                "replayed_targets": replay[
                    "replayed_targets"
                ],
                "kickoff_groups": replay[
                    "kickoff_groups"
                ],
                "target_kickoff_groups": replay[
                    "target_kickoff_groups"
                ],
                "time_safe_matches": len(
                    replay[
                        "lambda_by_match"
                    ]
                ),
            },
            "counts": {
                "inventory_primary_rows": len(
                    inventory
                ),
                "finished_primary_rows": len(
                    settled_inventory
                ),
                "evaluated_rows": len(
                    rows
                ),
                "evaluated_matches": len(
                    {
                        row["match_id"]
                        for row in rows
                    }
                ),
                "best_per_match": len(
                    best
                ),
                "reasons": dict(
                    reasons
                ),
            },
            "overall": summary(
                rows
            ),
            "ev_buckets": {
                name: item
                for name, item
                in ev_items
            },
            "one_decision_per_match": {
                name: item
                for name, item
                in policy_items
            },
            "effective_lines": {
                name: item
                for name, item
                in line_items
            },
            "bookmaker_depth": {
                name: item
                for name, item
                in books_items
            },
            "artifacts": {
                "evaluated_candidates": (
                    str(
                        evaluated_path
                    )
                ),
            },
        }

        report_lines = [
            "=" * 112,
            (
                "MAGICSCORE M18 ASIAN HANDICAP "
                "— REAL MARKET AUDIT"
            ),
            "=" * 112,
            "",
            (
                "RESEARCH ONLY — "
                "NO PROSPECTIVE FREEZE"
            ),
            "",
            (
                "Provider semantics: "
                "HOME-axis line; AWAY handicap "
                "uses inverted sign"
            ),
            (
                "M2b training: 2023-2024; "
                "bookmaker data not used"
            ),
            (
                "Replay: chronological, "
                "same-kickoff safe"
            ),
            "",
            (
                f"Inventory PRIMARY rows: "
                f"{len(inventory)}"
            ),
            (
                f"Finished PRIMARY rows: "
                f"{len(settled_inventory)}"
            ),
            (
                f"Evaluated rows: "
                f"{len(rows)}"
            ),
            (
                f"Evaluated matches: "
                f"{len({row['match_id'] for row in rows})}"
            ),
            (
                f"Kickoff groups scored: "
                f"{replay['target_kickoff_groups']}"
            ),
        ]

        report_lines += render_table(
            "ALL QUOTES — PREDICTED EV BUCKETS",
            ev_items,
        )

        report_lines += render_table(
            "ONE DECISION PER MATCH — MAX POISSON EV",
            policy_items,
        )

        report_lines += render_table(
            "ALL QUOTES — EFFECTIVE HANDICAP LINE",
            line_items,
        )

        report_lines += render_table(
            "ALL QUOTES — BOOKMAKER DEPTH",
            books_items,
        )

        report_lines += [
            "",
            "INTERPRETATION",
            (
                "Primary question: does actual ROI improve "
                "as predicted Poisson EV increases?"
            ),
            (
                "Secondary question: does EV02/EV05/EV10 "
                "improve over BEST_ALL after enforcing "
                "one decision per match?"
            ),
            (
                "Quote-level N is not an independence count; "
                "multiple AH lines on one match are correlated."
            ),
            "=" * 112,
        ]

        report_text = (
            "\n".join(
                report_lines
            )
            + "\n"
        )

        report_path = (
            ROOT
            / "audit.txt"
        )

        json_path = (
            ROOT
            / "audit.json"
        )

        report_path.write_text(
            report_text,
            encoding="utf-8",
        )

        payload[
            "artifacts"
        ][
            "evaluated_candidates_sha256"
        ] = sha256(
            evaluated_path
        )

        payload[
            "artifacts"
        ][
            "report_path"
        ] = str(
            report_path
        )

        json_path.write_text(
            json.dumps(
                payload,
                indent=2,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            report_text
        )

        self.stdout.write(
            f"JSON: {json_path}"
        )
        self.stdout.write(
            f"Rows: {evaluated_path}"
        )
