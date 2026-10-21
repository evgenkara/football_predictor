"""PRO set-piece count candidates: causally prior empirical-Bayes NB2 models.

No provider HTTP, live measurements, bookmaker inputs, or fitted parameters
from the target fixture. All data must precede kickoff by at least five hours.
These are UNVALIDATED experimental probabilities, not betting selections.
"""
from __future__ import annotations

from datetime import timedelta
import math
from statistics import mean, variance

MODEL_VERSION = "set_pieces_empirical_bayes_nb_v1"
MIN_LEAGUE_MATCHES = 30
MIN_VENUE_MATCHES = 3
PRIOR_MATCHES = 8
HISTORY_DAYS = 540
SETTLEMENT_GAP = timedelta(hours=5)
MAX_VALID_TOTAL = {"corners": 35, "yellow_cards": 20}
TARGETS = {
    "corners": ("home_corners", "away_corners", (7, 8, 9, 10)),
    "yellow_cards": ("home_yellow_cards", "away_yellow_cards", (3, 4, 5, 6)),
}


def negative_binomial_over(mean_count: float, shape: float, line: int) -> float:
    """P(X >= line+1), NB with E[X]=mean_count, Var=mean+mean^2/shape."""
    if (not math.isfinite(mean_count) or mean_count < 0
            or not math.isfinite(shape) or shape <= 0
            or not isinstance(line, int) or line < 0):
        raise ValueError("Invalid count distribution")
    if mean_count == 0:
        return 0.0
    p = math.exp(shape * (math.log(shape) - math.log(shape + mean_count)))
    below = p
    ratio = mean_count / (shape + mean_count)
    for count in range(1, line + 1):
        p *= (shape + count - 1) / count * ratio
        below += p
    return max(0.0, min(1.0, 1.0 - below))


def _shape(totals):
    """Prior-only method-of-moments dispersion, with Poisson limit."""
    m = mean(totals)
    if len(totals) < 3 or m < 0.01:
        return 1_000_000.0
    v = variance(totals)
    if v <= m:
        return 1_000_000.0
    return max(0.75, min(1_000_000.0, m * m / (v - m)))


def _valid_count(value, *, metric=None):
    # Reject implausibly high source totals without treating bad data as zero.
    ceiling = MAX_VALID_TOTAL.get(metric, 60)
    return type(value) is int and 0 <= value <= ceiling


def _rate(items, league_rate):
    return (sum(items) + PRIOR_MATCHES * league_rate) / (len(items) + PRIOR_MATCHES)


def predict_from_history(history, *, home_id, away_id, kickoff, as_of=None):
    """Predict using only completed, earlier same-league matches.

    history: dicts with kickoff, home_team_id, away_team_id, and measured
    full-time corner and yellow-card counts. Missing targets stay missing,
    never zero-filled. Source selection and status checks are in the adapter.
    """
    if (type(home_id) is not int or type(away_id) is not int
            or home_id <= 0 or away_id <= 0 or home_id == away_id
            or kickoff is None or kickoff.tzinfo is None):
        raise ValueError("Fixture requires distinct native canonical teams and aware kickoff")

    if as_of is not None:
        if as_of.tzinfo is None or as_of > kickoff:
            raise ValueError("Prediction as_of must be aware and before kickoff")
    cutoff = min(kickoff - SETTLEMENT_GAP, as_of or kickoff)
    earliest = kickoff - timedelta(days=HISTORY_DAYS)
    earlier = sorted(
        (r for r in history if r["kickoff"].tzinfo is not None
         and earliest <= r["kickoff"] < cutoff
         and (
             r.get("observed_at") is None  # pure function historical inputs
             or (r["observed_at"].tzinfo is not None
                 and r["observed_at"] < cutoff)
         )
         and r["home_team_id"] != r["away_team_id"]),
        key=lambda r: (r["kickoff"], r.get("match_id", 0)),
        reverse=True,
    )[:600]
    result = {
        "version": MODEL_VERSION,
        "status": "SHADOW_NOT_QUALIFIED",
        "is_experimental": True,
        "as_of": as_of or kickoff,
        "history_cutoff": cutoff,
        "corners": None,
        "yellow_cards": None,
    }
    for metric, (hf, af, lines) in TARGETS.items():
        rows = [r for r in earlier
                if _valid_count(r.get(hf), metric=metric)
                and _valid_count(r.get(af), metric=metric)]
        if len(rows) < MIN_LEAGUE_MATCHES:
            continue
        base_home = mean(r[hf] for r in rows)
        base_away = mean(r[af] for r in rows)
        if base_home < 0.1 or base_away < 0.1:
            continue

        # Venue-specific attack and concession observations. Only the
        # exact canonical IDs are used, never fuzzy team-name matching.
        h_for = [r[hf] for r in rows if r["home_team_id"] == home_id][:16]
        h_against = [r[af] for r in rows if r["home_team_id"] == home_id][:16]
        a_for = [r[af] for r in rows if r["away_team_id"] == away_id][:16]
        a_against = [r[hf] for r in rows if r["away_team_id"] == away_id][:16]
        if min(len(h_for), len(a_for)) < MIN_VENUE_MATCHES:
            continue

        home_lambda = math.sqrt(
            _rate(h_for, base_home) * _rate(a_against, base_home)
        )
        away_lambda = math.sqrt(
            _rate(a_for, base_away) * _rate(h_against, base_away)
        )
        total_lambda = home_lambda + away_lambda
        shape = _shape([r[hf] + r[af] for r in rows])
        totals = []
        for line in lines:
            over = negative_binomial_over(total_lambda, shape, line)
            totals.append({
                "label": f"{line}.5", "over": over,
                "under": 1.0 - over,
            })
        result[metric] = {
            "expected_total": round(total_lambda, 2),
            "expected_home": round(home_lambda, 2),
            "expected_away": round(away_lambda, 2),
            "lines": totals,
            "league_matches": len(rows),
            "home_venue_matches": len(h_for),
            "away_venue_matches": len(a_for),
            "dispersion_shape": round(shape, 4),
        }
    return result
