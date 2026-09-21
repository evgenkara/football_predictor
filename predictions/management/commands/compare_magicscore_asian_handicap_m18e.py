"""M18E frozen temperature-calibration comparison on September AH test."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import gzip
import json
import math
from statistics import mean

import numpy as np
from scipy.stats import skellam

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.asian_handicap_m18 import (
    SETTLEMENT_STATES,
    asian_handicap_expected_profit,
    asian_handicap_fair_odds,
    settle_asian_handicap,
)


TEMPERATURE = 1.0671663626

SOURCE = Path(
    "artifacts/model_arena/asian_handicap_m18_v1/"
    "evaluated_candidates.jsonl.gz"
)

ROOT = Path(
    "artifacts/model_arena/asian_handicap_m18e_v1"
)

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

# Representative scores for the five HOME goal-difference states.
# For the M18 line universe [-0.75, +0.75], every goal difference
# inside each tail bucket has identical settlement semantics.
FIVE_STATE_SCORES = (
    (0, 2),  # D <= -2
    (0, 1),  # D = -1
    (0, 0),  # D = 0
    (1, 0),  # D = +1
    (2, 0),  # D >= +2
)


def five_state_poisson(
    lambda_home: float,
    lambda_away: float,
) -> np.ndarray:
    lh = float(lambda_home)
    la = float(lambda_away)

    if (
        not math.isfinite(lh)
        or not math.isfinite(la)
        or lh < 0.0
        or la < 0.0
    ):
        raise ValueError(
            "Invalid Poisson lambdas"
        )

    probabilities = np.asarray(
        [
            skellam.cdf(-2, lh, la),
            skellam.pmf(-1, lh, la),
            skellam.pmf(0, lh, la),
            skellam.pmf(1, lh, la),
            1.0 - skellam.cdf(1, lh, la),
        ],
        dtype=float,
    )

    probabilities = np.clip(
        probabilities,
        1e-15,
        1.0,
    )

    probabilities /= probabilities.sum()

    return probabilities


def temperature_scale(
    probabilities: np.ndarray,
    temperature: float,
) -> np.ndarray:
    temperature = float(temperature)

    if (
        not math.isfinite(temperature)
        or temperature <= 0.0
    ):
        raise ValueError(
            "Temperature must be finite and > 0"
        )

    logp = np.log(
        np.clip(
            np.asarray(
                probabilities,
                dtype=float,
            ),
            1e-15,
            1.0,
        )
    )

    z = logp / temperature
    z -= np.max(z)

    result = np.exp(z)
    result /= result.sum()

    return result


def settlement_probabilities(
    *,
    five_state: np.ndarray,
    side: str,
    provider_line: float,
) -> dict[str, float]:
    result = {
        state: 0.0
        for state in SETTLEMENT_STATES
    }

    for probability, (
        home_goals,
        away_goals,
    ) in zip(
        five_state,
        FIVE_STATE_SCORES,
    ):
        settlement = settle_asian_handicap(
            side=side,
            provider_line=provider_line,
            home_goals=home_goals,
            away_goals=away_goals,
            decimal_odds=2.0,
        )

        result[
            settlement.result
        ] += float(
            probability
        )

    total = sum(
        result.values()
    )

    if not math.isclose(
        total,
        1.0,
        abs_tol=1e-10,
    ):
        raise RuntimeError(
            "Calibrated settlement mass mismatch"
        )

    return result


def value_candidate(
    row: dict,
    temperature: float,
) -> tuple[
    dict[str, float],
    float,
    float,
]:
    raw_five = five_state_poisson(
        row["m2b_lambda_home"],
        row["m2b_lambda_away"],
    )

    scaled = temperature_scale(
        raw_five,
        temperature,
    )

    probabilities = (
        settlement_probabilities(
            five_state=scaled,
            side=row["side"],
            provider_line=float(
                row["provider_line"]
            ),
        )
    )

    odds = float(
        row["median_odds"]
    )

    ev = asian_handicap_expected_profit(
        probabilities,
        odds,
    )

    fair = asian_handicap_fair_odds(
        probabilities
    )

    return probabilities, ev, fair


def ev_bucket(value: float) -> str:
    for name, lower, upper in EV_BUCKETS:
        if lower <= value < upper:
            return name

    raise RuntimeError(
        f"Unbucketed EV: {value}"
    )


def summary(
    rows: list[dict],
) -> dict:
    if not rows:
        return {
            "n": 0,
            "matches": 0,
            "predicted_ev": None,
            "roi": None,
            "gap": None,
            "odds": None,
        }

    predicted = mean(
        float(row["active_ev"])
        for row in rows
    )

    roi = mean(
        float(row["actual_profit_units"])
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
        "predicted_ev": predicted,
        "roi": roi,
        "gap": roi - predicted,
        "odds": mean(
            float(row["median_odds"])
            for row in rows
        ),
    }


def best_per_match(
    rows: list[dict],
    field: str,
) -> list[dict]:
    grouped = defaultdict(list)

    for row in rows:
        grouped[
            int(row["match_id"])
        ].append(row)

    selected = []

    for match_id in sorted(grouped):
        items = grouped[match_id]

        items.sort(
            key=lambda row: (
                -float(row[field]),
                -int(row["bookmaker_count"]),
                abs(
                    float(
                        row["effective_line"]
                    )
                ),
                str(row["side"]),
                float(row["provider_line"]),
            )
        )

        selected.append(
            items[0]
        )

    return selected


def policy_rows(
    rows: list[dict],
    field: str,
) -> dict[str, list[dict]]:
    best = best_per_match(
        rows,
        field,
    )

    result = {}

    for name, floor in POLICIES:
        if floor is None:
            result[name] = best
        else:
            result[name] = [
                row
                for row in best
                if float(row[field]) >= floor
            ]

    return result


def pct(value) -> str:
    if value is None:
        return "n/a"

    return f"{100.0 * value:+.2f}%"


class Command(BaseCommand):
    help = (
        "Compare raw M18 versus frozen "
        "temperature-calibrated M18E on September AH."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        if not SOURCE.exists():
            raise CommandError(
                f"Missing M18 source: {SOURCE}"
            )

        rows = []

        with gzip.open(
            SOURCE,
            "rt",
            encoding="utf-8",
        ) as stream:
            for line in stream:
                rows.append(
                    json.loads(line)
                )

        if not rows:
            raise CommandError(
                "M18 source artifact is empty"
            )

        self.stdout.write(
            f"Loaded M18 rows: {len(rows)}"
        )
        self.stdout.write(
            f"Frozen temperature: {TEMPERATURE:.10f}"
        )

        max_raw_equivalence_error = 0.0

        for index, row in enumerate(
            rows,
            1,
        ):
            # --------------------------------------------------
            # First prove five-state reduction is EXACT for
            # our target AH lines by using T=1.
            # --------------------------------------------------

            _p_raw, reconstructed_raw_ev, _fair = (
                value_candidate(
                    row,
                    1.0,
                )
            )

            original_raw_ev = float(
                row["predicted_ev"]
            )

            error = abs(
                reconstructed_raw_ev
                - original_raw_ev
            )

            max_raw_equivalence_error = max(
                max_raw_equivalence_error,
                error,
            )

            if error > 1e-9:
                raise CommandError(
                    "Five-state reduction does not reproduce "
                    "raw M18 EV: "
                    f"match={row['match_id']} "
                    f"error={error:.12g}"
                )

            # --------------------------------------------------
            # Frozen M18E temperature calibration.
            # --------------------------------------------------

            probabilities, calibrated_ev, fair = (
                value_candidate(
                    row,
                    TEMPERATURE,
                )
            )

            row[
                "raw_predicted_ev"
            ] = original_raw_ev

            row[
                "calibrated_predicted_ev"
            ] = calibrated_ev

            row[
                "calibrated_fair_odds"
            ] = fair

            row[
                "calibrated_p_win"
            ] = probabilities["WIN"]

            row[
                "calibrated_p_half_win"
            ] = probabilities["HALF_WIN"]

            row[
                "calibrated_p_push"
            ] = probabilities["PUSH"]

            row[
                "calibrated_p_half_loss"
            ] = probabilities["HALF_LOSS"]

            row[
                "calibrated_p_loss"
            ] = probabilities["LOSS"]

        self.stdout.write(
            "Five-state raw equivalence max abs EV error: "
            f"{max_raw_equivalence_error:.3e}"
        )

        # ======================================================
        # ALL QUOTES — calibrated EV buckets
        # ======================================================

        calibrated_buckets = defaultdict(list)

        for row in rows:
            row["active_ev"] = float(
                row[
                    "calibrated_predicted_ev"
                ]
            )

            calibrated_buckets[
                ev_bucket(
                    row["active_ev"]
                )
            ].append(row)

        # ======================================================
        # ONE DECISION PER MATCH
        # ======================================================

        raw_policy = policy_rows(
            rows,
            "raw_predicted_ev",
        )

        calibrated_policy = policy_rows(
            rows,
            "calibrated_predicted_ev",
        )

        # Selector overlap for BEST_ALL.
        raw_best = raw_policy[
            "BEST_ALL"
        ]

        cal_best = calibrated_policy[
            "BEST_ALL"
        ]

        raw_key = {
            int(row["match_id"]): (
                row["side"],
                float(row["provider_line"]),
            )
            for row in raw_best
        }

        cal_key = {
            int(row["match_id"]): (
                row["side"],
                float(row["provider_line"]),
            )
            for row in cal_best
        }

        changed = sum(
            raw_key[mid] != cal_key[mid]
            for mid in raw_key
        )

        # ======================================================
        # OUTPUT
        # ======================================================

        lines = [
            "=" * 116,
            "MAGICSCORE M18E — FROZEN TEMPERATURE AH TEST",
            "=" * 116,
            "",
            "NO RETUNING ON SEPTEMBER RESULTS",
            (
                f"Frozen T = {TEMPERATURE:.10f} "
                "(fit on 2025 development only)"
            ),
            (
                "Validation gate previously passed on "
                "Jan-Aug 2026 logloss + Brier."
            ),
            "",
            (
                "Raw five-state equivalence max EV error: "
                f"{max_raw_equivalence_error:.3e}"
            ),
            (
                f"Rows: {len(rows)} | "
                f"Matches: {len({r['match_id'] for r in rows})}"
            ),
            "",
            "CALIBRATED ALL QUOTES — EV BUCKETS",
            (
                f"{'GROUP':<16}"
                f"{'N':>8}"
                f"{'MATCH':>8}"
                f"{'PRED_EV':>11}"
                f"{'ROI':>11}"
                f"{'GAP':>11}"
                f"{'ODDS':>8}"
            ),
            "-" * 116,
        ]

        bucket_payload = {}

        for name, _low, _high in EV_BUCKETS:
            items = calibrated_buckets.get(
                name,
                [],
            )

            item = summary(
                items
            )

            bucket_payload[name] = item

            lines.append(
                f"{name:<16}"
                f"{item['n']:>8d}"
                f"{item['matches']:>8d}"
                f"{pct(item['predicted_ev']):>11}"
                f"{pct(item['roi']):>11}"
                f"{pct(item['gap']):>11}"
                f"{(item['odds'] or 0):>8.3f}"
            )

        lines += [
            "",
            "ONE DECISION PER MATCH — RAW VS CALIBRATED",
            (
                f"{'POLICY':<10}"
                f"{'RAW_N':>8}"
                f"{'RAW_EV':>11}"
                f"{'RAW_ROI':>11}"
                f"{'CAL_N':>8}"
                f"{'CAL_EV':>11}"
                f"{'CAL_ROI':>11}"
                f"{'ROI Δ':>11}"
            ),
            "-" * 116,
        ]

        policy_payload = {}

        for policy, _floor in POLICIES:
            raw_rows = raw_policy[
                policy
            ]
            cal_rows = calibrated_policy[
                policy
            ]

            for row in raw_rows:
                row["active_ev"] = float(
                    row[
                        "raw_predicted_ev"
                    ]
                )

            raw_summary = summary(
                raw_rows
            )

            for row in cal_rows:
                row["active_ev"] = float(
                    row[
                        "calibrated_predicted_ev"
                    ]
                )

            cal_summary = summary(
                cal_rows
            )

            roi_delta = (
                cal_summary["roi"]
                - raw_summary["roi"]
                if (
                    raw_summary["roi"] is not None
                    and cal_summary["roi"] is not None
                )
                else None
            )

            policy_payload[
                policy
            ] = {
                "raw": raw_summary,
                "calibrated": cal_summary,
                "roi_delta": roi_delta,
            }

            lines.append(
                f"{policy:<10}"
                f"{raw_summary['n']:>8d}"
                f"{pct(raw_summary['predicted_ev']):>11}"
                f"{pct(raw_summary['roi']):>11}"
                f"{cal_summary['n']:>8d}"
                f"{pct(cal_summary['predicted_ev']):>11}"
                f"{pct(cal_summary['roi']):>11}"
                f"{pct(roi_delta):>11}"
            )

        lines += [
            "",
            "SELECTOR STABILITY",
            (
                f"BEST_ALL changed candidate: "
                f"{changed}/{len(raw_best)} "
                f"({100.0 * changed / len(raw_best):.2f}%)"
            ),
            "",
            "DECISION RULE",
            (
                "M18E survives only if calibrated EV ranking "
                "shows materially better EV→ROI behaviour than RAW."
            ),
            (
                "Tiny proper-scoring improvement alone is "
                "not sufficient for a product/prospective freeze."
            ),
            "=" * 116,
        ]

        ROOT.mkdir(
            parents=True,
            exist_ok=True,
        )

        report_path = ROOT / "comparison.txt"
        json_path = ROOT / "comparison.json"
        rows_path = (
            ROOT
            / "evaluated_candidates_m18e.jsonl.gz"
        )

        report = "\n".join(lines) + "\n"

        report_path.write_text(
            report,
            encoding="utf-8",
        )

        with gzip.open(
            rows_path,
            "wt",
            encoding="utf-8",
        ) as stream:
            for row in rows:
                row.pop(
                    "active_ev",
                    None,
                )

                stream.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                    + "\n"
                )

        payload = {
            "experiment": (
                "asian_handicap_m18e_temperature_v1"
            ),
            "temperature": TEMPERATURE,
            "temperature_fit_period": (
                "development 2025"
            ),
            "validation_period": (
                "archive holdout Jan-Aug 2026"
            ),
            "test_period": (
                "September 2026 M18 AH inventory"
            ),
            "retuned_on_test": False,
            "rows": len(rows),
            "matches": len(
                {
                    row["match_id"]
                    for row in rows
                }
            ),
            "raw_equivalence_max_abs_ev_error": (
                max_raw_equivalence_error
            ),
            "best_all_changed_candidates": changed,
            "best_all_changed_share": (
                changed
                / len(raw_best)
            ),
            "calibrated_ev_buckets": (
                bucket_payload
            ),
            "policies": policy_payload,
        }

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

        self.stdout.write(report)

        self.stdout.write(
            f"JSON: {json_path}"
        )
        self.stdout.write(
            f"Rows: {rows_path}"
        )
