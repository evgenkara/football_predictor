from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

from django.utils import timezone

from predictions.services.evidence_registry import (
    EvidenceRegistry,
    default_registry,
)

from predictions.services.predictability_profile import (
    AvailabilityState,
    DataQualityState,
    DecisionDisposition,
    DecisionTrace,
    EvidenceState,
    FeatureFamiliesState,
    MarketFamily,
    MarketState,
    MarketSupportFeatureFamilyState,
    ModelFeatureFamilyState,
    ModelState,
    PredictabilityProfile,
    SignalDirection,
    SignalState,
    TemporalFeatureFamilyState,
)


M16G_RELATIVE = Path(
    "model_arena/"
    "m16g_1x2_fragility_shadow_v1/"
    "prospective_candidates.jsonl"
)

M16L_RELATIVE = Path(
    "model_arena/"
    "m16l_temporal_market_movement_shadow_v1/"
    "prospective_candidates.jsonl"
)


def aware(value):
    if value is None:
        return None

    if isinstance(
        value,
        datetime,
    ):
        result = value

    else:
        result = datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        )

    if result.tzinfo is None:
        result = timezone.make_aware(
            result,
            timezone=timezone.utc,
        )

    return result


def iso(value):
    if value is None:
        return None

    return aware(
        value
    ).isoformat()


def read_jsonl(
    path: Path,
) -> list[dict]:
    if not path.exists():
        return []

    rows = []

    with path.open(
        "r",
        encoding="utf-8",
    ) as handle:

        for lineno, line in enumerate(
            handle,
            start=1,
        ):
            line = line.strip()

            if not line:
                continue

            try:
                rows.append(
                    json.loads(
                        line
                    )
                )

            except Exception as exc:
                raise RuntimeError(
                    f"Invalid JSONL "
                    f"{path}:{lineno}"
                ) from exc

    return rows


def selected_probability(
    snapshot,
) -> float | None:
    mapping = {
        "H": snapshot.p_home,
        "D": snapshot.p_draw,
        "A": snapshot.p_away,
    }

    value = mapping.get(
        snapshot.predicted_outcome
    )

    return (
        float(value)
        if value is not None
        else None
    )


def model_margin(
    snapshot,
) -> float | None:
    values = [
        float(snapshot.p_home),
        float(snapshot.p_draw),
        float(snapshot.p_away),
    ]

    values.sort(
        reverse=True
    )

    if len(values) < 2:
        return None

    return (
        values[0]
        - values[1]
    )


def object_value(
    obj: Any,
    name: str,
):
    if obj is None:
        return None

    if isinstance(
        obj,
        dict,
    ):
        return obj.get(
            name
        )

    return getattr(
        obj,
        name,
        None,
    )


def finite_float(
    value,
):
    if value is None:
        return None

    try:
        result = float(
            value
        )

    except (
        TypeError,
        ValueError,
    ):
        return None

    if not math.isfinite(
        result
    ):
        return None

    return result


