from __future__ import annotations

import math
from collections import Counter

from django.db import IntegrityError, transaction
from django.utils import timezone

from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)

from predictions.services.magicscore_v091.constants import (
    MODEL_VERSION,
)

from predictions.services.official_picks import (
    MAX_ODDS_AGE_HOURS,
    MIN_ODDS,
    extract_match_winner_consensus,
    model_probability,
)


SELECTION_VERSION = OfficialPick.SELECTION_VERSION_V2

SNAPSHOT_LABEL = "PROSPECTIVE"

# Product threshold.
# This DOES NOT modify frozen Magicscore v0.9.1 HC threshold.
MIN_SIGNAL_CONFIDENCE = 0.650


SIGNAL_SOLID = "solid_signal"
SIGNAL_STRONG = "strong_signal"
SIGNAL_HIGH_CONFIDENCE = "high_confidence"


def signal_tier(snapshot):
    if snapshot.high_confidence:
        return SIGNAL_HIGH_CONFIDENCE

    probability = model_probability(snapshot)

    if probability >= 0.700:
        return SIGNAL_STRONG

    return SIGNAL_SOLID


def latest_pre_selection_odds(
    snapshot,
    *,
    now=None,
):
    """
    Return the latest available prematch odds known at selection time.

    V2 deliberately allows an odds snapshot captured AFTER the immutable
    prediction was generated. The prediction itself never changes.

    The odds must still be known before selection and before kickoff.
    """

    now = now or timezone.now()

    return (
        ApiFootballOddsSnapshot.objects
        .filter(
            snapshot_label="T24",
            match_id=snapshot.match_id,
            available=True,
            captured_at__lte=now,
            captured_at__lt=snapshot.kickoff,
        )
        .order_by(
            "-captured_at",
            "-pk",
        )
        .first()
    )


def evaluate_snapshot(
    snapshot,
    *,
    now=None,
):
    now = now or timezone.now()

    if (
        snapshot.snapshot_label.upper()
        != SNAPSHOT_LABEL
    ):
        return {
            "eligible": False,
            "reason": "not_prospective",
        }

    if (
        snapshot.generated_at
        >= snapshot.kickoff
    ):
        return {
            "eligible": False,
            "reason": "prediction_after_kickoff",
        }

    if (
        snapshot.data_cutoff
        >= snapshot.kickoff
    ):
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

    probability = model_probability(
        snapshot
    )

    if (
        probability is None
        or not math.isfinite(probability)
        or probability < 0.0
        or probability > 1.0
    ):
        return {
            "eligible": False,
            "reason": "invalid_model_probability",
        }

    if probability < MIN_SIGNAL_CONFIDENCE:
        return {
            "eligible": False,
            "reason": "confidence_below_min",
            "model_probability": probability,
        }

    odds_snapshot = (
        latest_pre_selection_odds(
            snapshot,
            now=now,
        )
    )

    if odds_snapshot is None:
        return {
            "eligible": False,
            "reason": "waiting_for_odds",
            "model_probability": probability,
            "signal_tier": signal_tier(
                snapshot
            ),
        }

    odds_age_hours = (
        now
        - odds_snapshot.captured_at
    ).total_seconds() / 3600.0

    if odds_age_hours < 0:
        return {
            "eligible": False,
            "reason": "future_odds_timestamp",
        }

    if (
        odds_age_hours
        > MAX_ODDS_AGE_HOURS
    ):
        return {
            "eligible": False,
            "reason": "stale_odds",
            "odds_age_hours": (
                odds_age_hours
            ),
        }

    consensus = (
        extract_match_winner_consensus(
            odds_snapshot
        )
    )

    if consensus is None:
        return {
            "eligible": False,
            "reason": "no_complete_1x2_market",
        }

    outcome = snapshot.predicted_outcome

    odds = consensus[
        "odds"
    ][outcome]

    market_probability = consensus[
        "fair_probability"
    ][outcome]

    edge = (
        probability
        - market_probability
    )

    if odds < MIN_ODDS:
        return {
            "eligible": False,
            "reason": "odds_below_min",
            "odds": odds,
        }

    if edge <= 0:
        return {
            "eligible": False,
            "reason": "non_positive_edge",
            "edge": edge,
        }

    tier = signal_tier(
        snapshot
    )

    captured_after_prediction = (
        odds_snapshot.captured_at
        > snapshot.generated_at
    )

    return {
        "eligible": True,
        "reason": "eligible",

        "prediction_snapshot": snapshot,
        "odds_snapshot": odds_snapshot,

        "selected_outcome": outcome,

        "model_probability": probability,
        "bookmaker_odds": odds,

        "market_fair_probability": (
            market_probability
        ),

        "edge": edge,

        "bookmaker_count": (
            consensus[
                "bookmaker_count"
            ]
        ),

        "odds_age_hours": (
            odds_age_hours
        ),

        "signal_tier": tier,

        "odds_captured_after_prediction": (
            captured_after_prediction
        ),
    }


