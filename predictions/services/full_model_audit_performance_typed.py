from __future__ import annotations

import hashlib
import json
import math

from collections import Counter
from collections import defaultdict
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_performance import (
    candidate_settlement_records,
    grouped_metrics,
    performance_metrics,
    read_jsonl,
    selection_settlement_records,
    v091_records,
)


SCHEMA_VERSION = (
    "magicscore_full_model_audit_pass_b2_typed_v2"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_PASS_B2"
)

PASS_NAME = (
    "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_B"
)

OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_b"
)

SOURCE_ROLE_PATH = Path(
    "artifacts/audits/"
    "full_model_audit_v1_4/"
    "pass_a_roles/"
    "unit_roles.json"
)


TYPED_READY = "TYPED_READY"
NON_PREDICTIVE_READY = "NON_PREDICTIVE_READY"
NEEDS_TYPED_ADAPTER = "NEEDS_TYPED_ADAPTER"
ZERO_SETTLED = "ZERO_SETTLED"


# ============================================================
# GENERIC
# ============================================================

def repo_root() -> Path:
    return Path(
        settings.BASE_DIR
    ).resolve()


def canonical_bytes(
    value,
) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode(
        "utf-8"
    )


def sha256_payload(
    value,
) -> str:
    return hashlib.sha256(
        canonical_bytes(
            value
        )
    ).hexdigest()


def sha256_file(
    path: Path,
) -> str:
    digest = hashlib.sha256()

    with path.open(
        "rb"
    ) as handle:
        while True:
            block = handle.read(
                1024 * 1024
            )

            if not block:
                break

            digest.update(
                block
            )

    return digest.hexdigest()


def load_role_contract():
    path = (
        repo_root()
        / SOURCE_ROLE_PATH
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    units = payload[
        "hardened_analysis_units"
    ]

    if len(
        units
    ) != 52:
        raise RuntimeError(
            "Expected 52 hardened units, got "
            f"{len(units)}"
        )

    return payload


def safe_float(
    value,
):
    if value is None:
        return None

    try:
        value = float(
            value
        )

    except (
        TypeError,
        ValueError,
    ):
        return None

    if not math.isfinite(
        value
    ):
        return None

    return value


def safe_bool(
    value,
):
    if isinstance(
        value,
        bool,
    ):
        return value

    if value in (
        0,
        1,
    ):
        return bool(
            value
        )

    return None


def parse_day(
    value,
):
    if value is None:
        return None

    text = str(
        value
    )

    if len(
        text
    ) >= 10:
        return text[
            :10
        ]

    return None


def load_json(
    relative_path,
):
    path = (
        repo_root()
        / relative_path
    )

    return json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )


def load_jsonl(
    relative_path,
):
    return read_jsonl(
        repo_root()
        / relative_path
    )


def make_evidence_file(
    relative_path,
):
    path = Path(
        relative_path
    )

    return {
        "path":
            relative_path,

        "name":
            path.name,

        "suffix":
            path.suffix.lower(),
    }


# ============================================================
# STRICT JOIN
# ============================================================

def tuple_key(
    row,
    keys,
):
    values = []

    for key in keys:
        value = row.get(
            key
        )

        if value is None:
            return None

        values.append(
            str(
                value
            )
        )

    return tuple(
        values
    )


def unique_settlement_map(
    rows,
    keys,
):
    result = {}

    for row in rows:

        key = tuple_key(
            row,
            keys,
        )

        if key is None:
            continue

        if key in result:
            raise RuntimeError(
                "Ambiguous settlement identity "
                f"{keys}: {key}"
            )

        result[
            key
        ] = row

    return result


# ============================================================
# SELECTION POLICY ADAPTER
# M13 / M14 / M15
# ============================================================

def selection_policy_adapter(
    *,
    selection_path,
    settlement_path,
    join_keys,
    probability_key,
):
    selections = load_jsonl(
        selection_path
    )

    settlements = load_jsonl(
        settlement_path
    )

    settlement_map = (
        unique_settlement_map(
            settlements,
            join_keys,
        )
    )

    records = []

    matched = 0

    for selection in selections:

        identity = tuple_key(
            selection,
            join_keys,
        )

        settlement = (
            settlement_map.get(
                identity
            )
            if identity is not None
            else None
        )

        correct = (
            safe_bool(
                settlement.get(
                    "hit"
                )
            )
            if settlement
            else None
        )

        if settlement is not None:
            matched += 1

        odds = None

        for source in (
            selection,
            settlement or {},
        ):
            for key in (
                "frozen_odds",
                "median_odds",
                "best_odds",
                "odds",
            ):
                candidate = safe_float(
                    source.get(
                        key
                    )
                )

                if (
                    candidate is not None
                    and candidate > 1.0
                ):
                    odds = candidate
                    break

            if odds is not None:
                break

        probability = safe_float(
            selection.get(
                probability_key
            )
        )

        records.append({
            "group":
                str(
                    selection.get(
                        "policy",
                        "ALL",
                    )
                ),

            "correct":
                correct,

            "void":
                False,

            "odds":
                odds,

            "probability":
                probability,

            "day":
                (
                    selection.get(
                        "local_date"
                    )
                    or parse_day(
                        selection.get(
                            "kickoff"
                        )
                    )
                ),

            "side":
                (
                    str(
                        selection.get(
                            "outcome"
                        )
                    ).upper()
                    if selection.get(
                        "outcome"
                    )
                    is not None
                    else None
                ),
        })

    metrics = grouped_metrics(
        records
    )

    settled = sum(
        row[
            "settled_n"
        ]
        for row in metrics.values()
    )

    return {
        "state":
            (
                TYPED_READY
                if settled
                else ZERO_SETTLED
            ),

        "adapter":
            "TYPED_SELECTION_POLICY",

        "metric_family":
            "SELECTION_ACCURACY_ODDS_ROI",

        "metrics":
            metrics,

        "evidence": {
            "selection_rows":
                len(
                    selections
                ),

            "settlement_rows":
                len(
                    settlements
                ),

            "matched_selection_rows":
                matched,

            "join_keys":
                list(
                    join_keys
                ),

            "files": [
                selection_path,
                settlement_path,
            ],
        },
    }


