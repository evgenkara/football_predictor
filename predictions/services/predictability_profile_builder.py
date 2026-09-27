from __future__ import annotations

import json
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
    MarketFamily,
    MarketState,
    ModelState,
    PredictabilityProfile,
    SignalDirection,
    SignalState,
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
                selected_probability(
                    snapshot
                )
            ),
            confidence=float(
                snapshot.confidence
            ),
            margin=(
                model_margin(
                    snapshot
                )
            ),
            decisiveness=(
                model_margin(
                    snapshot
                )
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
