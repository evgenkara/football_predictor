"""Settlement state shared by Express Shadow reporting and Chronicle."""

from predictions.models import MagicscorePredictionSnapshot

STRATEGIES = (
    ("MSX060", "express_1x2_shadow_060_v1"),
    ("MSX065", "express_1x2_shadow_065_v1"),
    (
        "MSX6570",
        "express_1x2_shadow_065_070_v1",
    ),
    (
        "MSX6570D",
        "express_1x2_shadow_065_070_draw027_v1",
    ),
)


def _pick_state(pick):
    legs = list(pick.legs.all())

    if len(legs) != 2:
        return {
            "status": "INVALID",
            "legs": legs,
        }

    statuses = [
        leg.prediction_snapshot.settlement_status
        for leg in legs
    ]

    void_value = (
        MagicscorePredictionSnapshot
        .SettlementStatus
        .VOID
    )

    pending_value = (
        MagicscorePredictionSnapshot
        .SettlementStatus
        .PENDING
    )

    settled_value = (
        MagicscorePredictionSnapshot
        .SettlementStatus
        .SETTLED
    )

    if void_value in statuses:
        return {
            "status": "VOID",
            "legs": legs,
        }

    if pending_value in statuses:
        return {
            "status": "PENDING",
            "legs": legs,
        }

    if not all(
        status == settled_value
        for status in statuses
    ):
        return {
            "status": "INVALID",
            "legs": legs,
        }

    won = all(
        leg.prediction_snapshot.correct is True
        for leg in legs
    )

    resolved_at_values = [
        leg.prediction_snapshot.settled_at
        for leg in legs
        if leg.prediction_snapshot.settled_at
        is not None
    ]

    if resolved_at_values:
        resolved_at = max(resolved_at_values)
    else:
        resolved_at = max(
            leg.prediction_snapshot.kickoff
            for leg in legs
        )

    profit = (
        pick.combined_odds - 1.0
        if won
        else -1.0
    )

    return {
        "status": "WIN" if won else "LOSS",
        "legs": legs,
        "won": won,
        "profit": profit,
        "resolved_at": resolved_at,
    }
