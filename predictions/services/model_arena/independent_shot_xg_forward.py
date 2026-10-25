"""Forward-only own-shot-xG challenger.

Historical archive is used ONLY for a model fitted *today* and for lagged
profiles predicting future fixtures. It is never presented as an historical
pre-match replay because current MatchStatistics may have been backfilled.
No dependencies on bookmaker odds or target-match statistics.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from json import dumps
from math import isfinite

from . import independent_shot_xg_v1 as shot


def training_set(rows, as_of):
    """Current normalized history is usable for forward fit, not past replays."""
    eligible = []
    counters = Counter()
    seen = set()
    for event in rows:
        key = event["id"]
        if key in seen:
            raise ValueError("duplicate canonical match in training")
        seen.add(key)
        if not shot.valid_event(event):
            counters["invalid_or_missing_stats"] += 1
        elif not shot.observed_before(event, as_of):
            counters["late_or_not_final_at_freeze"] += 1
        else:
            eligible.append(event)
    eligible.sort(key=lambda v: (v["kickoff"], v["id"]))
    return eligible, dict(counters)


def trained_model(rows, as_of):
    eligible, reasons = training_set(rows, as_of)
    beta = shot.fit_proxy(eligible, as_of=as_of)
    if beta is None:
        return None, eligible, reasons
    fields = ["id", "kickoff", "updated_at", "result_updated_at",
              "home_goals", "away_goals", *shot.FIELDS]
    fingerprints = [{key: (e[key].isoformat() if hasattr(e[key], "isoformat")
                           else e[key]) for key in fields}
                    for e in eligible]
    ledger_digest = sha256(dumps(fingerprints, sort_keys=True,
                                 separators=(",", ":")).encode()).hexdigest()
    return {"experiment": "independent_shot_xg_forward_v1",
            "created_at": as_of.isoformat(),
            "training_rows": len(eligible),
            "training_digest": ledger_digest,
            "coefficients": list(beta),
            "promotion_allowed": False,
            "betting_allowed": False,
            "mode": "prospective_only"}, eligible, reasons


def forward_predictions(matches, history, model, as_of):
    """Score target fixtures with only lagged, already available team history."""
    beta = model["coefficients"]
    if len(beta) != 4 or any(not isinstance(x, (float, int)) or
                             not isfinite(x) for x in beta):
        raise ValueError("invalid frozen regression")
    if model.get("promotion_allowed") is not False:
        raise ValueError("unsafe model freeze")
    by_league = defaultdict(list)
    for e in history:
        if shot.valid_event(e) and shot.observed_before(e, as_of):
            by_league[e["tournament_id"]].append(e)
    outputs = []
    reasons = Counter()
    seen = set()
    for match in sorted(matches, key=lambda r: (r["kickoff"], r["id"])):
        mid = match["id"]
        if mid in seen:
            raise ValueError("duplicate future match")
        seen.add(mid)
        if match["kickoff"] <= as_of:
            reasons["already_started"] += 1
            continue
        if match["home_id"] == match["away_id"]:
            reasons["invalid_identity"] += 1
            continue
        league_history = by_league.get(match["tournament_id"], [])
        target = {"home_id": match["home_id"], "away_id": match["away_id"],
                  "tournament_id": match["tournament_id"]}
        forecast = shot.goals_lambdas(target, league_history, beta,
                                     as_of=as_of, source="shot")
        baseline = shot.goals_lambdas(target, league_history, beta,
                                     as_of=as_of, source="goals")
        if forecast is None or baseline is None:
            reasons["insufficient_team_or_league_history"] += 1
            continue
        probs = shot.score_distribution(*forecast)
        controls = shot.score_distribution(*baseline)
        outputs.append({
            "experiment": model["experiment"],
            "model_created_at": model["created_at"],
            "decision_asof": as_of.isoformat(),
            "match_id": mid,
            "kickoff": match["kickoff"].isoformat(),
            "home_team_id": match["home_id"],
            "away_team_id": match["away_id"],
            "tournament_id": match["tournament_id"],
            "shot_proxy": probs,
            "goals_baseline": controls,
            "betting_allowed": False,
            "status": "FROZEN_RESEARCH_PREDICTION",
        })
    return outputs, dict(reasons)