def adapt_m13():
    return selection_policy_adapter(
        selection_path=(
            "artifacts/model_arena/"
            "btts_m13_v1/"
            "prospective_daily_selections.jsonl"
        ),
        settlement_path=(
            "artifacts/model_arena/"
            "btts_m13_v1/"
            "prospective_settlements.jsonl"
        ),
        join_keys=(
            "match_id",
            "outcome",
        ),
        probability_key=(
            "m13u_probability"
        ),
    )


def adapt_m14():
    return selection_policy_adapter(
        selection_path=(
            "artifacts/model_arena/"
            "totals_m14_v1/"
            "m14_25_prospective_daily_selections.jsonl"
        ),
        settlement_path=(
            "artifacts/model_arena/"
            "totals_m14_v1/"
            "m14_25_prospective_settlements.jsonl"
        ),
        join_keys=(
            "match_id",
            "line",
            "outcome",
        ),
        probability_key=(
            "probability"
        ),
    )


def adapt_m15():
    return selection_policy_adapter(
        selection_path=(
            "artifacts/model_arena/"
            "double_chance_m15_v1/"
            "m15_prospective_daily_selections.jsonl"
        ),
        settlement_path=(
            "artifacts/model_arena/"
            "double_chance_m15_v1/"
            "m15_prospective_settlements.jsonl"
        ),
        join_keys=(
            "match_id",
            "outcome",
        ),
        probability_key=(
            "probability"
        ),
    )


# ============================================================
# PROBABILITY QUALITY
# ============================================================

def binary_probability_metrics(
    pairs,
):
    clean = [
        (
            safe_float(
                probability
            ),
            safe_bool(
                outcome
            ),
        )
        for probability, outcome
        in pairs
    ]

    clean = [
        (
            probability,
            outcome,
        )
        for probability, outcome
        in clean
        if (
            probability is not None
            and outcome is not None
            and 0.0
            <= probability
            <= 1.0
        )
    ]

    n = len(
        clean
    )

    if not n:
        return {
            "n": 0,
            "brier": None,
            "log_loss": None,
            "accuracy_at_05": None,
            "mean_probability": None,
            "empirical_rate": None,
            "calibration_gap": None,
        }

    eps = 1e-15

    brier = sum(
        (
            probability
            - (
                1.0
                if outcome
                else 0.0
            )
        ) ** 2
        for probability, outcome
        in clean
    ) / n

    log_loss = sum(
        -(
            (
                1.0
                if outcome
                else 0.0
            )
            * math.log(
                min(
                    1.0 - eps,
                    max(
                        eps,
                        probability,
                    ),
                )
            )
            + (
                0.0
                if outcome
                else 1.0
            )
            * math.log(
                min(
                    1.0 - eps,
                    max(
                        eps,
                        1.0
                        - probability,
                    ),
                )
            )
        )
        for probability, outcome
        in clean
    ) / n

    accuracy = sum(
        (
            probability
            >= 0.5
        )
        == outcome
        for probability, outcome
        in clean
    ) / n

    mean_probability = sum(
        probability
        for probability, _
        in clean
    ) / n

    empirical_rate = sum(
        1
        for _, outcome
        in clean
        if outcome
    ) / n

    return {
        "n":
            n,

        "brier":
            brier,

        "log_loss":
            log_loss,

        "accuracy_at_05":
            accuracy,

        "mean_probability":
            mean_probability,

        "empirical_rate":
            empirical_rate,

        "calibration_gap":
            (
                mean_probability
                - empirical_rate
            ),
    }


# ============================================================
# M16D MULTI-TARGET PROBABILITY ADAPTER
# ============================================================

def adapt_m16d():
    candidate_path = (
        "artifacts/model_arena/"
        "goal_distribution_m16d_shadow_v1/"
        "prospective_candidates.jsonl"
    )

    settlement_path = (
        "artifacts/model_arena/"
        "goal_distribution_m16d_shadow_v1/"
        "prospective_settlements.jsonl"
    )

    candidates = load_jsonl(
        candidate_path
    )

    settlements = load_jsonl(
        settlement_path
    )

    settlement_map = (
        unique_settlement_map(
            settlements,
            (
                "match_id",
            ),
        )
    )

    models = {
        "M16D":
            "m16d_over_{}",

        "M2B":
            "m2b_over_{}",

        "MARKET":
            "market_over_{}",

        "JOINT":
            "joint_over_{}",
    }

    lines = {
        "1.5": "15",
        "2.5": "25",
        "3.5": "35",
    }

    metrics = {}

    matched_matches = 0

    for model_name, probability_template in (
        models.items()
    ):

        model_metrics = {}

        for display_line, suffix in (
            lines.items()
        ):

            pairs = []

            for candidate in candidates:

                settlement = (
                    settlement_map.get(
                        (
                            str(
                                candidate.get(
                                    "match_id"
                                )
                            ),
                        )
                    )
                )

                if settlement is None:
                    continue

                probability = candidate.get(
                    probability_template.format(
                        suffix
                    )
                )

                hit = settlement.get(
                    f"over_{suffix}_hit"
                )

                pairs.append(
                    (
                        probability,
                        hit,
                    )
                )

            model_metrics[
                display_line
            ] = binary_probability_metrics(
                pairs
            )

        metrics[
            model_name
        ] = model_metrics

    matched_matches = sum(
        1
        for candidate in candidates
        if (
            (
                str(
                    candidate.get(
                        "match_id"
                    )
                ),
            )
            in settlement_map
        )
    )

    total_n = max(
        (
            value[
                "n"
            ]
            for model
            in metrics.values()
            for value
            in model.values()
        ),
        default=0,
    )

    return {
        "state":
            (
                TYPED_READY
                if total_n
                else ZERO_SETTLED
            ),

        "adapter":
            "M16D_MULTI_TARGET_PROBABILITY",

        "metric_family":
            "MULTI_TARGET_PROBABILITY_QUALITY",

        "metrics":
            metrics,

        "evidence": {
            "candidate_rows":
                len(
                    candidates
                ),

            "settlement_rows":
                len(
                    settlements
                ),

            "matched_matches":
                matched_matches,

            "files": [
                candidate_path,
                settlement_path,
            ],
        },
    }


# ============================================================
# AUC
# ============================================================