def market_support_family_from_m16g(
    *,
    snapshot,
    row,
    selected_model_probability,
    missing_reason=None,
):
    if row is None:
        return MarketSupportFeatureFamilyState(
            availability=(
                AvailabilityState.MISSING
            ),
            source_experiment="M16G",
            reason=(
                missing_reason
                or "NO_M16G_MARKET_SUPPORT_STATE"
            ),
        )

    keys = {
        "H": "market_home",
        "D": "market_draw",
        "A": "market_away",
    }

    probabilities = {
        outcome: finite_float(
            row.get(
                field
            )
        )
        for outcome, field
        in keys.items()
    }

    if any(
        value is None
        for value in probabilities.values()
    ):
        return MarketSupportFeatureFamilyState(
            availability=(
                AvailabilityState.MISSING
            ),
            source_experiment="M16G",
            reason=(
                "INCOMPLETE_M16G_MARKET_VECTOR"
            ),
        )

    total = sum(
        probabilities.values()
    )

    if abs(
        total - 1.0
    ) > 1e-8:
        raise RuntimeError(
            "M16G market vector does not sum to 1: "
            f"snapshot={snapshot.pk} sum={total}"
        )

    pick = snapshot.predicted_outcome

    if pick not in probabilities:
        raise RuntimeError(
            "Unsupported 1X2 pick "
            f"{pick!r}"
        )

    market_pick = probabilities[
        pick
    ]

    strongest_other = max(
        probability
        for outcome, probability
        in probabilities.items()
        if outcome != pick
    )

    support_margin = (
        market_pick
        - strongest_other
    )

    support_rank = (
        1
        + sum(
            probability
            > market_pick
            for probability
            in probabilities.values()
        )
    )

    aligned = (
        support_rank
        == 1
    )

    computed_ha = abs(
        probabilities[
            "H"
        ]
        - probabilities[
            "A"
        ]
    )

    stored_ha = finite_float(
        row.get(
            "market_ha_gap"
        )
    )

    if (
        stored_ha is not None
        and abs(
            stored_ha
            - computed_ha
        )
        > 1e-10
    ):
        raise RuntimeError(
            "M16G H/A separation contract mismatch: "
            f"snapshot={snapshot.pk} "
            f"stored={stored_ha} "
            f"computed={computed_ha}"
        )

    risk = finite_float(
        row.get(
            "primary_fragility_score"
        )
    )

    if (
        risk is not None
        and abs(
            risk
            + computed_ha
        )
        > 1e-10
    ):
        raise RuntimeError(
            "M16G legacy risk identity mismatch: "
            f"snapshot={snapshot.pk}"
        )

    gap = (
        float(
            selected_model_probability
        )
        - market_pick
        if selected_model_probability
        is not None
        else None
    )

    return MarketSupportFeatureFamilyState(
        availability=(
            AvailabilityState.AVAILABLE
        ),

        market_pick_probability=(
            market_pick
        ),

        support_margin=(
            support_margin
        ),

        support_rank=(
            support_rank
        ),

        aligned=(
            aligned
        ),

        ha_separation=(
            computed_ha
        ),

        model_market_gap=(
            gap
        ),

        source_experiment="M16G",

        reference_frame="M16G_T24",

        observed_at=(
            row.get(
                "t24_captured_at"
            )
        ),

        source_updated_at=(
            row.get(
                "t24_source_updated_at"
            )
        ),

        decision_ready_at=(
            row.get(
                "decision_point_at"
            )
        ),

        candidate_recorded_at=(
            row.get(
                "candidate_created_at"
            )
        ),
    )


def temporal_family_from_m16l(
    *,
    row,
    missing_reason=None,
):
    if row is None:
        return TemporalFeatureFamilyState(
            availability=(
                AvailabilityState.MISSING
            ),
            source_experiment="M16L",
            reason=(
                missing_reason
                or "NO_M16L_TEMPORAL_STATE"
            ),
        )

    value = finite_float(
        row.get(
            "adverse_move_t24_t6"
        )
    )

    if value is None:
        return TemporalFeatureFamilyState(
            availability=(
                AvailabilityState.MISSING
            ),
            source_experiment="M16L",
            reason=(
                "M16L_ADVERSE_MOVE_MISSING"
            ),
        )

    return TemporalFeatureFamilyState(
        availability=(
            AvailabilityState.AVAILABLE
        ),
        adverse_move_t24_t6=(
            value
        ),
        source_experiment="M16L",
    )


def market_to_state(
    market,
) -> MarketState:
    if market is None:
        return MarketState(
            odds=None,
        )

    odds = market.get(
        "odds"
    )

    odds = (
        float(odds)
        if odds is not None
        else None
    )

    odds_snapshot = market.get(
        "odds_snapshot"
    )

    bookmaker_count = None

    for source in (
        market,
        odds_snapshot,
    ):
        for key in (
            "bookmaker_count",
            "complete_bookmaker_count",
        ):
            value = object_value(
                source,
                key,
            )

            if value is not None:
                try:
                    bookmaker_count = int(
                        value
                    )
                except (
                    TypeError,
                    ValueError,
                ):
                    pass

                if bookmaker_count is not None:
                    break

        if bookmaker_count is not None:
            break

    implied = (
        1.0 / odds
        if odds is not None
        and odds > 1.0
        else None
    )

    return MarketState(
        odds=odds,
        implied_probability=(
            implied
        ),
        bookmaker_count=(
            bookmaker_count
        ),
        snapshot_id=(
            object_value(
                odds_snapshot,
                "pk",
            )
        ),
        captured_at=(
            iso(
                object_value(
                    odds_snapshot,
                    "captured_at",
                )
            )
        ),
    )


def exact_m16g(
    *,
    snapshot,
    decision_at,
    artifact_root,
):
    rows = read_jsonl(
        Path(
            artifact_root
        )
        / M16G_RELATIVE
    )

    matches = [
        row
        for row in rows
        if int(
            row.get(
                "prediction_snapshot_id",
                -1,
            )
        )
        == int(
            snapshot.pk
        )
    ]

    if len(matches) > 1:
        raise RuntimeError(
            "Duplicate M16G candidate for "
            f"snapshot={snapshot.pk}"
        )

    if not matches:
        return (
            None,
            "NO_EXACT_M16G_CANDIDATE",
        )

    row = matches[0]

    if (
        row.get(
            "predicted_outcome"
        )
        != snapshot.predicted_outcome
    ):
        return (
            None,
            "M16G_SIDE_MISMATCH",
        )

    created = aware(
        row.get(
            "candidate_created_at"
        )
    )

    if (
        created is not None
        and created > decision_at
    ):
        return (
            None,
            "M16G_CREATED_AFTER_DECISION",
        )

    return (
        row,
        None,
    )


