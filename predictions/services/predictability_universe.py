from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Iterable

from django.utils import timezone

from predictions.services.predictability_profile import (
    AvailabilityState,
    PredictabilityProfile,
)

from predictions.services.predictability_profile_builder import (
    build_predictability_profile,
)


SCHEMA_VERSION = (
    "predictability_universe_v0.1"
)

HC_REFERENCE_THRESHOLD = 0.745


# ============================================================
# PURE HELPERS
# ============================================================

def finite_float(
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


def linear_quantile(
    values: Iterable[float],
    q: float,
):
    values = sorted(
        value
        for raw in values
        if (
            value := finite_float(
                raw
            )
        )
        is not None
    )

    if not values:
        return None

    if not (
        0.0
        <= q
        <= 1.0
    ):
        raise ValueError(
            "q must be in [0, 1]"
        )

    if len(values) == 1:
        return values[0]

    position = (
        len(values) - 1
    ) * q

    low = math.floor(
        position
    )

    high = math.ceil(
        position
    )

    if low == high:
        return values[
            low
        ]

    weight = (
        position - low
    )

    return (
        values[low]
        * (
            1.0 - weight
        )
        + values[high]
        * weight
    )


def describe(
    values,
):
    values = [
        value
        for raw in values
        if (
            value := finite_float(
                raw
            )
        )
        is not None
    ]

    if not values:
        return {
            "n": 0,
            "min": None,
            "p10": None,
            "p25": None,
            "median": None,
            "p75": None,
            "p90": None,
            "max": None,
            "mean": None,
        }

    return {
        "n": len(
            values
        ),

        "min": min(
            values
        ),

        "p10": linear_quantile(
            values,
            0.10,
        ),

        "p25": linear_quantile(
            values,
            0.25,
        ),

        "median": linear_quantile(
            values,
            0.50,
        ),

        "p75": linear_quantile(
            values,
            0.75,
        ),

        "p90": linear_quantile(
            values,
            0.90,
        ),

        "max": max(
            values
        ),

        "mean": sum(
            values
        ) / len(
            values
        ),
    }


def reciprocal_no_vig(
    odds_by_outcome,
    selected_outcome,
):
    """
    Produce normalized no-vig probability from a complete
    H/D/A consensus odds vector.

    This is diagnostic research state, not a calibrated
    probability of correctness.
    """

    prices = {}

    for outcome in (
        "H",
        "D",
        "A",
    ):
        value = finite_float(
            odds_by_outcome.get(
                outcome
            )
        )

        if (
            value is None
            or value <= 1.0
        ):
            return None

        prices[
            outcome
        ] = value

    if selected_outcome not in prices:
        return None

    reciprocals = {
        outcome: (
            1.0 / price
        )
        for outcome, price
        in prices.items()
    }

    total = sum(
        reciprocals.values()
    )

    if total <= 0.0:
        return None

    return (
        reciprocals[
            selected_outcome
        ]
        / total
    )


def evidence_item(
    profile: PredictabilityProfile,
    experiment_id: str,
):
    for item in profile.evidence:

        if (
            item.experiment_id
            == experiment_id
        ):
            return item

    return None


def signal_item(
    profile: PredictabilityProfile,
    name: str,
):
    for item in profile.signals:

        if item.name == name:
            return item

    return None


# ============================================================
# COMPACT ROW
# ============================================================

@dataclass(
    frozen=True,
    slots=True,
)
class PredictabilityUniverseRow:
    snapshot_id: int
    match_id: int

    kickoff: str
    local_match_day: str

    pick: str

    selected_probability: float | None
    confidence: float | None
    model_margin: float | None

    odds: float | None

    raw_implied_probability: float | None
    market_no_vig_probability: float | None

    model_market_gap_raw: float | None
    model_market_gap_no_vig: float | None
    abs_model_market_gap_no_vig: float | None

    bookmaker_count: int | None

    m16g_available: bool
    m16g_fragility: float | None
    m16g_maturity: str
    m16g_screening_permission: bool
    m16g_product_permission: bool

    m16l_available: bool
    m16l_adverse_move: float | None
    m16l_maturity: str
    m16l_product_permission: bool

    freshness_ok: bool | None
    market_depth_ok: bool | None
    integrity_ok: bool | None

    disposition: str

    # PredictabilityProfile v0.2 canonical feature families.
    evidence_market_pick_probability: float | None = None
    market_support_margin: float | None = None
    market_support_rank: int | None = None
    market_aligned: bool | None = None
    market_ha_separation: float | None = None

    evidence_model_market_gap: float | None = None

    def to_dict(
        self,
    ) -> dict:
        return asdict(
            self
        )


# ============================================================
# MARKET CONSENSUS
# ============================================================

def no_vig_probability_for_market(
    *,
    market,
    selected_outcome,
):
    from predictions.services.official_picks import (
        extract_match_winner_consensus,
    )

    if market is None:
        return None

    odds_snapshot = market.get(
        "odds_snapshot"
    )

    if odds_snapshot is None:
        return None

    consensus = (
        extract_match_winner_consensus(
            odds_snapshot
        )
    )

    if not isinstance(
        consensus,
        dict,
    ):
        return None

    odds_map = (
        consensus.get(
            "odds"
        )
        or {}
    )

    if not isinstance(
        odds_map,
        dict,
    ):
        return None

    return reciprocal_no_vig(
        odds_map,
        selected_outcome,
    )


# ============================================================
# ROW BUILD
# ============================================================

def universe_row_from_profile(
    *,
    snapshot,
    profile,
    market,
):
    m16g = evidence_item(
        profile,
        "M16G",
    )

    m16l = evidence_item(
        profile,
        "M16L",
    )

    m16g_signal = signal_item(
        profile,
        "structural_fragility",
    )

    m16l_signal = signal_item(
        profile,
        "temporal_adverse_move",
    )

    selected_probability = (
        finite_float(
            profile.model.selected_probability
        )
    )

    raw_implied = (
        finite_float(
            profile.market_state.implied_probability
        )
    )

    no_vig = (
        no_vig_probability_for_market(
            market=market,
            selected_outcome=(
                snapshot.predicted_outcome
            ),
        )
    )

    gap_raw = (
        selected_probability
        - raw_implied
        if (
            selected_probability
            is not None
            and raw_implied
            is not None
        )
        else None
    )

    gap_no_vig = (
        selected_probability
        - no_vig
        if (
            selected_probability
            is not None
            and no_vig
            is not None
        )
        else None
    )

    m16g_product = (
        m16g.permissions.product_enabled()
        if m16g
        else False
    )

    m16l_product = (
        m16l.permissions.product_enabled()
        if m16l
        else False
    )

    families = (
        profile.feature_families
    )

    market_family = (
        families.market_support
        if families is not None
        else None
    )

    return PredictabilityUniverseRow(
        snapshot_id=int(
            snapshot.pk
        ),

        match_id=int(
            snapshot.match_id
        ),

        kickoff=(
            snapshot.kickoff.isoformat()
        ),

        local_match_day=str(
            timezone.localtime(
                snapshot.kickoff
            ).date()
        ),

        pick=(
            snapshot.predicted_outcome
        ),

        selected_probability=(
            selected_probability
        ),

        confidence=finite_float(
            profile.model.confidence
        ),

        model_margin=finite_float(
            profile.model.margin
        ),

        odds=finite_float(
            profile.market_state.odds
        ),

        raw_implied_probability=(
            raw_implied
        ),

        market_no_vig_probability=(
            no_vig
        ),

        model_market_gap_raw=(
            gap_raw
        ),

        model_market_gap_no_vig=(
            gap_no_vig
        ),

        abs_model_market_gap_no_vig=(
            abs(
                gap_no_vig
            )
            if gap_no_vig
            is not None
            else None
        ),

        bookmaker_count=(
            profile.market_state.bookmaker_count
        ),

        m16g_available=(
            m16g is not None
            and m16g.availability
            == AvailabilityState.AVAILABLE
        ),

        m16g_fragility=(
            finite_float(
                m16g_signal.value
            )
            if m16g_signal
            else None
        ),

        m16g_maturity=(
            m16g.maturity.value
            if m16g
            else "MISSING"
        ),

        m16g_screening_permission=(
            bool(
                m16g.permissions.selector_screening
            )
            if m16g
            else False
        ),

        m16g_product_permission=(
            m16g_product
        ),

        m16l_available=(
            m16l is not None
            and m16l.availability
            == AvailabilityState.AVAILABLE
        ),

        m16l_adverse_move=(
            finite_float(
                m16l_signal.value
            )
            if m16l_signal
            else None
        ),

        m16l_maturity=(
            m16l.maturity.value
            if m16l
            else "MISSING"
        ),

        m16l_product_permission=(
            m16l_product
        ),

        freshness_ok=(
            profile.data_quality.freshness_ok
        ),

        market_depth_ok=(
            profile.data_quality.market_depth_ok
        ),

        integrity_ok=(
            profile.data_quality.integrity_ok
        ),

        disposition=(
            profile.trace.disposition.value
        ),

        evidence_market_pick_probability=(
            market_family.market_pick_probability
            if market_family is not None
            else None
        ),

        market_support_margin=(
            market_family.support_margin
            if market_family is not None
            else None
        ),

        market_support_rank=(
            market_family.support_rank
            if market_family is not None
            else None
        ),

        market_aligned=(
            market_family.aligned
            if market_family is not None
            else None
        ),

        market_ha_separation=(
            market_family.ha_separation
            if market_family is not None
            else None
        ),

        evidence_model_market_gap=(
            market_family.model_market_gap
            if market_family is not None
            else None
        ),
    )


# ============================================================
# UNIVERSE BUILD
# ============================================================

def build_predictability_universe(
    *,
    decision_at=None,
):
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    from predictions.management.commands.notify_magicscore_telegram import (
        MODEL_VERSION,
        TELEGRAM_MIN_CONFIDENCE,
        TELEGRAM_MIN_ODDS,
        telegram_market,
    )

    decision_at = (
        decision_at
        or timezone.now()
    )

    snapshots = (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=(
                "PROSPECTIVE"
            ),
            kickoff__gt=decision_at,
            generated_at__lte=decision_at,
            confidence__gte=(
                TELEGRAM_MIN_CONFIDENCE
            ),
        )
        .order_by(
            "kickoff",
            "id",
        )
    )

    rows = []

    confidence_candidates = 0
    market_rejected = 0

    for snapshot in snapshots:
        confidence_candidates += 1

        market = telegram_market(
            snapshot,
            now=decision_at,
        )

        if market is None:
            market_rejected += 1
            continue

        _, profile = (
            build_predictability_profile(
                snapshot_id=(
                    snapshot.pk
                ),
                decision_at=(
                    decision_at
                ),
            )
        )

        if (
            profile.trace.disposition.value
            != "RESEARCH_ONLY"
        ):
            raise RuntimeError(
                "Universe v0.1 received "
                "non-research profile"
            )

        row = universe_row_from_profile(
            snapshot=snapshot,
            profile=profile,
            market=market,
        )

        if (
            row.m16g_product_permission
            or row.m16l_product_permission
        ):
            raise RuntimeError(
                "Universe v0.1 encountered "
                "unexpected product evidence permission"
            )

        rows.append(
            row
        )

    metadata = {
        "schema_version":
            SCHEMA_VERSION,

        "decision_at":
            decision_at.isoformat(),

        "model_version":
            MODEL_VERSION,

        "telegram_min_confidence":
            float(
                TELEGRAM_MIN_CONFIDENCE
            ),

        "telegram_min_odds":
            float(
                TELEGRAM_MIN_ODDS
            ),

        "confidence_candidates":
            confidence_candidates,

        "market_rejected":
            market_rejected,

        "qualified":
            len(
                rows
            ),

        "outcomes_read":
            False,

        "settlements_read":
            False,

        "product_policy_changed":
            False,
    }

    return (
        rows,
        metadata,
    )