def roc_auc(
    scores,
    labels,
):
    pairs = [
        (
            safe_float(
                score
            ),
            safe_bool(
                label
            ),
        )
        for score, label
        in zip(
            scores,
            labels,
        )
    ]

    pairs = [
        pair
        for pair in pairs
        if (
            pair[
                0
            ]
            is not None
            and pair[
                1
            ]
            is not None
        )
    ]

    positives = sum(
        label
        for _, label
        in pairs
    )

    negatives = (
        len(
            pairs
        )
        - positives
    )

    if (
        positives == 0
        or negatives == 0
    ):
        return None

    ordered = sorted(
        enumerate(
            pairs
        ),
        key=lambda item: item[
            1
        ][
            0
        ],
    )

    ranks = [
        0.0
    ] * len(
        ordered
    )

    index = 0

    while index < len(
        ordered
    ):
        end = (
            index
            + 1
        )

        score = ordered[
            index
        ][
            1
        ][
            0
        ]

        while (
            end
            < len(
                ordered
            )
            and ordered[
                end
            ][
                1
            ][
                0
            ]
            == score
        ):
            end += 1

        average_rank = (
            (
                index
                + 1
            )
            + end
        ) / 2.0

        for position in range(
            index,
            end,
        ):
            original_index = ordered[
                position
            ][
                0
            ]

            ranks[
                original_index
            ] = average_rank

        index = end

    positive_rank_sum = sum(
        rank
        for rank, (
            _,
            label,
        )
        in zip(
            ranks,
            pairs,
        )
        if label
    )

    return (
        positive_rank_sum
        - positives
        * (
            positives
            + 1
        )
        / 2.0
    ) / (
        positives
        * negatives
    )


# ============================================================
# M17C RISK STRATIFICATION
# ============================================================

def adapt_m17c():
    candidate_path = (
        "artifacts/model_arena/"
        "m17c_btts_model_decisiveness_shadow_v1/"
        "prospective_candidates.jsonl"
    )

    settlement_path = (
        "artifacts/model_arena/"
        "m17c_btts_model_decisiveness_shadow_v1/"
        "prospective_settlements.jsonl"
    )

    candidates = load_jsonl(
        candidate_path
    )

    settlements = load_jsonl(
        settlement_path
    )

    settlement_map = (
        unique_settlement_map(
            settlements,
            (
                "match_id",
            ),
        )
    )

    rows = []

    for candidate in candidates:

        key = (
            str(
                candidate.get(
                    "match_id"
                )
            ),
        )

        settlement = (
            settlement_map.get(
                key
            )
        )

        if settlement is None:
            continue

        hit = safe_bool(
            settlement.get(
                "hit"
            )
        )

        score = safe_float(
            candidate.get(
                "decisiveness_deficit"
            )
        )

        if (
            hit is None
            or score is None
        ):
            continue

        rows.append(
            (
                score,
                not hit,
            )
        )

    auc = roc_auc(
        [
            score
            for score, _
            in rows
        ],
        [
            error
            for _, error
            in rows
        ],
    )

    errors = sum(
        error
        for _, error
        in rows
    )

    hits = (
        len(
            rows
        )
        - errors
    )

    error_scores = [
        score
        for score, error
        in rows
        if error
    ]

    hit_scores = [
        score
        for score, error
        in rows
        if not error
    ]

    return {
        "state":
            (
                TYPED_READY
                if rows
                else ZERO_SETTLED
            ),

        "adapter":
            "M17C_RISK_STRATIFICATION",

        "metric_family":
            "RISK_STRATIFICATION",

        "metrics": {
            "n":
                len(
                    rows
                ),

            "hits":
                hits,

            "errors":
                errors,

            "error_rate":
                (
                    errors
                    / len(
                        rows
                    )
                    if rows
                    else None
                ),

            "primary_signal":
                "decisiveness_deficit",

            "error_roc_auc":
                auc,

            "mean_signal_error":
                (
                    sum(
                        error_scores
                    )
                    / len(
                        error_scores
                    )
                    if error_scores
                    else None
                ),

            "mean_signal_hit":
                (
                    sum(
                        hit_scores
                    )
                    / len(
                        hit_scores
                    )
                    if hit_scores
                    else None
                ),

            "threshold_fitted":
                False,
        },

        "evidence": {
            "candidate_rows":
                len(
                    candidates
                ),

            "settlement_rows":
                len(
                    settlements
                ),

            "joined_rows":
                len(
                    rows
                ),

            "files": [
                candidate_path,
                settlement_path,
            ],
        },
    }


# ============================================================
# EXACT BINOMIAL TAIL
# ============================================================

def one_sided_sign_p(
    wins,
    losses,
):
    n = (
        wins
        + losses
    )

    if n <= 0:
        return None

    probability = 0.0

    for k in range(
        wins,
        n + 1,
    ):
        probability += (
            math.comb(
                n,
                k,
            )
            / (
                2 ** n
            )
        )

    return probability


# ============================================================
# M17D ROUTER ADVANTAGE
# ============================================================

