"""Independent shot-volume/quality scoring proxy and causal football forecast.

Not professional event-level xG: learns expected *goals* from aggregate
shot profiles, with overlapping on-target/box counts as separate ratios.
A frozen calibration is fitted on earlier complete matches only.
Forecasts use exclusively lagged finalized, unchanged team statistics.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from math import exp, isfinite, log, log1p, sqrt
from random import Random
from statistics import mean
import numpy as np
from scipy.optimize import minimize

FIELDS = ("home_shots", "away_shots", "home_shots_on_goal", "away_shots_on_goal",
          "home_shots_inside_box", "away_shots_inside_box")
LABELS = ("H", "D", "A")
EMBARGO = timedelta(hours=72)
MAX_GOALS = 14
MIN_TRAIN = 160
MIN_LEAGUE_MATCHES = 30
MIN_TEAM_MATCHES = 4
MAX_AGE = timedelta(days=365)
DECAY_DAYS = 120.0
GOALS_CAP = (0.25, 4.5)
WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)


def clean_count(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(v) or v < 0 or v > 70 or int(v) != v:
        return None
    return int(v)


def valid_event(e):
    if (e.get("kickoff") is None or e.get("updated_at") is None
            or e.get("result_updated_at") is None):
        return False
    if not all(clean_count(e.get(k)) is not None for k in FIELDS):
        return False
    if any(e[f"{s}_shots_on_goal"] > e[f"{s}_shots"] or
           e[f"{s}_shots_inside_box"] > e[f"{s}_shots"]
           for s in ("home", "away")):
        return False
    for k in ("home_goals", "away_goals"):
        if clean_count(e.get(k)) is None:
            return False
    return bool(e.get("home_id") and e.get("away_id") and e.get("tournament_id"))


def observed_before(e, as_of):
    return (e["kickoff"] + EMBARGO <= as_of
            and e["updated_at"] <= as_of
            and e["result_updated_at"] <= as_of)


def shot_features(shots, on_target, box):
    """Overlapping sets are RATES, never added as independent shot counts."""
    if shots == 0:
        return np.asarray((1., 0., 0., 0.), dtype=float)
    return np.asarray((1., log1p(shots), on_target/shots, box/shots), dtype=float)


def fit_proxy(events, *, as_of):
    """Learn Poisson expected goals from past shots only; freeze coefficients."""
    x, y = [], []
    for e in events:
        if not valid_event(e) or not observed_before(e, as_of):
            continue
        for side in ("home", "away"):
            x.append(shot_features(e[f"{side}_shots"], e[f"{side}_shots_on_goal"],
                                   e[f"{side}_shots_inside_box"]))
            y.append(e[f"{side}_goals"])
    if len(x) < 2*MIN_TRAIN:
        return None
    design = np.asarray(x, dtype=float)
    target = np.asarray(y, dtype=float)
    # Proper Poisson negative log likelihood; ridge stops extreme weights.
    # Intercept receives no shrinkage. Penalty fixed ex ante.
    def objective(beta):
        z = np.clip(design@beta, -4.0, 3.0)
        intensity = np.exp(z)
        penalty = 8.0*sum(beta[1:]**2)
        return float(np.sum(intensity-target*z)+penalty)
    initial = np.array((log(max(.1, float(mean(y)))), .0, .0, .0))
    opt = minimize(objective, initial, method="L-BFGS-B",
                   bounds=((-3., 2.), (-2., 2.), (-2., 2.), (-2., 2.)),
                   options={"maxiter": 250})
    if not opt.success or not np.all(np.isfinite(opt.x)):
        return None
    return tuple(float(v) for v in opt.x)


def shot_proxy(event, side, beta):
    values = shot_features(event[f"{side}_shots"],
                           event[f"{side}_shots_on_goal"],
                           event[f"{side}_shots_inside_box"])
    return max(.05, min(6.0, exp(float(values@np.asarray(beta)))))


def _weighted(samples, baseline):
    # n prior matches prevent 4 recent weird matches from dominating.
    if not samples:
        return baseline
    total = sum(w for w, _ in samples)
    return (5.0*baseline+sum(w*v for w, v in samples))/(5.0+total)


def goals_lambdas(target, history, beta, *, as_of, source="shot"):
    """Match- and tournament-aware attack vs defense using lagged observations."""
    league = [e for e in history if valid_event(e)
              and e["tournament_id"] == target["tournament_id"]
              and observed_before(e, as_of)
              and timedelta(0) <= as_of-e["kickoff"] <= MAX_AGE]
    if len(league) < MIN_LEAGUE_MATCHES:
        return None
    history_values = []
    for e in league:
        if source == "shot":
            home, away = shot_proxy(e, "home", beta), shot_proxy(e, "away", beta)
        elif source == "goals":
            home, away = float(e["home_goals"]), float(e["away_goals"])
        else:
            raise ValueError("unsupported source")
        days = (as_of-e["kickoff"]).total_seconds()/86400
        weight = exp(-days/DECAY_DAYS)
        history_values.append((e, home, away, weight))

    mean_home = sum(h*w for _, h, _, w in history_values)/sum(w for _, _, _, w in history_values)
    mean_away = sum(a*w for _, _, a, w in history_values)/sum(w for _, _, _, w in history_values)
    league_mean = max(.15, (mean_home+mean_away)/2)
    profiles = defaultdict(lambda: {"for": [], "against": []})
    counts = defaultdict(int)
    for e, home, away, w in history_values:
        hid, aid = e["home_id"], e["away_id"]
        profiles[hid]["for"].append((w, home))
        profiles[hid]["against"].append((w, away))
        profiles[aid]["for"].append((w, away))
        profiles[aid]["against"].append((w, home))
        counts[hid] += 1
        counts[aid] += 1
    hid, aid = target["home_id"], target["away_id"]
    if counts[hid] < MIN_TEAM_MATCHES or counts[aid] < MIN_TEAM_MATCHES:
        return None
    ha = _weighted(profiles[hid]["for"], league_mean)/league_mean
    ad = _weighted(profiles[aid]["against"], league_mean)/league_mean
    aa = _weighted(profiles[aid]["for"], league_mean)/league_mean
    hd = _weighted(profiles[hid]["against"], league_mean)/league_mean
    home_lambda = mean_home*sqrt(max(.05, ha*ad))
    away_lambda = mean_away*sqrt(max(.05, aa*hd))
    return tuple(max(GOALS_CAP[0], min(GOALS_CAP[1], v))
                 for v in (home_lambda, away_lambda))


def poisson_probs(lam):
    term = exp(-lam)
    out = [term]
    for i in range(1, MAX_GOALS+1):
        term *= lam/i
        out.append(term)
    z = sum(out)
    return [p/z for p in out]


def score_distribution(lh, la):
    hp, ap = poisson_probs(lh), poisson_probs(la)
    result = {"H": 0., "D": 0., "A": 0., "OU25": 0., "BTTS": 0.,
              "lambda_home": lh, "lambda_away": la}
    for i, hi in enumerate(hp):
        for j, aj in enumerate(ap):
            p = hi*aj
            result["H" if i > j else "D" if i == j else "A"] += p
            if i+j > 2:
                result["OU25"] += p
            if i and j:
                result["BTTS"] += p
    return result


def blend_probs(a, b, weight):
    return {k: weight*a[k]+(1-weight)*b[k]
            for k in ("H", "D", "A", "OU25", "BTTS")}


def result_metrics(p, home, away):
    outcome = "H" if home > away else "D" if home == away else "A"
    outcome_i = LABELS.index(outcome)
    ph, pd, pa = p["H"], p["D"], p["A"]
    # 1X2 ordered HOME–DRAW–AWAY RPS uses cumulative goal-difference direction.
    rps = ((ph - (1. if outcome_i == 0 else 0.))**2 +
           (ph+pd - (1. if outcome_i <= 1 else 0.))**2)/2
    brier = sum((p[k]-(1. if k == outcome else 0.))**2 for k in LABELS)
    ll = -log(max(1e-12, p[outcome]))
    def binary_ll(est, flag):
        v = est if flag else 1-est
        return -log(max(1e-12, v))
    result = {"rps": rps, "log_loss": ll, "brier": brier}
    if "OU25" in p and "BTTS" in p:
        result.update({
            "ou25_log_loss": binary_ll(p["OU25"], home+away >= 3),
            "btts_log_loss": binary_ll(p["BTTS"], home > 0 and away > 0),
        })
    return result


def make_predictions(matches, stats, *, train_cutoff, test_cutoff, odds_by_match=None):
    """Train <train_cutoff, validate before test_cutoff, test >=test_cutoff.

    Stats available_at uses most recent update time; no historical revisions
    are reconstructed. Missing previous exact version is excluded fail-closed.
    The complete statistic of the target match is NEVER consulted for forecast.
    """
    odds_by_match = odds_by_match or {}
    training = [e for e in stats if e["kickoff"] < train_cutoff]
    beta = fit_proxy(training, as_of=train_cutoff)
    if beta is None:
        return {"error": "insufficient_timed_training_stats", "training_rows": len(training),
                "training_asof_eligible": sum(valid_event(e) and
                  observed_before(e, train_cutoff) for e in training)}
    records = []
    # Keep independent league universes separate. With many worldwide
    # fixtures this prevents O(all_matches * all_stats) rescans.
    stats_by_tournament = defaultdict(list)
    for e in stats:
        if valid_event(e):
            stats_by_tournament[e["tournament_id"]].append(e)
    for m in sorted(matches, key=lambda r: (r["kickoff"], r["id"])):
        if m["kickoff"] < train_cutoff:
            continue
        q = odds_by_match.get(m["id"])
        cutoff = q["captured_at"] if q else m["kickoff"]-timedelta(hours=24)
        if cutoff >= m["kickoff"] or cutoff < train_cutoff:
            continue
        target = {"home_id": m["home_id"], "away_id": m["away_id"],
                  "tournament_id": m["tournament_id"]}
        prior = stats_by_tournament.get(m["tournament_id"], ())
        shot = goals_lambdas(target, prior, beta, as_of=cutoff, source="shot")
        goals = goals_lambdas(target, prior, beta, as_of=cutoff, source="goals")
        if shot is None or goals is None:
            continue
        row = {"id": m["id"], "kickoff": m["kickoff"],
               "home": m["home_goals"], "away": m["away_goals"],
               "phase": "test" if m["kickoff"] >= test_cutoff else "validation",
               "shot": score_distribution(*shot),
               "goals": score_distribution(*goals),
               "market": q["probability"] if q else None}
        records.append(row)
    valid = [r for r in records if r["phase"] == "validation"]
    test = [r for r in records if r["phase"] == "test"]
    if len(valid) < 40:
        return {"error": "insufficient_causal_validation", "training_rows": len(training),
                "validation": len(valid), "test": len(test)}
    def rps_weight(w):
        return mean(result_metrics(blend_probs(r["shot"], r["goals"], w),
                                   r["home"], r["away"])["rps"] for r in valid)
    selected_weight = min(WEIGHTS, key=lambda w: (rps_weight(w), w))
    report = {"fit_n": sum(valid_event(e) and observed_before(e, train_cutoff)
                            for e in training),
              "model_coefficients": list(beta), "validation": len(valid),
              "test": len(test), "weight_from_validation": selected_weight}
    for name in ("shot", "goals", "selected", "market", "selected_matched"):
        scored = []
        for r in test:
            if name == "market":
                p = r["market"]
                if p is None:
                    continue
            elif name == "selected_matched":
                if r["market"] is None:
                    continue
                p = blend_probs(r["shot"], r["goals"], selected_weight)
            elif name == "selected":
                p = blend_probs(r["shot"], r["goals"], selected_weight)
            else:
                p = r[name]
            metrics = result_metrics(p, r["home"], r["away"])
            scored.append(metrics)
        report[name] = {"n": len(scored)}
        if scored:
            report[name].update({key: sum(x[key] for x in scored)/len(scored)
                                 for key in scored[0]})
    # Paired same-match comparison: group by kickoff day, not independent
    # match rows. Descriptive day-block confidence bounds, no tuning on test.
    comparisons = {}
    for name in ("goals", "market"):
        pairs = []
        for r in test:
            if name == "market" and r["market"] is None:
                continue
            selected = blend_probs(r["shot"], r["goals"], selected_weight)
            a = result_metrics(selected, r["home"], r["away"])["rps"]
            b = result_metrics(r[name], r["home"], r["away"])["rps"]
            pairs.append((r["kickoff"].date().isoformat(), a-b))
        groups = defaultdict(list)
        for day, delta in pairs:
            groups[day].append(delta)
        item = {"n": len(pairs), "days": len(groups)}
        if pairs:
            item["mean_rps_delta"] = sum(delta for _, delta in pairs)/len(pairs)
        if len(groups) >= 8:
            blocks = [(sum(xs), len(xs)) for _, xs in sorted(groups.items())]
            rng = Random(20261025)
            values = []
            for _ in range(1000):
                sample = rng.choices(blocks, k=len(blocks))
                values.append(sum(x for x, _ in sample)/sum(n for _, n in sample))
            values.sort()
            item["ci95_day"] = [values[24], values[974]]
        comparisons[name] = item
    report["paired_holdout_deltas"] = comparisons
    report["promotion_allowed"] = False
    return report
