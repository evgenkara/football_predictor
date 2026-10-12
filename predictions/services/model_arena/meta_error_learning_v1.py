"""Research-only prospective error learning: expert regret, correctness and abstention.

One row per match and market. All fitted transforms use chronological TRAIN only.
TEST is descriptive/exposed; no automatic selection, odds collection or DB writes.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import math

import numpy as np
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

VERSION = "meta_error_learning_v1"
SIDES = {"1X2": ("H", "D", "A"), "OU25": ("OVER", "UNDER"), "BTTS": ("YES", "NO")}
LABELS = {"1X2": "actual_1x2", "OU25": "actual_ou25", "BTTS": "actual_btts"}
MIN_TRAIN, MIN_VALID, MIN_TEST, MIN_EXPERT = 160, 60, 60, 120
EMBARGO = timedelta(days=3)
EPS = 1e-8

# Fixed, pre-match-only fields. Neither settlement nor performance fields can enter.
CONTEXT_FIELDS = {
    "m17_v3_predictability_router_v1": (
        "market_confidence", "market_margin", "market_v091_agree", "hours_t24_to_kickoff",
        "trust_tier",
    ),
    "m16g_1x2_fragility_shadow_v1": (
        "primary_fragility_score", "draw_pressure", "market_ha_gap", "dc_rho",
    ),
    "m16l_temporal_market_movement_shadow_v1": (
        "market_confidence", "market_margin", "movement_score", "market_ha_gap",
    ),
    "m17d_goal_market_router_shadow_v1": (
        "totals_gap", "btts_gap", "totals_model_support", "btts_model_support",
        "cross_market_coherence_residual", "market_logic_violation",
        "model_logic_violation", "route",
    ),
    "m17c_btts_model_decisiveness_shadow_v1": (
        "m13u_probability_yes", "m13u_probability_no", "model_gap", "decisiveness_deficit",
    ),
    "candidate_matrix_predictability_router_v1": (
        "ou25_tier", "btts_tier", "ou25_model_support", "ou25_market_support",
        "ou25_abs_disagreement", "btts_model_support", "btts_market_support",
        "btts_abs_disagreement", "cross_market_coherence_residual",
    ),
    "unified_market_pairwise_v2": (
        "rank_score", "rank_margin", "x1_market_support", "x1_market_margin",
    ),
    "value_router_v1": ("selected_odds", "edge", "rank_margin"),
    "cross_market_portfolio_v1": ("probability", "market_probability", "predicted_ev", "frozen_odds"),
    "cross_market_portfolio_v2": ("probability", "market_probability", "predicted_ev", "frozen_odds"),
}

CATEGORICAL = ("HIGH_TRUST", "MEDIUM_TRUST", "LOW_TRUST", "HIGH", "MEDIUM", "LOW",
               "TOTALS", "BTTS", "NO_PICK", "MARKET", "MODEL")


def dt(value):
    value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Timezone-naive decision")
    return value.astimezone(timezone.utc)


def vector(payload, sides):
    if not isinstance(payload, dict) or set(payload) != set(sides):
        return None
    try:
        v = np.array([payload[k] for k in sides], dtype=float)
    except (ValueError, TypeError):
        return None
    if not np.isfinite(v).all() or np.any(v < 0) or np.any(v > 1):
        return None
    if not (.995 <= v.sum() <= 1.005):
        return None
    return v / v.sum()


def safe_float(value):
    if isinstance(value, bool):
        return float(value)
    try:
        x = float(value)
    except (ValueError, TypeError):
        return 0.0
    return float(np.clip(x, -10, 10)) if math.isfinite(x) else 0.0


def context_vector(row, cutoff):
    result = []
    context = row.get("context") or {}
    for name, keys in CONTEXT_FIELDS.items():
        payload = context.get(name)
        timestamp = dt(payload["effective_at"]) if payload else None
        if timestamp is not None and timestamp > cutoff:
            raise ValueError(f"Post-cutoff router context: {name}")
        available = bool(payload)
        fields = payload.get("candidate") or {} if payload else {}
        result.extend([float(available), min((cutoff - timestamp).total_seconds() / 86400, 30)
                       if timestamp is not None else 0.0])
        for key in keys:
            value = fields.get(key)
            if key in {"trust_tier", "ou25_tier", "btts_tier", "route"}:
                result.extend([float(str(value).upper() == name) for name in CATEGORICAL])
            else:
                result.append(safe_float(value))
    return np.asarray(result, dtype=float)


def derived_experts(row, family, sides):
    src = row["models"][family]
    result = {}
    def add(name, payload):
        value = vector(payload, sides)
        if value is not None:
            result[name] = value
    add(str(src.get("source") or "PRIMARY"), src.get("probability"))
    expansion = row.get("feature_expansion") or {}
    if family == "1X2":
        add("M16G_DC", (expansion.get("x1") or {}).get("m2b"))
    elif family == "OU25":
        add("M16D_JOINT", src.get("joint_probability"))
        m14 = (expansion.get("ou25") or {}).get("m14")
        if isinstance(m14, dict) and m14.get("state_asof"):
            if dt(m14["state_asof"]) > dt(row["decision_asof"]):
                raise ValueError("Future M14 expert")
            add("M14", m14.get("probability"))
        value = (expansion.get("ou25") or {}).get("m2b_over_25")
        try:
            over = float(value)
        except (ValueError, TypeError):
            over = float("nan")
        if math.isfinite(over) and 0 <= over <= 1:
            add("M2B_TOTALS", {"OVER": over, "UNDER": 1.0 - over})
    else:
        add("M2B_BTTS", src.get("m2b_probability"))
    return result


def as_examples(features, targets):
    by_id = {}
    for target in targets:
        match_id = int(target["match_id"])
        if match_id in by_id:
            raise ValueError(f"Duplicate target {match_id}")
        by_id[match_id] = target
    rows, counts, seen = [], Counter(), set()
    for row in features:
        match_id = int(row["match_id"])
        if match_id in seen:
            raise ValueError(f"Multiple decision states for match {match_id} (one horizon required)")
        seen.add(match_id)
        kickoff, cutoff = dt(row["kickoff"]), dt(row["decision_asof"])
        if cutoff >= kickoff:
            raise ValueError(f"Post-kickoff decision {match_id}")
        target = by_id.get(match_id)
        if not target:
            counts["unsettled"] += 1
            continue
        if dt(target["kickoff"]) != kickoff:
            raise ValueError(f"Kickoff mismatch {match_id}")
        available_at = dt(target["result_available_at"]) if target.get("result_available_at") else kickoff + EMBARGO
        if available_at <= kickoff:
            raise ValueError(f"Result predates kickoff {match_id}")
        context = context_vector(row, cutoff)
        for family, sides in SIDES.items():
            model = row.get("models", {}).get(family)
            baseline = row.get("markets", {}).get(family)
            if not model or not baseline or not baseline.get("available"):
                counts[f"no_market_or_model_{family}"] += 1
                continue
            if dt(model["state_asof"]) > cutoff:
                raise ValueError(f"Future model {match_id} {family}")
            for prov in baseline.get("providers", {}).values():
                if prov.get("available") and dt(prov["captured_at"]) > cutoff:
                    raise ValueError(f"Future market {match_id} {family}")
            market = vector((baseline.get("consensus") or {}).get("probability"), sides)
            experts = derived_experts(row, family, sides)
            if market is None or not experts:
                counts[f"invalid_probabilities_{family}"] += 1
                continue
            outcome = target.get(LABELS[family])
            if outcome not in sides:
                counts[f"invalid_result_{family}"] += 1
                continue
            rows.append({
                "match_id": match_id, "kickoff": kickoff, "asof": cutoff,
                "result_available_at": available_at,
                "family": family, "market": market,
                "experts": experts, "context": context,
                "y": sides.index(outcome),
            })
    rows.sort(key=lambda r: (r["kickoff"], r["match_id"], r["family"]))
    return rows, dict(sorted(counts.items()))


def partition(rows):
    """Common fixture-wise 60/20/20 boundaries; no label-availability leakage."""
    matches = sorted({(r["kickoff"], r["match_id"]) for r in rows})
    if len(matches) < 300:
        return {"TRAIN": [], "VALIDATION": [], "TEST": []}, None
    valid_at, test_at = matches[int(.60 * len(matches))][0], matches[int(.80 * len(matches))][0]
    if valid_at >= test_at:
        return {"TRAIN": [], "VALIDATION": [], "TEST": []}, None
    # Shared cutoff boundaries prevent the same fixture or markets crossing splits.
    splits = {"TRAIN": [], "VALIDATION": [], "TEST": []}
    dropped = Counter()
    for row in rows:
        kickoff = row["kickoff"]
        if kickoff < valid_at - EMBARGO and row["result_available_at"] <= valid_at:
            splits["TRAIN"].append(row)
        elif valid_at <= kickoff < test_at - EMBARGO and row["result_available_at"] <= test_at:
            splits["VALIDATION"].append(row)
        elif kickoff >= test_at:
            splits["TEST"].append(row)
        else:
            dropped["purged_or_late_result"] += 1
    return splits, {
        "validation_start": valid_at.isoformat(), "test_start": test_at.isoformat(),
        "label_embargo_days": EMBARGO.days, "excluded": dict(dropped),
    }


def confidence(p):
    ordered = sorted(p, reverse=True)
    return float(ordered[0]), float(ordered[0] - ordered[1])


def entropy(p):
    return float(-np.sum(p * np.log(np.maximum(p, EPS))) / np.log(len(p)))


def features(row, candidate):
    market, p = row["market"], candidate
    mc, mm = confidence(market)
    ec, em = confidence(p)
    head = [
        mc, mm, entropy(market),
        ec, em, entropy(p),
        .5 * float(np.abs(market - p).sum()),
        float(np.argmax(market) == np.argmax(p)),
        float(p[np.argmax(market)] - market.max()),
        float((row["kickoff"] - row["asof"]).total_seconds() / 86400),
        float(np.max(p - market)),
    ]
    return np.r_[np.asarray(head, dtype=float), row["context"]]


def loss(p, y):
    return -math.log(max(float(p[y]), EPS))


def brier(p, y):
    onehot = np.zeros(len(p)); onehot[y] = 1.0
    return float(np.sum((p - onehot) ** 2))


def fit_models(rows):
    """TRAIN only: market failure classifier and per-expert failure+regret models."""
    output = {}
    for family in SIDES:
        cohort = [r for r in rows if r["family"] == family]
        if len(cohort) < MIN_TRAIN:
            continue
        market_y = [int(np.argmax(r["market"]) != r["y"]) for r in cohort]
        if len(set(market_y)) < 2:
            continue
        market_x = np.vstack([features(r, r["market"]) for r in cohort])
        market_gate = make_pipeline(StandardScaler(),
                                    LogisticRegression(C=.3, max_iter=300, random_state=0))
        market_gate.fit(market_x, market_y)
        by_expert = {}
        names = sorted({name for r in cohort for name in r["experts"]})
        for name in names:
            obs = [r for r in cohort if name in r["experts"]]
            if len(obs) < MIN_EXPERT:
                continue
            X = np.vstack([features(r, r["experts"][name]) for r in obs])
            errors = [int(np.argmax(r["experts"][name]) != r["y"]) for r in obs]
            if len(set(errors)) < 2:
                continue
            regrets = np.array([
                loss(r["experts"][name], r["y"]) - loss(r["market"], r["y"])
                for r in obs
            ])
            err = make_pipeline(StandardScaler(),
                                LogisticRegression(C=.3, max_iter=300, random_state=0))
            reg = make_pipeline(StandardScaler(), Ridge(alpha=40))
            err.fit(X, errors)
            reg.fit(X, np.clip(regrets, -2.0, 2.0))
            by_expert[name] = {"error": err, "regret": reg, "n_train": len(obs)}
        output[family] = {"market_error": market_gate,
                          "experts": by_expert, "train_n": len(cohort)}
    return output


def risks(row, trained):
    market_risk = float(trained["market_error"].predict_proba(
        [features(row, row["market"])])[0, 1])
    candidates = []
    for name, prediction in sorted(row["experts"].items()):
        model = trained["experts"].get(name)
        if model is None:
            continue
        X = [features(row, prediction)]
        candidates.append({
            "name": name,
            "error_risk": float(model["error"].predict_proba(X)[0, 1]),
            "predicted_excess_log_loss": float(model["regret"].predict(X)[0]),
        })
    return market_risk, candidates


def choose(row, trained):
    """Fixed policy: uncertain cases abstain; otherwise select only clear error lift."""
    market_risk, candidates = risks(row, trained)
    credible = [c for c in candidates if
                c["predicted_excess_log_loss"] < -.02 and
                c["error_risk"] < market_risk - .025]
    if credible:
        best = min(credible, key=lambda c: (c["predicted_excess_log_loss"],
                                            c["error_risk"], c["name"]))
        return "MODEL", best["name"], market_risk
    cutoff = .70 if row["family"] == "1X2" else .60
    if market_risk >= cutoff:
        return "NO_PICK", None, market_risk
    return "MARKET", None, market_risk


def evaluate(rows, models, policy=True):
    actions, market_loss, selected_loss, market_brier, selected_brier = Counter(), [], [], [], []
    market_error_y, market_error_prob = [], []
    selected_expert, tested = [], 0
    for row in rows:
        trained = models.get(row["family"])
        if trained is None:
            continue
        choice, name, risk = choose(row, trained) if policy else ("MARKET", None, None)
        actions[choice] += 1
        tested += 1
        if risk is not None:
            market_error_y.append(int(np.argmax(row["market"]) != row["y"]))
            market_error_prob.append(risk)
        if choice == "NO_PICK":
            continue
        p = row["experts"][name] if choice == "MODEL" else row["market"]
        if name:
            selected_expert.append(name)
        market_loss.append(loss(row["market"], row["y"]))
        selected_loss.append(loss(p, row["y"]))
        market_brier.append(brier(row["market"], row["y"]))
        selected_brier.append(brier(p, row["y"]))
    n = len(selected_loss)
    return {
        "n": tested, "selected_n": n,
        "coverage": n / tested if tested else 0.0,
        "actions": dict(sorted(actions.items())),
        "chosen_experts": dict(sorted(Counter(selected_expert).items())),
        "selected_log_loss": float(np.mean(selected_loss)) if n else None,
        "matched_market_log_loss": float(np.mean(market_loss)) if n else None,
        "selected_brier": float(np.mean(selected_brier)) if n else None,
        "matched_market_brier": float(np.mean(market_brier)) if n else None,
        "market_error_brier": (
            float(np.mean((np.array(market_error_y) - np.array(market_error_prob)) ** 2))
            if market_error_y else None
        ),
    }


def error_diagnostics(rows, fitted):
    """Observed expert errors and paired loss vs market; descriptive, not an optimization target."""
    by_expert = {}
    collective = Counter()
    for row in rows:
        trained = fitted.get(row["family"])
        if not trained:
            continue
        y = row["y"]
        predictions = row["experts"]
        if len(predictions) >= 2:
            collective["with_multiple_experts"] += 1
            if all(int(np.argmax(p)) != y for p in predictions.values()):
                collective["all_experts_wrong"] += 1
                if int(np.argmax(row["market"])) != y:
                    collective["market_also_wrong"] += 1
        for name, p in predictions.items():
            model = trained["experts"].get(name)
            if model is None:
                continue
            key = (row["family"], name)
            record = by_expert.setdefault(key, {"n": 0, "errors": [],
                            "predicted_errors": [], "actual_regrets": [], "predicted_regrets": []})
            X = [features(row, p)]
            record["n"] += 1
            record["errors"].append(int(np.argmax(p) != y))
            record["predicted_errors"].append(float(model["error"].predict_proba(X)[0, 1]))
            record["actual_regrets"].append(loss(p, y) - loss(row["market"], y))
            record["predicted_regrets"].append(float(model["regret"].predict(X)[0]))
    out = {}
    for (family, name), vals in sorted(by_expert.items()):
        errors = np.asarray(vals["errors"])
        predicted = np.asarray(vals["predicted_errors"])
        out[f"{family}:{name}"] = {
            "n": vals["n"], "actual_error_rate": float(np.mean(errors)),
            "predicted_error_rate": float(np.mean(predicted)),
            "error_brier": float(np.mean((errors - predicted) ** 2)),
            "actual_excess_log_loss": float(np.mean(vals["actual_regrets"])),
            "predicted_excess_log_loss": float(np.mean(vals["predicted_regrets"])),
        }
    return {"experts": out, "joint_failures": dict(sorted(collective.items()))}


def experiment(feature_rows, targets):
    samples, omissions = as_examples(feature_rows, targets)
    splits, boundaries = partition(samples)
    report = {"version": VERSION, "input_matches": len(feature_rows), "samples": len(samples),
              "skips": omissions, "boundaries": boundaries,
              "policy": {"minimum_expected_logloss_gain": .02, "minimum_error_risk_lift": .025,
                         "no_pick_market_risk_1x2": .70, "no_pick_binary_risk": .60},
              "markets": {}, "status": "RESEARCH_ONLY_NO_PROMOTION",
              "warning": "Historic holdout is descriptive and previously exposed; prospective follow-up required."}
    fitted = fit_models(splits["TRAIN"])
    for family in SIDES:
        part = {k: [r for r in v if r["family"] == family] for k, v in splits.items()}
        summary = {"counts": {k.lower(): len(v) for k, v in part.items()},
                   "expert_train_n": {n: m["n_train"] for n, m in
                                      fitted.get(family, {}).get("experts", {}).items()}}
        train = part["TRAIN"]
        valid = part["VALIDATION"]
        test = part["TEST"]
        if family not in fitted or len(train) < MIN_TRAIN or len(valid) < MIN_VALID or len(test) < MIN_TEST:
            summary["decision"] = "INSUFFICIENT_CAUSAL_DATA"
            report["markets"][family] = summary
            continue
        valid_raw = evaluate(valid, {family: fitted[family]}, policy=True)
        # Compare identical selected matches; abstention alone is not improvement.
        n_models = valid_raw["actions"].get("MODEL", 0)
        useful = (valid_raw["selected_n"] >= 40 and n_models >= 10 and
                  valid_raw["selected_log_loss"] is not None and
                  valid_raw["selected_log_loss"] <= valid_raw["matched_market_log_loss"] - .002 and
                  valid_raw["selected_brier"] <= valid_raw["matched_market_brier"])
        summary.update({
            "decision": "POLICY_RESEARCH" if useful else "MARKET_ONLY",
            "validation_raw_policy": valid_raw,
            "validation_expert_errors": error_diagnostics(valid, {family: fitted[family]}),
            "historical_test_expert_errors": error_diagnostics(test, {family: fitted[family]}),
            "historical_test_selected": evaluate(
                test, {family: fitted[family]}, policy=useful
            ),
            "test_policy_locked_by_validation": bool(useful),
        })
        report["markets"][family] = summary
    return report, fitted