def adapt_m17d():
    candidate_path = (
        "artifacts/model_arena/"
        "m17d_goal_market_router_shadow_v1/"
        "prospective_candidates.jsonl"
    )

    settlement_path = (
        "artifacts/model_arena/"
        "m17d_goal_market_router_shadow_v1/"
        "prospective_settlements.jsonl"
    )

    candidates = load_jsonl(
        candidate_path
    )

    settlements = load_jsonl(
        settlement_path
    )

    routed = [
        row
        for row in settlements
        if safe_bool(
            row.get(
                "chosen_hit"
            )
        )
        is not None
    ]

    chosen = [
        safe_bool(
            row.get(
                "chosen_hit"
            )
        )
        for row in routed
    ]

    alternatives = [
        safe_bool(
            row.get(
                "alternative_hit"
            )
        )
        for row in routed
    ]

    chosen_wins = sum(
        value is True
        for value in chosen
    )

    comparable = [
        (
            safe_bool(
                row.get(
                    "chosen_hit"
                )
            ),
            safe_bool(
                row.get(
                    "alternative_hit"
                )
            ),
        )
        for row in routed
    ]

    comparable = [
        pair
        for pair in comparable
        if (
            pair[
                0
            ]
            is not None
            and pair[
                1
            ]
            is not None
        )
    ]

    wins = sum(
        chosen_hit
        and not alternative_hit
        for (
            chosen_hit,
            alternative_hit,
        )
        in comparable
    )

    losses = sum(
        (
            not chosen_hit
        )
        and alternative_hit
        for (
            chosen_hit,
            alternative_hit,
        )
        in comparable
    )

    ties = (
        len(
            comparable
        )
        - wins
        - losses
    )

    discordant = (
        wins
        + losses
    )

    route_counts = Counter(
        str(
            row.get(
                "route"
            )
        )
        for row in settlements
    )

    btts_rows = [
        row
        for row in settlements
        if safe_bool(
            row.get(
                "btts_hit"
            )
        )
        is not None
    ]

    totals_rows = [
        row
        for row in settlements
        if safe_bool(
            row.get(
                "totals_hit"
            )
        )
        is not None
    ]

    return {
        "state":
            (
                TYPED_READY
                if settlements
                else ZERO_SETTLED
            ),

        "adapter":
            "M17D_ROUTING_ADVANTAGE",

        "metric_family":
            "ROUTING_ADVANTAGE",

        "metrics": {
            "candidate_n":
                len(
                    candidates
                ),

            "settled_n":
                len(
                    settlements
                ),

            "routed_n":
                len(
                    routed
                ),

            "routing_coverage":
                (
                    len(
                        routed
                    )
                    / len(
                        settlements
                    )
                    if settlements
                    else None
                ),

            "router_accuracy":
                (
                    chosen_wins
                    / len(
                        routed
                    )
                    if routed
                    else None
                ),

            "always_btts_accuracy":
                (
                    sum(
                        safe_bool(
                            row.get(
                                "btts_hit"
                            )
                        )
                        is True
                        for row in btts_rows
                    )
                    / len(
                        btts_rows
                    )
                    if btts_rows
                    else None
                ),

            "always_totals_accuracy":
                (
                    sum(
                        safe_bool(
                            row.get(
                                "totals_hit"
                            )
                        )
                        is True
                        for row in totals_rows
                    )
                    / len(
                        totals_rows
                    )
                    if totals_rows
                    else None
                ),

            "discordant_n":
                discordant,

            "router_wins":
                wins,

            "router_losses":
                losses,

            "ties":
                ties,

            "net_selection_advantage":
                (
                    wins
                    - losses
                ),

            "router_win_rate_discordant":
                (
                    wins
                    / discordant
                    if discordant
                    else None
                ),

            "one_sided_exact_sign_p":
                one_sided_sign_p(
                    wins,
                    losses,
                ),

            "route_counts":
                dict(
                    sorted(
                        route_counts.items()
                    )
                ),

            "threshold_fitted":
                False,
        },

        "evidence": {
            "files": [
                candidate_path,
                settlement_path,
            ],
        },
    }


# ============================================================
# SAFE LEGACY PRODUCT ADAPTERS
# ============================================================

def adapt_v091():
    result = v091_records()

    metrics = grouped_metrics(
        result[
            "records"
        ]
    )

    return {
        "state":
            TYPED_READY,

        "adapter":
            "V091_BASELINE_DB",

        "metric_family":
            "ACCURACY_CALIBRATION_SELECTIVITY",

        "metrics":
            metrics,

        "evidence": {
            "model_version":
                result.get(
                    "model_version"
                ),

            "source":
                "MagicscorePredictionSnapshot",
        },
    }


def run_existing_ledger_adapter(
    *,
    evidence_files,
    adapter_fn,
    adapter_name,
    metric_family,
):
    evidence = [
        make_evidence_file(
            value
        )
        for value in evidence_files
    ]

    result = adapter_fn(
        evidence
    )

    if result is None:
        return {
            "state":
                NEEDS_TYPED_ADAPTER,

            "adapter":
                adapter_name,

            "metric_family":
                metric_family,

            "metrics":
                {},

            "evidence": {
                "files":
                    evidence_files,
            },

            "notes": [
                "Expected ledger contract was not resolved."
            ],
        }

    metrics = grouped_metrics(
        result[
            "records"
        ]
    )

    settled = sum(
        row[
            "settled_n"
        ]
        for row in metrics.values()
    )

    return {
        "state":
            (
                TYPED_READY
                if settled
                else ZERO_SETTLED
            ),

        "adapter":
            adapter_name,

        "metric_family":
            metric_family,

        "metrics":
            metrics,

        "evidence": {
            "files":
                result[
                    "files"
                ],

            "join_key":
                result.get(
                    "join_key"
                ),
        },
    }


def adapt_router_v01():
    return run_existing_ledger_adapter(
        evidence_files=[
            (
                "artifacts/product/"
                "predictability_shadow_router_v01/"
                "selections.jsonl"
            ),
            (
                "artifacts/product/"
                "predictability_shadow_router_v01/"
                "settlements.jsonl"
            ),
        ],
        adapter_fn=(
            selection_settlement_records
        ),
        adapter_name=(
            "ROUTER_V01_POLICY_LEDGER"
        ),
        metric_family=(
            "ROUTER_POLICY_PERFORMANCE"
        ),
    )


def adapt_telegram_selector():
    return run_existing_ledger_adapter(
        evidence_files=[
            (
                "artifacts/product/"
                "telegram_selector_arena_v1/"
                "candidates.jsonl"
            ),
            (
                "artifacts/product/"
                "telegram_selector_arena_v1/"
                "settlements.jsonl"
            ),
        ],
        adapter_fn=(
            candidate_settlement_records
        ),
        adapter_name=(
            "TELEGRAM_SELECTOR_LEDGER"
        ),
        metric_family=(
            "SELECTION_ACCURACY_ODDS_ROI"
        ),
    )


# ============================================================
# NON-PREDICTIVE CONTRACT
# ============================================================

def non_predictive_adapter(
    unit,
):
    existing_artifacts = []

    for directory in unit.get(
        "artifact_dirs",
        []
    ):
        path = (
            repo_root()
            / directory
        )

        if path.exists():
            existing_artifacts.append(
                directory
            )

    return {
        "state":
            NON_PREDICTIVE_READY,

        "adapter":
            unit[
                "typed_adapter_family"
            ],

        "metric_family":
            unit[
                "performance_semantics"
            ],

        "metrics": {
            "predictive_performance_applicable":
                False,
        },

        "evidence": {
            "artifact_dirs":
                existing_artifacts,
        },

        "notes": [
            (
                "Unit is intentionally excluded from "
                "accuracy/ROI comparison by v1.4 role contract."
            )
        ],
    }



