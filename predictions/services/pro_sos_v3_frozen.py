"""Frozen SOS v3 prospective goal-market evaluation; SHADOW only.

The weight, baseline dates and one-time persisted baseline are immutable.
Each later run reads the same locked prior. No model fitting or provider HTTP.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from statistics import mean

from predictions.services.pro_goal_temporal_validation import (
    GRID, MARKETS, MIN_LEAGUE_N, MIN_LEAGUES, MIN_TEST,
    _blend_scores, _day, _outcomes, _paired_interval, _prediction,
)
from predictions.services.pro_analytics_goals import _pmf

WEIGHT = 0.75
LOCK_VERSION = 1
# 21 complete UTC calendar days of historical calibration Sep 15–Oct 5,
# untouched 14-day test Oct 6–19. No historical results after Sep 14
# can ever contribute to the frozen prior.
PRIOR_END_EXCLUSIVE = datetime(2026, 9, 15, tzinfo=timezone.utc)
FORWARD_START = datetime(2026, 10, 20, tzinfo=timezone.utc)
MIN_PRIOR_MATCHES = 500
MIN_PRIOR_DAYS = 60
MIN_PRIOR_ACTIVE_DAYS = 30
MIN_PROSPECTIVE_ACTIVE_DAYS = 14
EPS = 1e-15


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def lock_digest(lock):
    return sha256(_canonical(lock).encode("utf-8")).hexdigest()


def build_lock(history):
    """Create the prior ONCE from causally earlier FT results, never future scores."""
    valid = []
    seen = set()
    for row in history:
        ts = row["kickoff"]
        if ts.tzinfo is None or ts.utcoffset() is None:
            raise ValueError("Historical FT timestamp must be timezone-aware")
        ts = ts.astimezone(timezone.utc)
        h, a = row["home_score"], row["away_score"]
        if (ts >= PRIOR_END_EXCLUSIVE
                or type(h) is not int or type(a) is not int
                or not 0 <= h < GRID or not 0 <= a < GRID):
            raise ValueError("Unsafe/invalid historical FT result in frozen prior")
        if row["id"] in seen:
            raise ValueError("Duplicate historical match ID")
        seen.add(row["id"])
        valid.append((ts, row["id"], h, a))
    valid.sort()
    days = {ts.date() for ts, _, _, _ in valid}
    if (len(valid) < MIN_PRIOR_MATCHES or len(days) < MIN_PRIOR_ACTIVE_DAYS
            or not days or (max(days) - min(days)).days + 1 < MIN_PRIOR_DAYS):
        raise ValueError("INSUFFICIENT_PRE_FREEZE_HISTORY")
    scores = [{"id": rid, "kickoff": ts.isoformat(), "h": h, "a": a}
              for ts, rid, h, a in valid]
    plain_rows = [{"home_score": h, "away_score": a}
                  for _, _, h, a in valid]
    return {
        "version": LOCK_VERSION,
        "model": "SOS_V3_JOINT_1X2_REWEIGHTED",
        "sos_joint_weight": WEIGHT,
        "prior_end_exclusive_utc": PRIOR_END_EXCLUSIVE.isoformat(),
        "prospective_from_utc": FORWARD_START.isoformat(),
        "historical_n": len(valid),
        "historical_calendar_days": (max(days) - min(days)).days + 1,
        "historical_active_days": len(days),
        "history_sha256": sha256(_canonical(scores).encode("utf-8")).hexdigest(),
        "mean_home_goals": mean(h for _, _, h, _ in valid),
        "mean_away_goals": mean(a for _, _, _, a in valid),
        "market_prevalence": {
            market: mean(_outcomes(row)[market] for row in plain_rows)
            for market in MARKETS
        },
    }


def validate_lock(lock):
    """Reject edited weights/cutoffs, malformed priors, and incomplete freezes."""
    if (not isinstance(lock, dict) or lock.get("version") != LOCK_VERSION
            or lock.get("model") != "SOS_V3_JOINT_1X2_REWEIGHTED"
            or type(lock.get("sos_joint_weight")) is not float
            or lock["sos_joint_weight"] != WEIGHT
            or lock.get("prior_end_exclusive_utc") != PRIOR_END_EXCLUSIVE.isoformat()
            or lock.get("prospective_from_utc") != FORWARD_START.isoformat()
            or not isinstance(lock.get("history_sha256"), str)
            or len(lock["history_sha256"]) != 64
            or type(lock.get("historical_n")) is not int
            or lock["historical_n"] < MIN_PRIOR_MATCHES
            or type(lock.get("historical_calendar_days")) is not int
            or lock["historical_calendar_days"] < MIN_PRIOR_DAYS
            or type(lock.get("historical_active_days")) is not int
            or lock["historical_active_days"] < MIN_PRIOR_ACTIVE_DAYS):
        raise ValueError("Invalid frozen SOS v3 lock")
    for key in ("mean_home_goals", "mean_away_goals"):
        value = lock.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 15:
            raise ValueError("Invalid frozen prior goal rate")
    rates = lock.get("market_prevalence")
    if not isinstance(rates, dict) or set(rates) != set(MARKETS):
        raise ValueError("Invalid frozen market base rates")
    if any(type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 1
           for v in rates.values()):
        raise ValueError("Invalid frozen market probability")
    return lock


def evaluate_frozen(rows, lock):
    """Score only truly new settled pre-kickoff predictions with no refitting."""
    lock = validate_lock(lock)
    base = lock["market_prevalence"]
    ph = _pmf(lock["mean_home_goals"], GRID)
    pa = _pmf(lock["mean_away_goals"], GRID)
    deltas = {name: [] for name in (*MARKETS, "exact_score")}
    leagues = defaultdict(lambda: defaultdict(list))
    rejected, duplicate, seen = 0, 0, set()
    dates = set()
    for row in sorted(rows, key=lambda r: (r["kickoff"], r["id"])):
        # Caller may supply multiple snapshots for a fixture. A match counts once.
        match_id = row["match_id"]
        if match_id in seen:
            duplicate += 1
            continue
        seen.add(match_id)
        ts = row["kickoff"]
        if (ts.tzinfo is None or ts.utcoffset() is None
                or ts.astimezone(timezone.utc) < FORWARD_START
                or any(row[k] is None or row[k].tzinfo is None
                       for k in ("generated_at", "data_cutoff", "artifact_fit_cutoff"))
                or not (row["data_cutoff"] <= row["generated_at"] < ts)
                or not row["data_cutoff"] < ts
                or not row["artifact_fit_cutoff"] <= row["generated_at"]
                or not row["artifact_fit_cutoff"] <= FORWARD_START):
            rejected += 1
            continue
        try:
            prior, sos, p0, p1 = _prediction(
                row, lock["mean_home_goals"], lock["mean_away_goals"]
            )
            h, a = row["home_score"], row["away_score"]
            if type(h) is not int or type(a) is not int or not 0 <= h < GRID or not 0 <= a < GRID:
                raise ValueError("Score is outside certified grid")
            truth = _outcomes(row)
            probs = _blend_scores(prior, sos, WEIGHT)
            p = max((1 - WEIGHT) * p0 + WEIGHT * p1, EPS)
            benchmark = max(ph[h] * pa[a], EPS)
            d = _day(ts)
            league = str(row["match__tournament_id"])
            current = {
                market: (probs[market] - truth[market])**2
                        - (base[market] - truth[market])**2
                for market in MARKETS
            }
            current["exact_score"] = -math.log(p) + math.log(benchmark)
        except (ValueError, TypeError, OverflowError, IndexError, KeyError, ZeroDivisionError):
            rejected += 1
            continue
        dates.add(d)
        for name, delta in current.items():
            deltas[name].append((d, delta))
            leagues[name][league].append(delta)
    n = len(deltas["exact_score"])
    enough = n >= MIN_TEST and len(dates) >= MIN_PROSPECTIVE_ACTIVE_DAYS
    output = {
        "status": "SHADOW_ONLY" if enough else "COLLECTING_NEW_MATCHES",
        "auto_publish": False,
        "sos_joint_weight": WEIGHT,
        "weight_selection": "FROZEN_NO_REFIT",
        "frozen_lock_sha256": lock_digest(lock),
        "prior_end_exclusive_utc": lock["prior_end_exclusive_utc"],
        "prospective_from_utc": lock["prospective_from_utc"],
        "settled_matches": n,
        "active_utc_days": len(dates),
        "duplicate_snapshots_skipped": duplicate,
        "rejected_snapshots": rejected,
        "minimum_matches": MIN_TEST,
        "minimum_utc_days": MIN_PROSPECTIVE_ACTIVE_DAYS,
        "metrics": {},
    }
    for name, entries in deltas.items():
        summary = _paired_interval(entries)
        ranked = sorted(
            ((league, mean(values), len(values)) for league, values in leagues[name].items()
             if len(values) >= MIN_LEAGUE_N),
            key=lambda x: (-x[2], x[0]),
        )
        worse = sum(diff > 0 for _, diff, _ in ranked)
        ci = summary["day_bootstrap_ci95"]
        qualifies = bool(
            enough and WEIGHT > 0 and ci and ci[1] < 0
            and len(ranked) >= MIN_LEAGUES and worse * 3 <= len(ranked)
        )
        output["metrics"][name] = {
            **summary,
            "metric": ("exact_score_logloss_delta_vs_prior_poisson"
                       if name == "exact_score" else "brier_delta_vs_frozen_prevalence"),
            "leagues_with_50plus": len(ranked),
            "leagues_worse_than_baseline": worse,
            "evidence": ("PASS_SHADOW_GATE" if qualifies
                         else "INSUFFICIENT_EVIDENCE"),
            "top_leagues": [
                {"tournament_id": league, "n": count, "delta": round(diff, 6)}
                for league, diff, count in ranked[:12]
            ],
        }
    return output