def select_official_picks(
    *,
    commit=False,
    now=None,
):
    now = now or timezone.now()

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
        .select_related(
            "match"
        )
        .order_by(
            "kickoff",
            "match_id",
            "pk",
        )
    )

    reasons = Counter()

    eligible = []
    created = []

    for snapshot in snapshots:

        if (
            OfficialPick.objects
            .filter(
                match_id=(
                    snapshot.match_id
                ),
                selection_version=(
                    SELECTION_VERSION
                ),
            )
            .exists()
        ):
            reasons[
                "already_selected"
            ] += 1
            continue

        evaluation = (
            evaluate_snapshot(
                snapshot,
                now=now,
            )
        )

        reasons[
            evaluation["reason"]
        ] += 1

        if not evaluation["eligible"]:
            continue

        eligible.append(
            evaluation
        )

        if not commit:
            continue

        odds_snapshot = (
            evaluation[
                "odds_snapshot"
            ]
        )

        defaults = {
            "prediction_snapshot":
                snapshot,

            "odds_snapshot":
                odds_snapshot,

            "selected_outcome":
                evaluation[
                    "selected_outcome"
                ],

            "model_probability":
                evaluation[
                    "model_probability"
                ],

            "bookmaker_odds":
                evaluation[
                    "bookmaker_odds"
                ],

            "market_fair_probability":
                evaluation[
                    "market_fair_probability"
                ],

            "edge":
                evaluation[
                    "edge"
                ],

            "bookmaker_count":
                evaluation[
                    "bookmaker_count"
                ],

            "min_odds":
                MIN_ODDS,

            "max_odds_age_hours":
                MAX_ODDS_AGE_HOURS,

            "selected_at":
                now,

            "metadata": {
                "signal_tier":
                    evaluation[
                        "signal_tier"
                    ],

                "odds_age_hours_at_selection":
                    evaluation[
                        "odds_age_hours"
                    ],

                "odds_captured_after_prediction":
                    evaluation[
                        "odds_captured_after_prediction"
                    ],

                "prediction_generated_at":
                    snapshot
                    .generated_at
                    .isoformat(),

                "odds_captured_at":
                    odds_snapshot
                    .captured_at
                    .isoformat(),

                "market":
                    "Match Winner",

                "market_id":
                    1,

                "consensus_method": (
                    "median_complete_1x2_"
                    "bookmakers_deoverrounded"
                ),

                "product_min_confidence":
                    MIN_SIGNAL_CONFIDENCE,
            },
        }

        try:

            with transaction.atomic():

                pick, was_created = (
                    OfficialPick.objects
                    .get_or_create(
                        match_id=(
                            snapshot.match_id
                        ),

                        selection_version=(
                            SELECTION_VERSION
                        ),

                        defaults=defaults,
                    )
                )

        except IntegrityError:

            reasons[
                "race_duplicate"
            ] += 1

            continue

        if was_created:
            created.append(
                pick
            )

        else:
            reasons[
                "already_selected"
            ] += 1

    return {
        "scanned":
            snapshots.count(),

        "reasons":
            dict(
                sorted(
                    reasons.items()
                )
            ),

        "eligible":
            eligible,

        "created":
            created,
    }
