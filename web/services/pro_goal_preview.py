"""Explicitly experimental GOAL probabilities from an immutable pre-match snapshot.

Not the frozen SOS v3 (0.75) blend: that requires the offline prior lock,
which is intentionally NOT deployed on the web server. This is the saved
SOS component's coherent Poisson 1X2-aligned shape. SHADOW, not certified.
"""
from django.utils import timezone

from predictions.services.pro_analytics_goals import coherent_goal_market_candidate


def goal_preview(snapshot, match, *, as_of=None):
    """No HTTP, DB reads, fitting, bookmaker data, or real match results."""
    if snapshot is None:
        return None
    as_of = as_of or timezone.now()
    ts = (snapshot.generated_at, snapshot.data_cutoff,
          snapshot.artifact_fit_cutoff, snapshot.kickoff, as_of)
    if any(x is None or timezone.is_naive(x) for x in ts):
        return None
    if not (snapshot.match_id == match.pk
            and snapshot.kickoff == match.start_timestamp
            and snapshot.generated_at <= as_of
            and snapshot.data_cutoff <= snapshot.generated_at
            and snapshot.artifact_fit_cutoff <= snapshot.generated_at
            and snapshot.generated_at < snapshot.kickoff
            and snapshot.data_cutoff < snapshot.kickoff):
        return None
    try:
        result = coherent_goal_market_candidate(
            lambda_home=snapshot.sos_lambda_home,
            lambda_away=snapshot.sos_lambda_away,
            target_1x2=(snapshot.p_home, snapshot.p_draw, snapshot.p_away),
        )
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None
    # All displayed probabilities come from this one joint distribution.
    # The original SOS v3 prospective research protocol is unchanged.
    return {
        **result,
        "btts_no": max(0.0, 1.0 - result["btts_yes"]),
        "source": "SAVED_SOS_PREMATCH_COMPONENT",
        "generated_at": snapshot.generated_at,
        "is_experimental": True,
        "totals": [
            {"label": label, "over": result["total_over"][key],
             "under": max(0., 1. - result["total_over"][key])}
            for label, key in (("1.5", "over_1.5"),
                               ("2.5", "over_2.5"), ("3.5", "over_3.5"))
        ],
        # Paired team totals share the same goal threshold and display row.
        "team_total_rows": [
            {"label": label,
             "home": result["team_total_over"]["home"][key],
             "away": result["team_total_over"]["away"][key]}
            for label, key in (("0.5", "over_0.5"), ("1.5", "over_1.5"),
                               ("2.5", "over_2.5"))
        ],
        "home_totals": [
            {"label": label, "over": result["team_total_over"]["home"][key]}
            for label, key in (("0.5", "over_0.5"), ("1.5", "over_1.5"),
                               ("2.5", "over_2.5"))
        ],
        "away_totals": [
            {"label": label, "over": result["team_total_over"]["away"][key]}
            for label, key in (("0.5", "over_0.5"), ("1.5", "over_1.5"),
                               ("2.5", "over_2.5"))
        ],
    }