# ============================================================
# TRANCHE B — RISK STRATIFICATION
# ============================================================

def _median(
    values,
):
    values = sorted(
        values
    )

    if not values:
        return None

    n = len(
        values
    )

    middle = n // 2

    if n % 2:
        return values[
            middle
        ]

    return (
        values[
            middle - 1
        ]
        + values[
            middle
        ]
    ) / 2.0


def descriptive_risk_quartiles(
    rows,
):
    """
    Descriptive rank quartiles only.

    They are NOT frozen policy thresholds and MUST NOT be
    reused for routing without a separate prospective freeze.
    """

    rows = sorted(
        rows,
        key=lambda row: row[
            "score"
        ],
    )

    if not rows:
        return {}

    groups = {
        "Q1_LOWEST_SCORE": [],
        "Q2": [],
        "Q3": [],
        "Q4_HIGHEST_SCORE": [],
    }

    labels = list(
        groups
    )

    n = len(
        rows
    )

    for index, row in enumerate(
        rows
    ):
        bucket = min(
            3,
            (
                index
                * 4
            )
            // n,
        )

        groups[
            labels[
                bucket
            ]
        ].append(
            row
        )

    result = {}

    for label, values in (
        groups.items()
    ):

        scores = [
            row[
                "score"
            ]
            for row in values
        ]

        errors = sum(
            row[
                "error"
            ]
            for row in values
        )

        result[
            label
        ] = {
            "n":
                len(
                    values
                ),

            "errors":
                errors,

            "error_rate":
                (
                    errors
                    / len(
                        values
                    )
                    if values
                    else None
                ),

            "score_min":
                min(
                    scores
                )
                if scores
                else None,

            "score_max":
                max(
                    scores
                )
                if scores
                else None,

            "score_mean":
                (
                    sum(
                        scores
                    )
                    / len(
                        scores
                    )
                    if scores
                    else None
                ),
        }

    return result


def risk_signal_adapter(
    *,
    candidate_path,
    settlement_path,
    signal_key,
    join_keys,
    adapter_name,
):
    candidates = load_jsonl(
        candidate_path
    )

    settlements = load_jsonl(
        settlement_path
    )

    settlement_map = (
        unique_settlement_map(
            settlements,
            join_keys,
        )
    )

    rows = []

    matched = 0

    for candidate in candidates:

        key = tuple_key(
            candidate,
            join_keys,
        )

        settlement = (
            settlement_map.get(
                key
            )
            if key is not None
            else None
        )

        if settlement is None:
            continue

        matched += 1

        score = safe_float(
            candidate.get(
                signal_key
            )
        )

        correct = safe_bool(
            settlement.get(
                "correct"
            )
        )

        if (
            score is None
            or correct is None
        ):
            continue

        rows.append({
            "score":
                score,

            "error":
                not correct,

            "correct":
                correct,
        })

    scores = [
        row[
            "score"
        ]
        for row in rows
    ]

    error_labels = [
        row[
            "error"
        ]
        for row in rows
    ]

    auc = roc_auc(
        scores,
        error_labels,
    )

    error_scores = [
        row[
            "score"
        ]
        for row in rows
        if row[
            "error"
        ]
    ]

    hit_scores = [
        row[
            "score"
        ]
        for row in rows
        if not row[
            "error"
        ]
    ]

    errors = len(
        error_scores
    )

    hits = len(
        hit_scores
    )

    return {
        "state":
            (
                TYPED_READY
                if rows
                else ZERO_SETTLED
            ),

        "adapter":
            adapter_name,

        "metric_family":
            "RISK_STRATIFICATION",

        "metrics": {
            "n":
                len(
                    rows
                ),

            "hits":
                hits,

            "errors":
                errors,

            "base_error_rate":
                (
                    errors
                    / len(
                        rows
                    )
                    if rows
                    else None
                ),

            "primary_signal":
                signal_key,

            "error_roc_auc":
                auc,

            "mean_signal_error":
                (
                    sum(
                        error_scores
                    )
                    / len(
                        error_scores
                    )
                    if error_scores
                    else None
                ),

            "mean_signal_hit":
                (
                    sum(
                        hit_scores
                    )
                    / len(
                        hit_scores
                    )
                    if hit_scores
                    else None
                ),

            "median_signal_error":
                _median(
                    error_scores
                ),

            "median_signal_hit":
                _median(
                    hit_scores
                ),

            "descriptive_rank_quartiles":
                descriptive_risk_quartiles(
                    rows
                ),

            "quartiles_are_routing_thresholds":
                False,

            "threshold_fitted":
                False,
        },

        "evidence": {
            "candidate_rows":
                len(
                    candidates
                ),

            "settlement_rows":
                len(
                    settlements
                ),

            "matched_rows":
                matched,

            "scored_settled_rows":
                len(
                    rows
                ),

            "join_keys":
                list(
                    join_keys
                ),

            "files": [
                candidate_path,
                settlement_path,
            ],
        },
    }


def adapt_m16g():
    return risk_signal_adapter(
        candidate_path=(
            "artifacts/model_arena/"
            "m16g_1x2_fragility_shadow_v1/"
            "prospective_candidates.jsonl"
        ),
        settlement_path=(
            "artifacts/model_arena/"
            "m16g_1x2_fragility_shadow_v1/"
            "prospective_settlements.jsonl"
        ),
        signal_key=(
            "primary_fragility_score"
        ),
        join_keys=(
            "prediction_snapshot_id",
        ),
        adapter_name=(
            "M16G_RISK_STRATIFICATION"
        ),
    )


def adapt_m16l():
    return risk_signal_adapter(
        candidate_path=(
            "artifacts/model_arena/"
            "m16l_temporal_market_movement_shadow_v1/"
            "prospective_candidates.jsonl"
        ),
        settlement_path=(
            "artifacts/model_arena/"
            "m16l_temporal_market_movement_shadow_v1/"
            "prospective_settlements.jsonl"
        ),
        signal_key=(
            "adverse_move_t24_t6"
        ),
        join_keys=(
            "match_id",
        ),
        adapter_name=(
            "M16L_RISK_STRATIFICATION"
        ),
    )


