from __future__ import annotations

import hashlib
import itertools
import math

from django.db import IntegrityError, transaction
from django.utils import timezone

from predictions.models import (
    MagicscoreExpressLeg,
    MagicscoreExpressPick,
    MagicscorePredictionSnapshot,
)
from predictions.services.magicscore_v091.constants import (
    MODEL_VERSION,
)
from predictions.services.official_picks import (
    MAX_ODDS_AGE_HOURS,
    extract_match_winner_consensus,
    latest_pre_prediction_odds,
    model_probability,
)


SELECTION_VERSION = (
    MagicscoreExpressPick.SELECTION_VERSION_V1
)

SNAPSHOT_LABEL = "PROSPECTIVE"

MIN_LEG_ODDS = 1.15
MAX_LEG_ODDS = 1.40

MIN_COMBINED_ODDS = 1.40

# Positive raw bookmaker EV is mandatory.
MIN_LEG_EXPECTED_VALUE = 0.0

MAX_EXPRESSES_PER_RUN = 3


def evaluate_express_leg(snapshot, *, now=None):
    now = now or timezone.now()

    if snapshot.snapshot_label.upper() != SNAPSHOT_LABEL:
        return {
            "eligible": False,
            "reason": "not_prospective",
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

    if snapshot.generated_at > now:
        return {
            "eligible": False,
            "reason": "future_prediction_timestamp",
        }

    if not snapshot.high_confidence:
        return {
            "eligible": False,
            "reason": "not_high_confidence",
        }

    probability = model_probability(snapshot)

    if (
        probability is None
        or not math.isfinite(probability)
        or probability <= 0.0
        or probability > 1.0
    ):
        return {
            "eligible": False,
            "reason": "invalid_model_probability",
        }

    odds_snapshot = latest_pre_prediction_odds(
        snapshot
    )

    if odds_snapshot is None:
        return {
            "eligible": False,
            "reason": "no_pre_prediction_odds",
        }

    odds_age_hours = (
        snapshot.generated_at
        - odds_snapshot.captured_at
    ).total_seconds() / 3600.0

    if odds_age_hours < 0:
        return {
            "eligible": False,
            "reason": "odds_after_prediction",
        }

    if odds_age_hours > MAX_ODDS_AGE_HOURS:
        return {
            "eligible": False,
            "reason": "stale_odds",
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

    odds = consensus["odds"][outcome]

    market_probability = (
        consensus["fair_probability"][outcome]
    )

    edge = probability - market_probability

    expected_value = probability * odds - 1.0

    if odds < MIN_LEG_ODDS:
        return {
            "eligible": False,
            "reason": "odds_below_express_min",
            "odds": odds,
            "expected_value": expected_value,
        }

    if odds >= MAX_LEG_ODDS:
        return {
            "eligible": False,
            "reason": "single_pick_range",
            "odds": odds,
            "expected_value": expected_value,
        }

    if edge <= 0:
        return {
            "eligible": False,
            "reason": "non_positive_edge",
            "edge": edge,
            "expected_value": expected_value,
        }

    if expected_value <= MIN_LEG_EXPECTED_VALUE:
        return {
            "eligible": False,
            "reason": "non_positive_ev",
            "edge": edge,
            "expected_value": expected_value,
        }

    return {
        "eligible": True,
        "reason": "eligible",
        "prediction_snapshot": snapshot,
        "odds_snapshot": odds_snapshot,
        "match_id": snapshot.match_id,
        "selected_outcome": outcome,
        "model_probability": probability,
        "bookmaker_odds": odds,
        "market_fair_probability": (
            market_probability
        ),
        "edge": edge,
        "expected_value": expected_value,
        "bookmaker_count": (
            consensus["bookmaker_count"]
        ),
        "odds_age_hours": odds_age_hours,
    }


def _pair_fingerprint(first, second):
    snapshot_ids = sorted(
        [
            first["prediction_snapshot"].pk,
            second["prediction_snapshot"].pk,
        ]
    )

    raw = (
        f"{SELECTION_VERSION}:"
        f"{snapshot_ids[0]}:"
        f"{snapshot_ids[1]}"
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


def build_pairs(candidates):
    pairs = []

    for first, second in itertools.combinations(
        candidates,
        2,
    ):
        if first["match_id"] == second["match_id"]:
            continue

        combined_odds = (
            first["bookmaker_odds"]
            * second["bookmaker_odds"]
        )

        if combined_odds < MIN_COMBINED_ODDS:
            continue

        # v1 uses the simple cross-match independence
        # approximation. We store this explicitly as
        # an estimate rather than claiming certainty.
        combined_probability = (
            first["model_probability"]
            * second["model_probability"]
        )

        combined_ev = (
            combined_probability
            * combined_odds
            - 1.0
        )

        if combined_ev <= 0:
            continue

        pairs.append(
            {
                "first": first,
                "second": second,
                "combined_odds": combined_odds,
                "combined_model_probability": (
                    combined_probability
                ),
                "combined_expected_value": (
                    combined_ev
                ),
                "fingerprint": _pair_fingerprint(
                    first,
                    second,
                ),
            }
        )

    # Product priority:
    # 1. highest estimated chance that the whole express wins
    # 2. highest EV
    # 3. higher combined odds
    # 4. deterministic snapshot IDs
    pairs.sort(
        key=lambda pair: (
            -pair[
                "combined_model_probability"
            ],
            -pair[
                "combined_expected_value"
            ],
            -pair["combined_odds"],
            pair["first"][
                "prediction_snapshot"
            ].pk,
            pair["second"][
                "prediction_snapshot"
            ].pk,
        )
    )

    return pairs


def choose_non_overlapping_pairs(
    pairs,
    *,
    max_picks=MAX_EXPRESSES_PER_RUN,
):
    selected = []
    used_snapshot_ids = set()

    for pair in pairs:
        first_id = (
            pair["first"][
                "prediction_snapshot"
            ].pk
        )

        second_id = (
            pair["second"][
                "prediction_snapshot"
            ].pk
        )

        if (
            first_id in used_snapshot_ids
            or second_id in used_snapshot_ids
        ):
            continue

        selected.append(pair)

        used_snapshot_ids.update(
            [first_id, second_id]
        )

        if len(selected) >= max_picks:
            break

    return selected


def select_express_picks(
    *,
    commit=False,
    now=None,
    max_picks=MAX_EXPRESSES_PER_RUN,
):
    now = now or timezone.now()

    used_snapshot_ids = set(
        MagicscoreExpressLeg.objects
        .filter(
            selection_version=SELECTION_VERSION,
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
            kickoff__gt=now,
            generated_at__lte=now,
            settlement_status=(
                MagicscorePredictionSnapshot
                .SettlementStatus
                .PENDING
            ),
        )
        .exclude(pk__in=used_snapshot_ids)
        .select_related("match")
        .order_by(
            "kickoff",
            "match_id",
            "pk",
        )
    )

    reasons = {}
    candidates = []

    for snapshot in snapshots:
        result = evaluate_express_leg(
            snapshot,
            now=now,
        )

        reason = result["reason"]

        reasons[reason] = (
            reasons.get(reason, 0) + 1
        )

        if result["eligible"]:
            candidates.append(result)

    all_pairs = build_pairs(candidates)

    selected_pairs = (
        choose_non_overlapping_pairs(
            all_pairs,
            max_picks=max_picks,
        )
    )

    created = []

    if commit:
        for pair in selected_pairs:
            try:
                with transaction.atomic():
                    express, was_created = (
                        MagicscoreExpressPick
                        .objects
                        .get_or_create(
                            fingerprint=(
                                pair["fingerprint"]
                            ),
                            defaults={
                                "selection_version":
                                    SELECTION_VERSION,
                                "leg_count": 2,
                                "combined_odds":
                                    pair[
                                        "combined_odds"
                                    ],
                                "combined_model_probability":
                                    pair[
                                        "combined_model_probability"
                                    ],
                                "combined_expected_value":
                                    pair[
                                        "combined_expected_value"
                                    ],
                                "selected_at": now,
                                "metadata": {
                                    "leg_odds_range":
                                        [
                                            MIN_LEG_ODDS,
                                            MAX_LEG_ODDS,
                                        ],
                                    "min_combined_odds":
                                        MIN_COMBINED_ODDS,
                                    "probability_method":
                                        (
                                            "product_of_"
                                            "cross_match_"
                                            "model_probabilities"
                                        ),
                                },
                            },
                        )
                    )

                    if not was_created:
                        continue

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
                                SELECTION_VERSION
                            ),
                            match_id=leg["match_id"],
                            prediction_snapshot=(
                                leg[
                                    "prediction_snapshot"
                                ]
                            ),
                            odds_snapshot=(
                                leg["odds_snapshot"]
                            ),
                            selected_outcome=(
                                leg["selected_outcome"]
                            ),
                            model_probability=(
                                leg[
                                    "model_probability"
                                ]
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
                                "odds_age_hours":
                                    leg[
                                        "odds_age_hours"
                                    ],
                                "market":
                                    "Match Winner",
                                "market_id": 1,
                            },
                        )

                    created.append(express)

            except IntegrityError:
                continue

    return {
        "scanned": snapshots.count(),
        "reasons": dict(
            sorted(reasons.items())
        ),
        "candidates": candidates,
        "all_pairs": all_pairs,
        "selected_pairs": selected_pairs,
        "created": created,
    }
