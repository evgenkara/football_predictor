from __future__ import annotations

import hashlib
from collections import defaultdict
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.utils import timezone

from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscoreExpressLeg,
    MagicscoreExpressPick,
    MagicscorePredictionSnapshot,
    MagicscoreSingleShadowPick,
)
from predictions.services.magicscore_v091.constants import (
    MODEL_VERSION,
)
from predictions.services.official_picks import (
    extract_match_winner_consensus,
    model_probability,
)


SNAPSHOT_LABEL = "PROSPECTIVE"

TIMEZONE_NAME = "Europe/Kyiv"
TIMEZONE = ZoneInfo(TIMEZONE_NAME)

MIN_ODDS = 1.40

STRATEGIES = {
    "MSX060": {
        "selection_version": (
            "express_1x2_shadow_060_v1"
        ),
        "single_selection_version": None,
        "min_confidence": 0.60,
        "max_confidence": None,
        "market_draw_max": None,
        "allowed_outcomes": None,
    },
    "MSX065": {
        "selection_version": (
            "express_1x2_shadow_065_v1"
        ),
        "single_selection_version": None,
        "min_confidence": 0.65,
        "max_confidence": None,
        "market_draw_max": None,
        "allowed_outcomes": None,
    },
    "MSX6570": {
        "selection_version": (
            "express_1x2_shadow_065_070_v1"
        ),
        "single_selection_version": (
            "single_1x2_shadow_065_070_v1"
        ),
        "min_confidence": 0.65,
        "max_confidence": 0.70,
        "market_draw_max": None,
        "allowed_outcomes": ("H", "A"),
    },
    "MSX6570D": {
        "selection_version": (
            "express_1x2_shadow_065_070_draw027_v1"
        ),
        "single_selection_version": (
            "single_1x2_shadow_065_070_draw027_v1"
        ),
        "min_confidence": 0.65,
        "max_confidence": 0.70,
        "market_draw_max": 0.27,
        "allowed_outcomes": ("H", "A"),
    },
}