# ============================================================
# SUMMARY
# ============================================================

def summarize_universe(
    rows,
    metadata,
):
    rows = list(
        rows
    )

    total = len(
        rows
    )

    today = str(
        timezone.localdate()
    )

    today_rows = [
        row
        for row in rows
        if row.local_match_day
        == today
    ]

    m16g_n = sum(
        row.m16g_available
        for row in rows
    )

    m16l_n = sum(
        row.m16l_available
        for row in rows
    )

    both = sum(
        (
            row.m16g_available
            and row.m16l_available
        )
        for row in rows
    )

    g_only = sum(
        (
            row.m16g_available
            and not row.m16l_available
        )
        for row in rows
    )

    l_only = sum(
        (
            not row.m16g_available
            and row.m16l_available
        )
        for row in rows
    )

    neither = (
        total
        - both
        - g_only
        - l_only
    )

    no_vig_n = sum(
        row.market_no_vig_probability
        is not None
        for row in rows
    )

    product_permission_rows = sum(
        (
            row.m16g_product_permission
            or row.m16l_product_permission
        )
        for row in rows
    )

    hc_count = sum(
        (
            row.confidence
            is not None
            and row.confidence
            >= HC_REFERENCE_THRESHOLD
        )
        for row in rows
    )

    aligned_count = sum(
        row.market_aligned
        is True
        for row in rows
    )

    opposed_count = sum(
        row.market_aligned
        is False
        for row in rows
    )

    support_rank = Counter(
        row.market_support_rank
        for row in rows
        if row.market_support_rank
        is not None
    )

    side_balance = Counter(
        row.pick
        for row in rows
    )

    dispositions = Counter(
        row.disposition
        for row in rows
    )

    integrity = Counter(
        str(
            row.integrity_ok
        )
        for row in rows
    )

    freshness = Counter(
        str(
            row.freshness_ok
        )
        for row in rows
    )

    depth = Counter(
        str(
            row.market_depth_ok
        )
        for row in rows
    )

    summary = {
        "schema_version":
            SCHEMA_VERSION,

        "metadata":
            metadata,

        "counts": {
            "qualified":
                total,

            "today":
                len(
                    today_rows
                ),

            "future_other_days":
                total
                - len(
                    today_rows
                ),

            "hc_0745":
                hc_count,

            "no_vig_available":
                no_vig_n,

            "product_permission_rows":
                product_permission_rows,

            "market_aligned":
                aligned_count,

            "market_opposed":
                opposed_count,
        },

        "market_support_rank":
            {
                str(
                    key
                ): value
                for key, value
                in sorted(
                    support_rank.items()
                )
            },

        "coverage": {
            "M16G":
                m16g_n,

            "M16L":
                m16l_n,

            "BOTH":
                both,

            "M16G_ONLY":
                g_only,

            "M16L_ONLY":
                l_only,

            "NEITHER":
                neither,
        },

        "side_balance":
            dict(
                sorted(
                    side_balance.items()
                )
            ),

        "dispositions":
            dict(
                sorted(
                    dispositions.items()
                )
            ),

        "data_quality": {
            "integrity":
                dict(
                    sorted(
                        integrity.items()
                    )
                ),

            "freshness":
                dict(
                    sorted(
                        freshness.items()
                    )
                ),

            "market_depth":
                dict(
                    sorted(
                        depth.items()
                    )
                ),
        },

        "distributions": {
            "confidence":
                describe(
                    row.confidence
                    for row in rows
                ),

            "model_probability":
                describe(
                    row.selected_probability
                    for row in rows
                ),

            "model_margin":
                describe(
                    row.model_margin
                    for row in rows
                ),

            "odds":
                describe(
                    row.odds
                    for row in rows
                ),

            "raw_implied_probability":
                describe(
                    row.raw_implied_probability
                    for row in rows
                ),

            "market_no_vig_probability":
                describe(
                    row.market_no_vig_probability
                    for row in rows
                ),

            "model_market_gap_raw":
                describe(
                    row.model_market_gap_raw
                    for row in rows
                ),

            "model_market_gap_no_vig":
                describe(
                    row.model_market_gap_no_vig
                    for row in rows
                ),

            "abs_model_market_gap_no_vig":
                describe(
                    row.abs_model_market_gap_no_vig
                    for row in rows
                ),

            "m16g_fragility":
                describe(
                    row.m16g_fragility
                    for row in rows
                ),

            "market_support_probability":
                describe(
                    row.evidence_market_pick_probability
                    for row in rows
                ),

            "market_support_margin":
                describe(
                    row.market_support_margin
                    for row in rows
                ),

            "market_ha_separation":
                describe(
                    row.market_ha_separation
                    for row in rows
                ),

            "evidence_model_market_gap":
                describe(
                    row.evidence_model_market_gap
                    for row in rows
                ),

            "m16l_adverse_move":
                describe(
                    row.m16l_adverse_move
                    for row in rows
                ),
        },
    }

    return summary


def universe_payload(
    *,
    decision_at=None,
):
    rows, metadata = (
        build_predictability_universe(
            decision_at=decision_at
        )
    )

    summary = summarize_universe(
        rows,
        metadata,
    )

    return {
        "schema_version":
            SCHEMA_VERSION,

        "summary":
            summary,

        "rows": [
            row.to_dict()
            for row in rows
        ],
    }