# ============================================================
# TRANCHE B — CROSS-MARKET PORTFOLIO
# ============================================================

def _consistent_market_map(
    rows,
    *,
    outcome_key,
    hit_key="hit",
):
    """
    Build (match_id, outcome) -> settlement.

    Duplicate source rows are allowed only if their hit value is
    semantically identical. This protects the portfolio audit
    from silently selecting one conflicting settlement.
    """

    result = {}

    for row in rows:

        match_id = row.get(
            "match_id"
        )

        outcome = row.get(
            outcome_key
        )

        if (
            match_id is None
            or outcome is None
        ):
            continue

        key = (
            str(
                match_id
            ),
            str(
                outcome
            ).upper(),
        )

        hit = safe_bool(
            row.get(
                hit_key
            )
        )

        if key in result:

            previous_hit = safe_bool(
                result[
                    key
                ].get(
                    hit_key
                )
            )

            if (
                previous_hit is not None
                and hit is not None
                and previous_hit != hit
            ):
                raise RuntimeError(
                    "Conflicting market settlement "
                    f"for {key}"
                )

            continue

        result[
            key
        ] = row

    return result


def portfolio_outcome_maps():
    one_x_two_path = (
        "artifacts/model_arena/"
        "candidate_outcome_v2/"
        "settlements.jsonl"
    )

    btts_path = (
        "artifacts/model_arena/"
        "btts_m13_v1/"
        "prospective_settlements.jsonl"
    )

    dc_path = (
        "artifacts/model_arena/"
        "double_chance_m15_v1/"
        "m15_prospective_settlements.jsonl"
    )

    one_x_two_rows = load_jsonl(
        one_x_two_path
    )

    btts_rows = load_jsonl(
        btts_path
    )

    dc_rows = load_jsonl(
        dc_path
    )

    return {
        "1X2":
            _consistent_market_map(
                one_x_two_rows,
                outcome_key=(
                    "outcome_key"
                ),
            ),

        "BTTS":
            _consistent_market_map(
                btts_rows,
                outcome_key=(
                    "outcome"
                ),
            ),

        "DOUBLE_CHANCE":
            _consistent_market_map(
                dc_rows,
                outcome_key=(
                    "outcome"
                ),
            ),

        "_files": {
            "1X2":
                one_x_two_path,

            "BTTS":
                btts_path,

            "DOUBLE_CHANCE":
                dc_path,
        },

        "_row_counts": {
            "1X2":
                len(
                    one_x_two_rows
                ),

            "BTTS":
                len(
                    btts_rows
                ),

            "DOUBLE_CHANCE":
                len(
                    dc_rows
                ),
        },
    }


def portfolio_selection_adapter(
    *,
    selection_path,
    adapter_name,
    group_with_arm,
):
    selections = load_jsonl(
        selection_path
    )

    maps = (
        portfolio_outcome_maps()
    )

    records = []

    resolution_counts = Counter()

    market_records = defaultdict(
        list
    )

    arm_records = defaultdict(
        list
    )

    for selection in selections:

        market = str(
            selection.get(
                "market",
                ""
            )
        ).upper()

        outcome = str(
            selection.get(
                "outcome",
                ""
            )
        ).upper()

        match_id = selection.get(
            "match_id"
        )

        policy = str(
            selection.get(
                "policy",
                "ALL",
            )
        )

        arm = selection.get(
            "arm"
        )

        if (
            group_with_arm
            and arm is not None
        ):
            group = (
                f"{arm}::{policy}"
            )

        else:
            group = policy

        source_map = maps.get(
            market
        )

        settlement = None

        if (
            source_map is not None
            and match_id is not None
            and outcome
        ):

            settlement = source_map.get(
                (
                    str(
                        match_id
                    ),
                    outcome,
                )
            )

        correct = (
            safe_bool(
                settlement.get(
                    "hit"
                )
            )
            if settlement is not None
            else None
        )

        if settlement is not None:
            resolution_counts[
                f"RESOLVED::{market}"
            ] += 1
        else:
            resolution_counts[
                f"UNRESOLVED::{market or 'UNKNOWN'}"
            ] += 1

        odds = safe_float(
            selection.get(
                "frozen_odds"
            )
        )

        if (
            odds is not None
            and odds <= 1.0
        ):
            odds = None

        probability = safe_float(
            selection.get(
                "probability"
            )
        )

        row = {
            "group":
                group,

            "correct":
                correct,

            "void":
                False,

            "odds":
                odds,

            "probability":
                probability,

            "day":
                (
                    selection.get(
                        "local_date"
                    )
                    or parse_day(
                        selection.get(
                            "kickoff"
                        )
                    )
                ),

            "side":
                (
                    f"{market}:{outcome}"
                    if market
                    else outcome
                ),
        }

        records.append(
            row
        )

        market_records[
            market
        ].append(
            row
        )

        if arm is not None:
            arm_records[
                str(
                    arm
                )
            ].append(
                row
            )

    by_policy = grouped_metrics(
        records
    )

    by_market = {
        market:
            performance_metrics(
                values
            )
        for market, values
        in sorted(
            market_records.items()
        )
    }

    by_arm = {
        arm:
            performance_metrics(
                values
            )
        for arm, values
        in sorted(
            arm_records.items()
        )
    }

    overall = performance_metrics(
        records
    )

    return {
        "state":
            (
                TYPED_READY
                if overall[
                    "settled_n"
                ]
                > 0
                else ZERO_SETTLED
            ),

        "adapter":
            adapter_name,

        "metric_family":
            "CROSS_MARKET_SELECTION_PERFORMANCE",

        "metrics": {
            "overall":
                overall,

            "by_policy":
                by_policy,

            "by_market":
                by_market,

            "by_arm":
                by_arm,

            "cross_market_pooling_for_model_comparison":
                False,
        },

        "evidence": {
            "selection_rows":
                len(
                    selections
                ),

            "source_settlement_rows":
                maps[
                    "_row_counts"
                ],

            "resolution_counts":
                dict(
                    sorted(
                        resolution_counts.items()
                    )
                ),

            "selection_file":
                selection_path,

            "source_settlement_files":
                maps[
                    "_files"
                ],

            "resolution_identity":
                [
                    "market",
                    "match_id",
                    "outcome",
                ],
        },

        "notes": [
            (
                "Portfolio outcome is resolved from the "
                "frozen source-market settlement ledger."
            ),
            (
                "1X2 -> Candidate Outcome v2; "
                "BTTS -> M13; DOUBLE_CHANCE -> M15."
            ),
            (
                "No market is re-scored and no threshold "
                "is fitted by the audit."
            ),
        ],
    }