def latest_m16l(
    *,
    snapshot,
    decision_at,
    artifact_root,
):
    rows = read_jsonl(
        Path(
            artifact_root
        )
        / M16L_RELATIVE
    )

    candidates = []

    for row in rows:

        if int(
            row.get(
                "match_id",
                -1,
            )
        ) != int(
            snapshot.match_id
        ):
            continue

        if (
            row.get(
                "predicted_outcome"
            )
            != snapshot.predicted_outcome
        ):
            continue

        created = aware(
            row.get(
                "candidate_created_at"
            )
        )

        if (
            created is not None
            and created > decision_at
        ):
            continue

        candidates.append(
            row
        )

    if not candidates:
        return (
            None,
            "NO_CONTEMPORANEOUS_M16L_CANDIDATE",
        )

    candidates.sort(
        key=lambda row: (
            aware(
                row.get(
                    "candidate_created_at"
                )
            )
            or datetime.min.replace(
                tzinfo=timezone.utc
            )
        )
    )

    return (
        candidates[-1],
        None,
    )


def evidence_state(
    *,
    registry: EvidenceRegistry,
    experiment_id: str,
    row: dict | None,
    reason: str | None,
    decision_at,
) -> EvidenceState:
    registration = registry.get(
        experiment_id
    )

    if row is None:
        return EvidenceState(
            experiment_id=(
                experiment_id
            ),
            maturity=(
                registration.scientific_status
            ),
            availability=(
                AvailabilityState.MISSING
            ),
            permissions=(
                registration.permissions
            ),
            observed_at=(
                decision_at.isoformat()
            ),
            reason=(
                reason
            ),
        )

    return EvidenceState(
        experiment_id=(
            experiment_id
        ),
        maturity=(
            registration.scientific_status
        ),
        availability=(
            AvailabilityState.AVAILABLE
        ),
        permissions=(
            registration.permissions
        ),
        observed_at=(
            decision_at.isoformat()
        ),
        candidate_created_at=(
            row.get(
                "candidate_created_at"
            )
        ),
        values=(
            dict(
                row
            )
        ),
    )