def _fingerprint(
    selection_version,
    first,
    second,
):
    ids = sorted(
        [
            first["prediction_snapshot"].pk,
            second["prediction_snapshot"].pk,
        ]
    )

    raw = (
        f"{selection_version}:"
        f"{ids[0]}:"
        f"{ids[1]}"
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


def evaluate_shadow_leg(
    snapshot,
    *,
    now,
    min_confidence,
    max_confidence=None,
    market_draw_max=None,
    allowed_outcomes=None,
):
    if snapshot.snapshot_label.upper() != SNAPSHOT_LABEL:
        return {
            "eligible": False,
            "reason": "not_prospective",
        }

    if snapshot.generated_at > now:
        return {
            "eligible": False,
            "reason": "future_prediction",
        }

    if snapshot.generated_at >= snapshot.kickoff:
        return {
            "eligible": False,
            "reason": "prediction_after_kickoff",
        }

    if snapshot.data_cutoff >= snapshot.kickoff:
        return {
            "eligible": False,
            "reason": "data_cutoff_after_kickoff",
        }

    if snapshot.kickoff <= now:
        return {
            "eligible": False,
            "reason": "already_started",
        }

    if snapshot.confidence < min_confidence:
        return {
            "eligible": False,
            "reason": "confidence_below_threshold",
        }

    if (
        max_confidence is not None
        and snapshot.confidence >= max_confidence
    ):
        return {
            "eligible": False,
            "reason": "confidence_above_threshold",
        }

    if (
        allowed_outcomes is not None
        and snapshot.predicted_outcome
        not in allowed_outcomes
    ):
        return {
            "eligible": False,
            "reason": "outcome_not_allowed",
        }

    probability = model_probability(snapshot)

    if probability is None:
        return {
            "eligible": False,
            "reason": "no_model_probability",
        }

    odds_snapshot = (
        ApiFootballOddsSnapshot.objects
        .filter(
            snapshot_label="T24",
            match_id=snapshot.match_id,
            available=True,
            captured_at__lte=now,
            captured_at__lt=snapshot.kickoff,
        )
        .order_by("-captured_at")
        .first()
    )

    if odds_snapshot is None:
        return {
            "eligible": False,
            "reason": "no_available_odds",
        }

    consensus = extract_match_winner_consensus(
        odds_snapshot
    )

    if consensus is None:
        return {
            "eligible": False,
            "reason": "no_complete_1x2_market",
        }

    outcome = snapshot.predicted_outcome

    fair_probabilities = consensus[
        "fair_probability"
    ]

    if "D" not in fair_probabilities:
        return {
            "eligible": False,
            "reason": "draw_missing_from_market",
        }

    market_draw_probability = float(
        fair_probabilities["D"]
    )

    model_draw_probability = float(
        snapshot.p_draw
    )

    market_minus_model_draw = (
        market_draw_probability
        - model_draw_probability
    )

    if (
        market_draw_max is not None
        and market_draw_probability
        >= market_draw_max
    ):
        return {
            "eligible": False,
            "reason": "market_draw_risk",
            "model_draw_probability":
                model_draw_probability,
            "market_draw_probability":
                market_draw_probability,
            "market_minus_model_draw":
                market_minus_model_draw,
        }

    if outcome not in consensus["odds"]:
        return {
            "eligible": False,
            "reason": "outcome_missing_from_market",
        }

    odds = float(
        consensus["odds"][outcome]
    )

    if odds < MIN_ODDS:
        return {
            "eligible": False,
            "reason": "odds_below_threshold",
            "odds": odds,
        }

    market_probability = float(
        fair_probabilities[outcome]
    )

    probability = float(probability)

    edge = probability - market_probability
    expected_value = probability * odds - 1.0

    available_at = max(
        snapshot.generated_at,
        odds_snapshot.captured_at,
    )

    if available_at > now:
        return {
            "eligible": False,
            "reason": "not_yet_available",
        }

    if available_at >= snapshot.kickoff:
        return {
            "eligible": False,
            "reason": "available_after_kickoff",
        }

    return {
        "eligible": True,
        "reason": "eligible",
        "prediction_snapshot": snapshot,
        "odds_snapshot": odds_snapshot,
        "match_id": snapshot.match_id,
        "kickoff": snapshot.kickoff,
        "available_at": available_at,
        "selected_outcome": outcome,
        "model_probability": probability,
        "bookmaker_odds": odds,
        "market_fair_probability": market_probability,
        "model_draw_probability":
            model_draw_probability,
        "market_draw_probability":
            market_draw_probability,
        "market_minus_model_draw":
            market_minus_model_draw,
        "edge": edge,
        "expected_value": expected_value,
        "bookmaker_count": (
            consensus["bookmaker_count"]
        ),
    }



def _create_single_shadow_pick(
    leg,
    *,
    strategy_name,
    strategy,
    now,
):
    selection_version = strategy.get(
        "single_selection_version"
    )

    if not selection_version:
        return None, False

    snapshot = leg["prediction_snapshot"]

    try:
        with transaction.atomic():
            single_pick, created = (
                MagicscoreSingleShadowPick.objects
                .get_or_create(
                    match_id=leg["match_id"],
                    selection_version=selection_version,
                    defaults={
                        "prediction_snapshot": snapshot,
                        "odds_snapshot":
                            leg["odds_snapshot"],
                        "selected_outcome":
                            leg["selected_outcome"],
                        "confidence":
                            float(snapshot.confidence),
                        "model_probability":
                            leg["model_probability"],
                        "bookmaker_odds":
                            leg["bookmaker_odds"],
                        "market_fair_probability":
                            leg[
                                "market_fair_probability"
                            ],
                        "edge": leg["edge"],
                        "expected_value":
                            leg["expected_value"],
                        "model_draw_probability":
                            leg[
                                "model_draw_probability"
                            ],
                        "market_draw_probability":
                            leg[
                                "market_draw_probability"
                            ],
                        "market_minus_model_draw":
                            leg[
                                "market_minus_model_draw"
                            ],
                        "bookmaker_count":
                            leg["bookmaker_count"],
                        "qualified_at": now,
                        "metadata": {
                            "shadow": True,
                            "strategy":
                                strategy_name,
                            "min_confidence":
                                strategy[
                                    "min_confidence"
                                ],
                            "max_confidence":
                                strategy.get(
                                    "max_confidence"
                                ),
                            "min_odds":
                                MIN_ODDS,
                            "market_draw_max":
                                strategy.get(
                                    "market_draw_max"
                                ),
                            "allowed_outcomes":
                                list(
                                    strategy.get(
                                        "allowed_outcomes"
                                    )
                                )
                                if strategy.get(
                                    "allowed_outcomes"
                                )
                                else None,
                            "candidate_available_at":
                                leg[
                                    "available_at"
                                ].isoformat(),
                            "prediction_generated_at":
                                snapshot.generated_at.isoformat(),
                            "odds_captured_at":
                                leg[
                                    "odds_snapshot"
                                ].captured_at.isoformat(),
                            "telegram_delivery":
                                False,
                        },
                    },
                )
            )

            return single_pick, created

    except IntegrityError:
        single_pick = (
            MagicscoreSingleShadowPick.objects
            .filter(
                match_id=leg["match_id"],
                selection_version=selection_version,
            )
            .first()
        )

        return single_pick, False


def _candidate_from_single_shadow_pick(
    single_pick,
):
    snapshot = single_pick.prediction_snapshot

    return {
        "eligible": True,
        "reason": "frozen_single",
        "single_shadow_pick": single_pick,
        "prediction_snapshot": snapshot,
        "odds_snapshot":
            single_pick.odds_snapshot,
        "match_id": single_pick.match_id,
        "kickoff": snapshot.kickoff,
        # A frozen leg cannot be considered usable before
        # the actual time at which we qualified it.
        "available_at":
            single_pick.qualified_at,
        "selected_outcome":
            single_pick.selected_outcome,
        "model_probability":
            float(
                single_pick.model_probability
            ),
        "bookmaker_odds":
            float(
                single_pick.bookmaker_odds
            ),
        "market_fair_probability":
            float(
                single_pick.market_fair_probability
            ),
        "model_draw_probability":
            float(
                single_pick.model_draw_probability
            ),
        "market_draw_probability":
            float(
                single_pick.market_draw_probability
            ),
        "market_minus_model_draw":
            float(
                single_pick.market_minus_model_draw
            ),
        "edge":
            float(single_pick.edge),
        "expected_value":
            float(single_pick.expected_value),
        "bookmaker_count":
            single_pick.bookmaker_count,
    }


def build_same_day_sequential_pairs(
    candidates,
    *,
    selection_version,
):
    by_day = defaultdict(list)

    for leg in candidates:
        local_day = (
            leg["kickoff"]
            .astimezone(TIMEZONE)
            .date()
        )

        by_day[local_day].append(leg)

    pairs = []

    for local_day in sorted(by_day):
        rows = sorted(
            by_day[local_day],
            key=lambda leg: (
                leg["available_at"],
                leg["prediction_snapshot"].pk,
            ),
        )

        for index in range(
            0,
            len(rows) - 1,
            2,
        ):
            first = rows[index]
            second = rows[index + 1]

            decision_at = max(
                first["available_at"],
                second["available_at"],
            )

            if decision_at >= first["kickoff"]:
                continue

            if decision_at >= second["kickoff"]:
                continue

            combined_odds = (
                first["bookmaker_odds"]
                * second["bookmaker_odds"]
            )

            combined_probability = (
                first["model_probability"]
                * second["model_probability"]
            )

            combined_expected_value = (
                combined_probability
                * combined_odds
                - 1.0
            )

            pairs.append(
                {
                    "local_day": local_day,
                    "decision_at": decision_at,
                    "first": first,
                    "second": second,
                    "combined_odds": combined_odds,
                    "combined_model_probability": (
                        combined_probability
                    ),
                    "combined_expected_value": (
                        combined_expected_value
                    ),
                    "fingerprint": _fingerprint(
                        selection_version,
                        first,
                        second,
                    ),
                }
            )

    return pairs


def _create_pair(
    pair,
    *,
    strategy_name,
    strategy,
    now,
):
    selection_version = (
        strategy["selection_version"]
    )

    try:
        with transaction.atomic():
            express, created = (
                MagicscoreExpressPick.objects
                .get_or_create(
                    fingerprint=pair["fingerprint"],
                    defaults={
                        "selection_version":
                            selection_version,
                        "leg_count": 2,
                        "combined_odds":
                            pair["combined_odds"],
                        "combined_model_probability":
                            pair[
                                "combined_model_probability"
                            ],
                        "combined_expected_value":
                            pair[
                                "combined_expected_value"
                            ],
                        "selected_at":
                            now,
                        "metadata": {
                            "shadow": True,
                            "strategy": strategy_name,
                            "strategy_version":
                                selection_version,
                            "min_confidence":
                                strategy[
                                    "min_confidence"
                                ],
                            "max_confidence":
                                strategy.get(
                                    "max_confidence"
                                ),
                            "market_draw_max":
                                strategy.get(
                                    "market_draw_max"
                                ),
                            "allowed_outcomes":
                                list(
                                    strategy.get(
                                        "allowed_outcomes"
                                    )
                                )
                                if strategy.get(
                                    "allowed_outcomes"
                                )
                                else None,
                            "min_leg_odds":
                                MIN_ODDS,
                            "pairing":
                                "same_day_sequential",
                            "timezone":
                                TIMEZONE_NAME,
                            "local_day":
                                str(
                                    pair["local_day"]
                                ),
                            "candidate_decision_at":
                                pair[
                                    "decision_at"
                                ].isoformat(),
                            "committed_at":
                                now.isoformat(),
                            "telegram_delivery":
                                False,
                        },
                    },
                )
            )

            if not created:
                return None

            for position, leg in enumerate(
                (
                    pair["first"],
                    pair["second"],
                ),
                start=1,
            ):
                MagicscoreExpressLeg.objects.create(
                    express_pick=express,
                    position=position,
                    selection_version=(
                        selection_version
                    ),
                    match_id=leg["match_id"],
                    prediction_snapshot=(
                        leg["prediction_snapshot"]
                    ),
                    odds_snapshot=(
                        leg["odds_snapshot"]
                    ),
                    selected_outcome=(
                        leg["selected_outcome"]
                    ),
                    model_probability=(
                        leg["model_probability"]
                    ),
                    bookmaker_odds=(
                        leg["bookmaker_odds"]
                    ),
                    market_fair_probability=(
                        leg[
                            "market_fair_probability"
                        ]
                    ),
                    edge=leg["edge"],
                    expected_value=(
                        leg["expected_value"]
                    ),
                    bookmaker_count=(
                        leg["bookmaker_count"]
                    ),
                    metadata={
                        "shadow": True,
                        "strategy":
                            strategy_name,
                        "available_at":
                            leg[
                                "available_at"
                            ].isoformat(),
                        "market":
                            "Match Winner",
                        "market_id": 1,
                        "model_p_draw":
                            leg[
                                "model_draw_probability"
                            ],
                        "market_p_draw":
                            leg[
                                "market_draw_probability"
                            ],
                        "market_minus_model_draw":
                            leg[
                                "market_minus_model_draw"
                            ],
                        "min_confidence":
                            strategy[
                                "min_confidence"
                            ],
                        "max_confidence":
                            strategy.get(
                                "max_confidence"
                            ),
                        "market_draw_max":
                            strategy.get(
                                "market_draw_max"
                            ),
                    },
                )

            return express

    except IntegrityError:
        return None


def select_shadow_expresses(
    *,
    commit=False,
    now=None,
):
    now = now or timezone.now()

    results = {}

    for strategy_name, strategy in (
        STRATEGIES.items()
    ):
        selection_version = (
            strategy["selection_version"]
        )

        used_snapshot_ids = set(
            MagicscoreExpressLeg.objects
            .filter(
                selection_version=(
                    selection_version
                ),
            )
            .values_list(
                "prediction_snapshot_id",
                flat=True,
            )
        )

        snapshots = (
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=MODEL_VERSION,
                snapshot_label__iexact=(
                    SNAPSHOT_LABEL
                ),
                settlement_status=(
                    MagicscorePredictionSnapshot
                    .SettlementStatus
                    .PENDING
                ),
                generated_at__lte=now,
                kickoff__gt=now,
                confidence__gte=(
                    strategy[
                        "min_confidence"
                    ]
                ),
            )
            .exclude(
                pk__in=used_snapshot_ids
            )
            .select_related("match")
            .order_by(
                "generated_at",
                "kickoff",
                "pk",
            )
        )

        max_confidence = strategy.get(
            "max_confidence"
        )

        if max_confidence is not None:
            snapshots = snapshots.filter(
                confidence__lt=max_confidence
            )

        reasons = {}
        evaluated_candidates = []

        for snapshot in snapshots:
            result = evaluate_shadow_leg(
                snapshot,
                now=now,
                min_confidence=(
                    strategy[
                        "min_confidence"
                    ]
                ),
                max_confidence=(
                    strategy.get(
                        "max_confidence"
                    )
                ),
                market_draw_max=(
                    strategy.get(
                        "market_draw_max"
                    )
                ),
                allowed_outcomes=(
                    strategy.get(
                        "allowed_outcomes"
                    )
                ),
            )

            reason = result["reason"]

            reasons[reason] = (
                reasons.get(reason, 0) + 1
            )

            if result["eligible"]:
                evaluated_candidates.append(
                    result
                )

        single_selection_version = (
            strategy.get(
                "single_selection_version"
            )
        )

        created_singles = []

        if single_selection_version:
            if commit:
                for leg in evaluated_candidates:
                    single_pick, created = (
                        _create_single_shadow_pick(
                            leg,
                            strategy_name=(
                                strategy_name
                            ),
                            strategy=strategy,
                            now=now,
                        )
                    )

                    if (
                        created
                        and single_pick is not None
                    ):
                        created_singles.append(
                            single_pick
                        )

            frozen_single_qs = (
                MagicscoreSingleShadowPick.objects
                .filter(
                    selection_version=(
                        single_selection_version
                    ),
                    prediction_snapshot__settlement_status=(
                        MagicscorePredictionSnapshot
                        .SettlementStatus
                        .PENDING
                    ),
                    prediction_snapshot__kickoff__gt=now,
                )
                .exclude(
                    prediction_snapshot_id__in=(
                        used_snapshot_ids
                    )
                )
                .select_related(
                    "prediction_snapshot",
                    "odds_snapshot",
                )
                .order_by(
                    "qualified_at",
                    "id",
                )
            )

            candidates = [
                _candidate_from_single_shadow_pick(
                    single_pick
                )
                for single_pick
                in frozen_single_qs
            ]

            # In PREVIEW mode also show currently qualifying
            # singles that have not yet been frozen.
            if not commit:
                seen_matches = {
                    leg["match_id"]
                    for leg in candidates
                }

                for leg in evaluated_candidates:
                    if (
                        leg["match_id"]
                        in seen_matches
                    ):
                        continue

                    candidates.append(leg)
                    seen_matches.add(
                        leg["match_id"]
                    )

        else:
            # Existing MSX060/MSX065 behaviour is deliberately
            # unchanged.
            candidates = evaluated_candidates

        pairs = (
            build_same_day_sequential_pairs(
                candidates,
                selection_version=(
                    selection_version
                ),
            )
        )

        created = []

        if commit:
            for pair in pairs:
                express = _create_pair(
                    pair,
                    strategy_name=(
                        strategy_name
                    ),
                    strategy=strategy,
                    now=now,
                )

                if express is not None:
                    created.append(express)

        results[strategy_name] = {
            "strategy": strategy,
            "scanned": snapshots.count(),
            "reasons": dict(
                sorted(reasons.items())
            ),
            "evaluated_candidates":
                evaluated_candidates,
            "single_selection_version":
                single_selection_version,
            "created_singles":
                created_singles,
            "candidates": candidates,
            "pairs": pairs,
            "created": created,
        }

    return {
        "now": now,
        "results": results,
    }