def adapt_cross_market_v1():
    return portfolio_selection_adapter(
        selection_path=(
            "artifacts/model_arena/"
            "cross_market_portfolio_v1/"
            "prospective_daily_selections.jsonl"
        ),
        adapter_name=(
            "CROSS_MARKET_V1_SOURCE_SETTLEMENT"
        ),
        group_with_arm=False,
    )


def adapt_cross_market_v2():
    return portfolio_selection_adapter(
        selection_path=(
            "artifacts/model_arena/"
            "cross_market_portfolio_v2/"
            "prospective_daily_selections.jsonl"
        ),
        adapter_name=(
            "CROSS_MARKET_V2_SOURCE_SETTLEMENT"
        ),
        group_with_arm=True,
    )


# ============================================================
# TRANCHE B — DRAW SHIELD
# ============================================================

def adapt_draw_shield_m16():
    report_path = (
        "artifacts/model_arena/"
        "draw_shield_m16_v1/"
        "m16_draw_shield_report.json"
    )

    report = load_json(
        report_path
    )

    required = (
        "overall",
        "shield_only_subset",
        "draw_rescue",
        "top_k",
        "counts",
    )

    missing = [
        key
        for key in required
        if key not in report
    ]

    if missing:
        raise RuntimeError(
            "M16 Draw Shield report contract missing: "
            f"{missing}"
        )

    return {
        "state":
            TYPED_READY,

        "adapter":
            "DRAW_SHIELD_M16_REPORT",

        "metric_family":
            "COMPARATIVE_RISK_RESCUE",

        "metrics": {
            "overall":
                report[
                    "overall"
                ],

            "shield_only_subset":
                report[
                    "shield_only_subset"
                ],

            "draw_rescue":
                report[
                    "draw_rescue"
                ],

            "top_k":
                report[
                    "top_k"
                ],

            "by_original_outcome":
                report.get(
                    "by_original_outcome",
                    {},
                ),
        },

        "evidence": {
            "report_file":
                report_path,

            "counts":
                report[
                    "counts"
                ],

            "data_quality":
                report.get(
                    "data_quality",
                    {},
                ),

            "hard_minimum_dc_odds":
                report.get(
                    "hard_minimum_dc_odds"
                ),

            "report_is_authoritative":
                True,
        },

        "notes": [
            (
                "Frozen experiment report is treated as "
                "the canonical comparative endpoint."
            ),
            (
                "Audit does not reconstruct or refit "
                "the Draw Shield transformation."
            ),
        ],
    }


def adapt_draw_shield_m16b():
    report_path = (
        "artifacts/model_arena/"
        "draw_shield_m16b_v1/"
        "m16b_report.json"
    )

    report = load_json(
        report_path
    )

    groups = report.get(
        "groups"
    )

    counts = report.get(
        "counts"
    )

    if not isinstance(
        groups,
        dict,
    ):
        raise RuntimeError(
            "M16B Draw Shield report groups missing"
        )

    if not isinstance(
        counts,
        dict,
    ):
        raise RuntimeError(
            "M16B Draw Shield report counts missing"
        )

    return {
        "state":
            TYPED_READY,

        "adapter":
            "DRAW_SHIELD_M16B_REPORT",

        "metric_family":
            "COMPARATIVE_RISK_RESCUE",

        "metrics": {
            "groups":
                groups,

            "group_count":
                len(
                    groups
                ),
        },

        "evidence": {
            "report_file":
                report_path,

            "counts":
                counts,

            "data_quality":
                report.get(
                    "data_quality",
                    {},
                ),

            "hard_minimum_dc_odds":
                report.get(
                    "hard_minimum_dc_odds"
                ),

            "report_is_authoritative":
                True,
        },

        "notes": [
            (
                "M16B group board is preserved verbatim "
                "from the canonical experiment report."
            ),
            (
                "No post-hoc policy or threshold is created."
            ),
        ],
    }


# ============================================================
# DISPATCH
# ============================================================

EXPLICIT_ADAPTERS = {
    # Tranche A
    "BTTS_M13_V1":
        adapt_m13,

    "TOTALS_M14_V1":
        adapt_m14,

    "DOUBLE_CHANCE_M15_V1":
        adapt_m15,

    "M16D":
        adapt_m16d,

    "M17C":
        adapt_m17c,

    "M17D":
        adapt_m17d,

    "V091":
        adapt_v091,

    "PREDICTABILITY_SHADOW_ROUTER_V01":
        adapt_router_v01,

    "TELEGRAM_SELECTOR_ARENA_V1":
        adapt_telegram_selector,

    # Tranche B — risk
    "M16G":
        adapt_m16g,

    "M16L":
        adapt_m16l,

    # Tranche B — portfolio
    "CROSS_MARKET_PORTFOLIO_V1":
        adapt_cross_market_v1,

    "CROSS_MARKET_PORTFOLIO_V2":
        adapt_cross_market_v2,

    # Tranche B — comparative rescue
    "DRAW_SHIELD_M16_V1":
        adapt_draw_shield_m16,

    "DRAW_SHIELD_M16B_V1":
        adapt_draw_shield_m16b,
}