def build_predictability_profile(
    *,
    snapshot_id: int,
    decision_at=None,
    artifact_root=Path(
        "artifacts"
    ),
    registry: EvidenceRegistry | None = None,
):
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    from predictions.management.commands.notify_magicscore_telegram import (
        telegram_market,
    )

    decision_at = aware(
        decision_at
        or timezone.now()
    )

    registry = (
        registry
        or default_registry(
            artifact_root=artifact_root
        )
    )

    snapshot = (
        MagicscorePredictionSnapshot.objects
        .get(
            pk=snapshot_id
        )
    )

    market = telegram_market(
        snapshot,
        now=decision_at,
    )

    market_state = (
        market_to_state(
            market
        )
    )

    m16g_row, m16g_reason = (
        exact_m16g(
            snapshot=snapshot,
            decision_at=decision_at,
            artifact_root=artifact_root,
        )
    )

    m16l_row, m16l_reason = (
        latest_m16l(
            snapshot=snapshot,
            decision_at=decision_at,
            artifact_root=artifact_root,
        )
    )

    evidence = (
        evidence_state(
            registry=registry,
            experiment_id="M16G",
            row=m16g_row,
            reason=m16g_reason,
            decision_at=decision_at,
        ),

        evidence_state(
            registry=registry,
            experiment_id="M16L",
            row=m16l_row,
            reason=m16l_reason,
            decision_at=decision_at,
        ),
    )

    signals = []

    if m16g_row is not None:

        signals.append(
            SignalState(
                name=(
                    "structural_fragility"
                ),
                availability=(
                    AvailabilityState.AVAILABLE
                ),
                value=float(
                    m16g_row[
                        "primary_fragility_score"
                    ]
                ),
                direction=(
                    SignalDirection.LOWER_IS_SAFER
                ),
                source_experiment="M16G",
                observed_at=(
                    decision_at.isoformat()
                ),
            )
        )

    else:

        signals.append(
            SignalState(
                name=(
                    "structural_fragility"
                ),
                availability=(
                    AvailabilityState.MISSING
                ),
                source_experiment="M16G",
                observed_at=(
                    decision_at.isoformat()
                ),
                reason=m16g_reason,
            )
        )

    if (
        m16l_row is not None
        and m16l_row.get(
            "adverse_move_t24_t6"
        )
        is not None
    ):

        signals.append(
            SignalState(
                name=(
                    "temporal_adverse_move"
                ),
                availability=(
                    AvailabilityState.AVAILABLE
                ),
                value=float(
                    m16l_row[
                        "adverse_move_t24_t6"
                    ]
                ),
                direction=(
                    SignalDirection.LOWER_IS_SAFER
                ),
                source_experiment="M16L",
                observed_at=(
                    decision_at.isoformat()
                ),
            )
        )

    else:

        signals.append(
            SignalState(
                name=(
                    "temporal_adverse_move"
                ),
                availability=(
                    AvailabilityState.MISSING
                ),
                source_experiment="M16L",
                observed_at=(
                    decision_at.isoformat()
                ),
                reason=m16l_reason,
            )
        )

    missing = []

    warnings = []

    if market_state.odds is None:
        missing.append(
            "market.odds"
        )

    if m16g_row is None:
        missing.append(
            "evidence.M16G"
        )

    if m16l_row is None:
        warnings.append(
            "M16L not contemporaneously available"
        )

    temporal_integrity = (
        aware(
            snapshot.generated_at
        )
        <= decision_at
        < aware(
            snapshot.kickoff
        )
    )

    freshness_ok = None

    if market_state.captured_at:

        freshness_ok = (
            aware(
                market_state.captured_at
            )
            <= decision_at
        )

    market_depth_ok = (
        market_state.bookmaker_count
        >= 3
        if market_state.bookmaker_count
        is not None
        else None
    )

    selected_model_p = (
        selected_probability(
            snapshot
        )
    )

    model_family = (
        ModelFeatureFamilyState(
            confidence=float(
                snapshot.confidence
            ),
            selected_probability=(
                selected_model_p
            ),
            model_margin=(
                model_margin(
                    snapshot
                )
            ),
        )
    )

    market_support_family = (
        market_support_family_from_m16g(
            snapshot=snapshot,
            row=m16g_row,
            selected_model_probability=(
                selected_model_p
            ),
            missing_reason=(
                m16g_reason
            ),
        )
    )

    temporal_family = (
        temporal_family_from_m16l(
            row=m16l_row,
            missing_reason=(
                m16l_reason
            ),
        )
    )

    product_enabled = any(
        item.permissions.product_enabled()
        for item in evidence
    )

    trace_reasons = [
        (
            "PredictabilityProfile v0 is "
            "read-only research state."
        ),
        (
            "Scientific maturity and product "
            "permissions are independent."
        ),
    ]

    blocks = [
        "PROFILE_V0_NO_PRODUCT_ROUTING",
    ]

    if not product_enabled:
        blocks.append(
            "NO_PRODUCT_EVIDENCE_PERMISSION"
        )

    profile = PredictabilityProfile(
        match_id=int(
            snapshot.match_id
        ),
        market=(
            MarketFamily.ONE_X_TWO
        ),
        pick=(
            snapshot.predicted_outcome
        ),
        decision_at=(
            decision_at.isoformat()
        ),

        model=ModelState(
            selected_probability=(
                selected_model_p
            ),
            confidence=float(
                snapshot.confidence
            ),
            margin=(
                model_family.model_margin
            ),
            decisiveness=(
                model_family.model_margin
            ),
        ),

        market_state=(
            market_state
        ),

        signals=tuple(
            signals
        ),

        evidence=(
            evidence
        ),

        data_quality=(
            DataQualityState(
                freshness_ok=(
                    freshness_ok
                ),
                market_depth_ok=(
                    market_depth_ok
                ),
                integrity_ok=(
                    temporal_integrity
                ),
                missing_fields=tuple(
                    missing
                ),
                warnings=tuple(
                    warnings
                ),
            )
        ),

        feature_families=(
            FeatureFamiliesState(
                model=(
                    model_family
                ),
                market_support=(
                    market_support_family
                ),
                temporal=(
                    temporal_family
                ),
                data_quality=(
                    DataQualityState(
                        freshness_ok=(
                            freshness_ok
                        ),
                        market_depth_ok=(
                            market_depth_ok
                        ),
                        integrity_ok=(
                            temporal_integrity
                        ),
                        missing_fields=tuple(
                            missing
                        ),
                        warnings=tuple(
                            warnings
                        ),
                    )
                ),
            )
        ),

        trace=(
            DecisionTrace(
                disposition=(
                    DecisionDisposition.RESEARCH_ONLY
                ),
                reasons=tuple(
                    trace_reasons
                ),
                blocks=tuple(
                    blocks
                ),
                warnings=tuple(
                    warnings
                ),
            )
        ),
    )

    profile.validate()

    return (
        snapshot,
        profile,
    )
