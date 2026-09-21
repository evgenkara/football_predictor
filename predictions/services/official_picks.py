from __future__ import annotations

import math
from collections import Counter
from datetime import timedelta
from statistics import median

from django.db import IntegrityError, transaction
from django.utils import timezone

from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.magicscore_v091.constants import MODEL_VERSION


SELECTION_VERSION = OfficialPick.SELECTION_VERSION_V1
SNAPSHOT_LABEL = "PROSPECTIVE"

MIN_ODDS = 1.40
MAX_ODDS_AGE_HOURS = 24.0

OUTCOME_TO_VALUE = {
    "H": "Home",
    "D": "Draw",
    "A": "Away",
}

VALUE_TO_OUTCOME = {
    "Home": "H",
    "Draw": "D",
    "Away": "A",
}


def _valid_odd(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None

    if not math.isfinite(value) or value <= 1.0:
        return None

    return value


def extract_match_winner_consensus(odds_snapshot):
    """
    Extract complete 1X2 markets from every bookmaker.

    For each bookmaker:
      raw implied p = 1 / odds
      fair p = raw implied p / bookmaker overround

    Consensus:
      median decimal odds per outcome
      median de-overrounded fair probability per outcome
    """

    raw_data = odds_snapshot.raw_data or {}

    if not isinstance(raw_data, dict):
        return None

    response = raw_data.get("response") or []

    if not isinstance(response, list):
        return None

    bookmakers = []

    for response_block in response:
        if not isinstance(response_block, dict):
            continue

        for bookmaker in response_block.get("bookmakers") or []:
            if not isinstance(bookmaker, dict):
                continue

            for bet in bookmaker.get("bets") or []:
                if not isinstance(bet, dict):
                    continue

                bet_id = str(bet.get("id") or "")
                bet_name = str(bet.get("name") or "").strip().lower()

                if bet_id != "1" and bet_name != "match winner":
                    continue

                prices = {}

                for value in bet.get("values") or []:
                    if not isinstance(value, dict):
                        continue

                    outcome = VALUE_TO_OUTCOME.get(
                        str(value.get("value") or "").strip()
                    )

                    if outcome is None:
                        continue

                    odd = _valid_odd(value.get("odd"))

                    if odd is not None:
                        prices[outcome] = odd

                if set(prices) != {"H", "D", "A"}:
                    continue

                implied = {
                    outcome: 1.0 / odd
                    for outcome, odd in prices.items()
                }

                overround = sum(implied.values())

                if not math.isfinite(overround) or overround <= 0:
                    continue

                fair = {
                    outcome: probability / overround
                    for outcome, probability in implied.items()
                }

                bookmakers.append(
                    {
                        "bookmaker": (
                            bookmaker.get("name")
                            or str(bookmaker.get("id") or "")
                        ),
                        "odds": prices,
                        "fair": fair,
                    }
                )

                # One Match Winner market per bookmaker is enough.
                break

    if not bookmakers:
        return None

    odds = {
        outcome: median(
            bookmaker["odds"][outcome]
            for bookmaker in bookmakers
        )
        for outcome in ("H", "D", "A")
    }

    fair = {
        outcome: median(
            bookmaker["fair"][outcome]
            for bookmaker in bookmakers
        )
        for outcome in ("H", "D", "A")
    }

    return {
        "bookmaker_count": len(bookmakers),
        "odds": odds,
        "fair_probability": fair,
    }


def model_probability(snapshot):
    return {
        "H": snapshot.p_home,
        "D": snapshot.p_draw,
        "A": snapshot.p_away,
    }[snapshot.predicted_outcome]


def latest_pre_prediction_odds(snapshot):
    return (
        ApiFootballOddsSnapshot.objects
        .filter(
            snapshot_label="T24",
            match_id=snapshot.match_id,
            available=True,
            captured_at__lte=snapshot.generated_at,
        )
        .order_by("-captured_at", "-pk")
        .first()
    )


def evaluate_snapshot(snapshot, *, now=None):
    now = now or timezone.now()

    if snapshot.snapshot_label.upper() != SNAPSHOT_LABEL:
        return {"eligible": False, "reason": "not_prospective"}

    if snapshot.generated_at >= snapshot.kickoff:
        return {"eligible": False, "reason": "prediction_after_kickoff"}

    if snapshot.data_cutoff >= snapshot.kickoff:
        return {"eligible": False, "reason": "data_cutoff_after_kickoff"}

    # Official publication is prospective only.
    if snapshot.kickoff <= now:
        return {"eligible": False, "reason": "already_started"}

    if snapshot.generated_at > now:
        return {"eligible": False, "reason": "future_prediction_timestamp"}

    if not snapshot.high_confidence:
        return {"eligible": False, "reason": "not_high_confidence"}

    probability = model_probability(snapshot)

    if (
        probability is None
        or not math.isfinite(probability)
        or probability < 0.0
        or probability > 1.0
    ):
        return {"eligible": False, "reason": "invalid_model_probability"}

    odds_snapshot = latest_pre_prediction_odds(snapshot)

    if odds_snapshot is None:
        return {"eligible": False, "reason": "no_pre_prediction_odds"}

    odds_age_hours = (
        snapshot.generated_at - odds_snapshot.captured_at
    ).total_seconds() / 3600.0

    if odds_age_hours < 0:
        return {"eligible": False, "reason": "odds_after_prediction"}

    if odds_age_hours > MAX_ODDS_AGE_HOURS:
        return {
            "eligible": False,
            "reason": "stale_odds",
            "odds_age_hours": odds_age_hours,
        }

    consensus = extract_match_winner_consensus(odds_snapshot)

    if consensus is None:
        return {"eligible": False, "reason": "no_complete_1x2_market"}

    outcome = snapshot.predicted_outcome
    odds = consensus["odds"][outcome]
    market_probability = consensus["fair_probability"][outcome]
    edge = probability - market_probability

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

    return {
        "eligible": True,
        "reason": "eligible",
        "prediction_snapshot": snapshot,
        "odds_snapshot": odds_snapshot,
        "selected_outcome": outcome,
        "model_probability": probability,
        "bookmaker_odds": odds,
        "market_fair_probability": market_probability,
        "edge": edge,
        "bookmaker_count": consensus["bookmaker_count"],
        "odds_age_hours": odds_age_hours,
    }


def select_official_picks(*, commit=False, now=None):
    now = now or timezone.now()

    snapshots = (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
            kickoff__gt=now,
            generated_at__lte=now,
            settlement_status=(
                MagicscorePredictionSnapshot
                .SettlementStatus
                .PENDING
            ),
        )
        .select_related("match")
        .order_by("kickoff", "match_id", "pk")
    )

    reasons = Counter()
    eligible = []
    created = []

    for snapshot in snapshots:
        if OfficialPick.objects.filter(
            match_id=snapshot.match_id,
            selection_version=SELECTION_VERSION,
        ).exists():
            reasons["already_selected"] += 1
            continue

        evaluation = evaluate_snapshot(snapshot, now=now)

        reasons[evaluation["reason"]] += 1

        if not evaluation["eligible"]:
            continue

        eligible.append(evaluation)

        if not commit:
            continue

        defaults = {
            "prediction_snapshot": snapshot,
            "odds_snapshot": evaluation["odds_snapshot"],
            "selected_outcome": evaluation["selected_outcome"],
            "model_probability": evaluation["model_probability"],
            "bookmaker_odds": evaluation["bookmaker_odds"],
            "market_fair_probability": (
                evaluation["market_fair_probability"]
            ),
            "edge": evaluation["edge"],
            "bookmaker_count": evaluation["bookmaker_count"],
            "min_odds": MIN_ODDS,
            "max_odds_age_hours": MAX_ODDS_AGE_HOURS,
            "selected_at": now,
            "metadata": {
                "odds_age_hours": evaluation["odds_age_hours"],
                "market": "Match Winner",
                "market_id": 1,
                "consensus_method": (
                    "median_complete_1x2_bookmakers_"
                    "deoverrounded"
                ),
            },
        }

        try:
            with transaction.atomic():
                pick, was_created = (
                    OfficialPick.objects.get_or_create(
                        match_id=snapshot.match_id,
                        selection_version=SELECTION_VERSION,
                        defaults=defaults,
                    )
                )
        except IntegrityError:
            reasons["race_duplicate"] += 1
            continue

        if was_created:
            created.append(pick)
        else:
            reasons["already_selected"] += 1

    return {
        "scanned": snapshots.count(),
        "reasons": dict(sorted(reasons.items())),
        "eligible": eligible,
        "created": created,
    }