def audit_unit(
    unit,
):
    identifier = unit[
        "analysis_unit_id"
    ]

    if not unit[
        "predictive_performance_applicable"
    ]:
        result = (
            non_predictive_adapter(
                unit
            )
        )

    elif identifier in EXPLICIT_ADAPTERS:

        result = (
            EXPLICIT_ADAPTERS[
                identifier
            ]()
        )

    else:

        result = {
            "state":
                NEEDS_TYPED_ADAPTER,

            "adapter":
                None,

            "metric_family":
                unit[
                    "performance_semantics"
                ],

            "metrics":
                {},

            "evidence": {},

            "notes": [
                (
                    "No typed adapter implemented through "
                    "Tranche B. Raw generic accuracy is "
                    "not substituted."
                )
            ],
        }

    return {
        "analysis_unit_id":
            identifier,

        "unit_role":
            unit[
                "unit_role"
            ],

        "typed_adapter_family":
            unit[
                "typed_adapter_family"
            ],

        "scientific_status":
            unit.get(
                "scientific_status"
            ),

        **result,
    }


# ============================================================
# FULL AUDIT
# ============================================================

def build_typed_performance_audit():
    role_contract = (
        load_role_contract()
    )

    units = role_contract[
        "hardened_analysis_units"
    ]

    reports = [
        audit_unit(
            unit
        )
        for unit in units
    ]

    state_counts = Counter(
        row[
            "state"
        ]
        for row in reports
    )

    adapter_counts = Counter(
        row[
            "adapter"
        ]
        or "NONE"
        for row in reports
    )

    ready = [
        row
        for row in reports
        if row[
            "state"
        ]
        == TYPED_READY
    ]

    non_predictive = [
        row
        for row in reports
        if row[
            "state"
        ]
        == NON_PREDICTIVE_READY
    ]

    backlog = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "state"
        ]
        == NEEDS_TYPED_ADAPTER
    ]

    zero = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "state"
        ]
        == ZERO_SETTLED
    ]

    official_source = (
        repo_root()
        / SOURCE_ROLE_PATH
    )

    payload = {
        "schema_version":
            SCHEMA_VERSION,

        "audit_version":
            AUDIT_VERSION,

        "pass":
            PASS_NAME,

        "generated_at":
            datetime.now(
                dt_timezone.utc
            ).isoformat(),

        "input_contract": {
            "hardened_units":
                len(
                    units
                ),

            "official_v1_4_path":
                str(
                    SOURCE_ROLE_PATH
                ),

            "official_v1_4_sha256":
                sha256_file(
                    official_source
                ),

            "role_contract_sha256":
                role_contract[
                    "role_contract_sha256"
                ],
        },

        "summary": {
            "analysis_units":
                len(
                    reports
                ),

            "typed_ready":
                len(
                    ready
                ),

            "non_predictive_ready":
                len(
                    non_predictive
                ),

            "needs_typed_adapter":
                len(
                    backlog
                ),

            "zero_settled":
                len(
                    zero
                ),

            "state_counts":
                dict(
                    sorted(
                        state_counts.items()
                    )
                ),

            "adapter_counts":
                dict(
                    sorted(
                        adapter_counts.items()
                    )
                ),
        },

        "units":
            reports,

        "adapter_backlog":
            sorted(
                backlog
            ),

        "zero_settled":
            sorted(
                zero
            ),

        "scientific_guard": {
            "roles_respected":
                True,

            "raw_accuracy_for_risk_signal":
                False,

            "non_predictive_units_excluded_from_accuracy":
                True,

            "cross_unit_accuracy_calculated":
                False,

            "cross_market_pooling":
                False,

            "thresholds_fitted":
                False,

            "scientific_status_changed":
                False,

            "evidence_registry_changed":
                False,

            "product_policy_changed":
                False,

            "automatic_model_promotion":
                False,
        },
    }

    unsigned = dict(
        payload
    )

    payload[
        "pass_b2_sha256"
    ] = sha256_payload(
        unsigned
    )

    return payload


def text_report(
    payload,
):
    summary = payload[
        "summary"
    ]

    lines = [
        "=" * 150,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TYPED PERFORMANCE ADAPTERS / TRANCHE B",
        "=" * 150,
        (
            "ROLE-AWARE / NO UNIVERSAL ACCURACY / "
            "NO THRESHOLD FITTING / NO AUTO PROMOTION"
        ),
        "",
        (
            "Pass B.2 SHA256: "
            + payload[
                "pass_b2_sha256"
            ]
        ),
        (
            "Analysis units: "
            f"{summary['analysis_units']}"
        ),
        (
            "Typed ready: "
            f"{summary['typed_ready']}"
        ),
        (
            "Non-predictive ready: "
            f"{summary['non_predictive_ready']}"
        ),
        (
            "Needs typed adapter: "
            f"{summary['needs_typed_adapter']}"
        ),
        (
            "Zero settled: "
            f"{summary['zero_settled']}"
        ),
        "",
        "UNIT BOARD",
        "-" * 150,
        (
            "UNIT                                             "
            "ROLE                          "
            "STATE                    "
            "ADAPTER"
        ),
    ]

    for row in payload[
        "units"
    ]:
        lines.append(
            f"{row['analysis_unit_id']:<49}"
            f"{row['unit_role']:<30}"
            f"{row['state']:<25}"
            f"{str(row['adapter'] or '-')}"
        )

    lines.extend([
        "",
        "ADAPTER BACKLOG",
        "-" * 150,
    ])

    if payload[
        "adapter_backlog"
    ]:
        lines.extend(
            payload[
                "adapter_backlog"
            ]
        )
    else:
        lines.append(
            "NONE"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 150,
        "Risk signals are NOT evaluated by raw accuracy.",
        "Non-predictive units are NOT assigned betting performance.",
        "No cross-unit aggregate accuracy.",
        "No thresholds fitted.",
        "No scientific statuses changed.",
        "No product policy changed.",
        "No automatic promotion.",
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


def write_typed_report(
    payload,
):
    root = (
        repo_root()
        / OUTPUT_ROOT
    )

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    json_path = (
        root
        / "typed_performance.json"
    )

    text_path = (
        root
        / "typed_performance.txt"
    )

    backlog_path = (
        root
        / "typed_adapter_backlog.json"
    )

    json_path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    text_path.write_text(
        text_report(
            payload
        ),
        encoding="utf-8",
    )

    backlog_path.write_text(
        json.dumps(
            {
                "needs_typed_adapter":
                    payload[
                        "adapter_backlog"
                    ],

                "zero_settled":
                    payload[
                        "zero_settled"
                    ],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    return (
        json_path,
        text_path,
        backlog_path,
    )
