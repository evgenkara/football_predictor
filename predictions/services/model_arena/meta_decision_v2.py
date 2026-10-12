"""Multi-expert pre-match trust learning, offline only.

Uses only whitelisted point-in-time Candidate Matrix v2 features; targets are read
separately. Neither this module nor its management command uses the database.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import gzip
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import softmax

VERSION = "meta_decision_v2_multi_expert"
SIDES = {"1X2": ("H", "D", "A"), "OU25": ("OVER", "UNDER"), "BTTS": ("YES", "NO")}
MODEL_KEYS = {"1X2": "actual_1x2", "OU25": "actual_ou25", "BTTS": "actual_btts"}
EXPERT_FIELDS = ("m2b", "m3b", "m4", "m5", "m6", "all5_avg", "fp3_avg", "rich_avg")
MIN_TRAIN = 40
MIN_VALID = 15
MIN_TEST = 15
PURGE_HOURS = 48
EPS = 1e-12
L2 = 3.0


def read_jsonl(path):
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def digest(path):
    hasher = sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def aware(value):
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timezone-naive timestamp")
    return parsed.astimezone(timezone.utc)


def vector(raw, sides):
    """Decode frozen pre-match probabilities, never synthesize missing sides."""
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == len(sides):
        try:
            result = np.asarray(raw, dtype=float)
        except (TypeError, ValueError):
            return None
        if np.isfinite(result).all() and np.all((result >= 0) & (result <= 1)) and 0.995 <= result.sum() <= 1.005:
            return result / result.sum()
        return None
    if not isinstance(raw, dict):
        return None
    if "probabilities" in raw and isinstance(raw["probabilities"], dict):
        raw = raw["probabilities"]
    aliases = {
        "H": ("H", "HOME", "home", "p_home", "prob_home", "home_win"),
        "D": ("D", "DRAW", "draw", "p_draw", "prob_draw"),
        "A": ("A", "AWAY", "away", "p_away", "prob_away", "away_win"),
        "OVER": ("OVER", "over", "over_25", "p_over"),
        "UNDER": ("UNDER", "under", "under_25", "p_under"),
        "YES": ("YES", "yes"), "NO": ("NO", "no"),
    }
    values = []
    for side in sides:
        found = [raw[key] for key in aliases[side] if key in raw]
        if len(found) != 1:
            return None
        values.append(found[0])
    try:
        result = np.array(values, dtype=float)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(result).all() or np.any(result < 0) or np.any(result > 1):
        return None
    if not (0.995 <= result.sum() <= 1.005):
        return None
    return result / result.sum()


def binary_over(p):
    try:
        p = float(p)
    except (ValueError, TypeError):
        return None
    if not np.isfinite(p) or p < 0 or p > 1:
        return None
    return np.array([p, 1.0 - p])


def build_examples(features, targets):
    """One match/decision/market is one sample; no label-derived features."""
    outcomes = {}
    for target in targets:
        match = int(target["match_id"])
        if match in outcomes:
            raise ValueError(f"Duplicate target {match}")
        outcomes[match] = target
    examples, seen, skipped = [], set(), Counter()
    for row in features:
        match = int(row["match_id"])
        kickoff, decision = aware(row["kickoff"]), aware(row["decision_asof"])
        if decision >= kickoff or (kickoff - decision).total_seconds() > 7 * 86400:
            raise ValueError(f"Non-causal decision {match}")
        key = (match, decision.isoformat())
        if key in seen:
            raise ValueError(f"Duplicate decision {key}")
        seen.add(key)
        target = outcomes.get(match)
        if target is None:
            skipped["unsettled"] += 1
            continue
        if aware(target["kickoff"]) != kickoff:
            raise ValueError(f"Kickoff mismatch {match}")
        status = str(target.get("status") or "").strip().lower()
        if status in {"aet", "pen", "penalties", "after extra time", "after penalties"}:
            skipped["extra_time_or_penalties"] += 1
            continue
        models = row["models"]
        markets = row["markets"]
        for family, sides in SIDES.items():
            current = models.get(family, {})
            if current.get("probability") is None:
                continue
            state_asof = aware(current["state_asof"])
            if state_asof > decision or state_asof >= kickoff:
                raise ValueError(f"Future expert {family}: {match}")
            market_info = markets.get(family, {})
            for provider in market_info.get("providers", {}).values():
                if provider.get("available") and aware(provider["captured_at"]) > decision:
                    raise ValueError(f"Future odds {family}: {match}")
            odds_available = bool(market_info.get("available"))
            true_market = vector((market_info.get("consensus") or {}).get("probability"), sides) if odds_available else None
            if odds_available and true_market is None:
                skipped[f"invalid_market_{family}"] += 1
                continue
            label = target.get(MODEL_KEYS[family])
            if label not in sides:
                skipped[f"invalid_label_{family}"] += 1
                continue
            primary = vector(current["probability"], sides)
            if primary is None:
                skipped[f"invalid_primary_{family}"] += 1
                continue
            # A missing bookmaker 1X2 quote is NEVER invented. In that cohort,
            # compare football experts with V091 explicitly, not with the market.
            if true_market is None:
                if family != "1X2":
                    skipped[f"no_market_{family}"] += 1
                    continue
                reference, reference_kind = primary, "V091_REFERENCE_NO_ODDS"
                skipped["no_market_1X2_reference_v091"] += 1
            else:
                reference, reference_kind = true_market, "MARKET"
            experts = {}

            def add_expert(name, candidate):
                if candidate is not None and name not in experts:
                    experts[name] = candidate

            if reference_kind == "MARKET":
                add_expert(current.get("source", "PRIMARY"), primary)
            if family == "OU25":
                add_expert("M16D_JOINT", vector(current.get("joint_probability"), sides))
                expanded = (row.get("feature_expansion") or {}).get("ou25") or {}
                add_expert("M2B_TOTALS", binary_over(expanded.get("m2b_over_25")))
            elif family == "BTTS":
                add_expert("M2B_BTTS", vector(current.get("m2b_probability"), sides))
            else:
                expanded = (row.get("feature_expansion") or {}).get("x1") or {}
                for name in EXPERT_FIELDS:
                    add_expert("X1_" + name.upper(), vector(expanded.get(name), sides))

            if not experts or (reference_kind == "MARKET" and len(experts) < 2):
                skipped[f"single_expert_{family}"] += 1
                continue
            # Avoid counting an identical copy as an independent expert.
            experts = {n: v for n, v in experts.items() if not np.allclose(v, reference, atol=1e-12)}
            if not experts:
                skipped[f"no_distinct_expert_{family}"] += 1
                continue
            examples.append({
                "match_id": match, "kickoff": kickoff, "decision": decision,
                "family": family, "market": reference, "reference_kind": reference_kind, "experts": experts,
                "y": sides.index(label), "provider_count": int(market_info.get("provider_count") or 0),
            })
    examples.sort(key=lambda x: (x["kickoff"], x["match_id"], x["decision"], x["family"]))
    return examples, dict(sorted(skipped.items()))


def split_examples(examples):
    """Outcome-blind chronological split with 48h label embargo on both boundaries.

    Select cuts using only kickoff timestamps and sample counts, never results,
    model scores, or subsequent performance. Return insufficiency honestly when
    the calendar has fewer than three separated blocks.
    """
    times = sorted({e["kickoff"] for e in examples})
    empty = {"TRAIN": [], "VALIDATION": [], "TEST": []}
    if len(times) < 3:
        return empty, None
    count = Counter(e["kickoff"] for e in examples)
    prefix = [0]
    for time in times:
        prefix.append(prefix[-1] + count[time])
    total = prefix[-1]
    embargo = timedelta(hours=PURGE_HOURS)
    before = [bisect_left(times, t - embargo) for t in times]
    best, best_score = None, None

    for i in range(1, len(times) - 1):
        train_n = prefix[before[i]]
        if train_n < MIN_TRAIN:
            continue
        for j in range(i + 1, len(times)):
            valid_n = prefix[max(i, before[j])] - prefix[i]
            test_n = total - prefix[j]
            if valid_n < MIN_VALID or test_n < MIN_TEST:
                continue
            used = train_n + valid_n + test_n
            # Prefer 60/20/20 of *eligible* examples while retaining coverage.
            score = (abs(train_n / used - .60) +
                     abs(valid_n / used - .20) +
                     abs(test_n / used - .20) +
                     2.0 * (total - used) / total)
            identity = (score, i, j)
            if best_score is None or identity < best_score:
                best_score, best = identity, (times[i], times[j])
    if best is None:
        # Two independent chronological blocks support development only.
        # No out-of-sample TEST performance can be claimed in this regime.
        dev_candidates = []
        for i in range(1, len(times)):
            train_n, validation_n = prefix[before[i]], total - prefix[i]
            if train_n >= MIN_TRAIN and validation_n >= MIN_VALID:
                score = (abs(train_n / (train_n + validation_n) - .75),
                         -(train_n + validation_n), i)
                dev_candidates.append((score, times[i]))
        if not dev_candidates:
            return empty, {"reason": "NO_SEPARATED_CALENDAR_BLOCKS",
                           "unique_kickoffs": len(times),
                           "first_kickoff": times[0].isoformat(),
                           "last_kickoff": times[-1].isoformat(),
                           "label_embargo_hours": PURGE_HOURS}
        val_boundary = min(dev_candidates)[1]
        splits = {"TRAIN": [e for e in examples if e["kickoff"] < val_boundary - embargo],
                  "VALIDATION": [e for e in examples if e["kickoff"] >= val_boundary],
                  "TEST": []}
        return splits, {"validation_start": val_boundary.isoformat(),
                        "test_start": None, "label_embargo_hours": PURGE_HOURS,
                        "reason": "DEVELOPMENT_ONLY_NO_UNSEEN_TEST"}
    val_boundary, test_boundary = best
    splits = {"TRAIN": [], "VALIDATION": [], "TEST": []}
    for example in examples:
        kick = example["kickoff"]
        if kick < val_boundary - embargo:
            splits["TRAIN"].append(example)
        elif val_boundary <= kick < test_boundary - embargo:
            splits["VALIDATION"].append(example)
        elif kick >= test_boundary:
            splits["TEST"].append(example)
    return splits, {"validation_start": val_boundary.isoformat(),
                    "test_start": test_boundary.isoformat(),
                    "label_embargo_hours": PURGE_HOURS,
                    "eligible_samples": total,
                    "purged_samples": total - sum(len(v) for v in splits.values())}

def candidate_features(example, name):
    """Only pre-match disagreement and confidence; no labels or current performance."""
    market, expert = example["market"], example["experts"][name]
    return np.array([
        float(expert.max()), float(np.sort(expert)[-1] - np.sort(expert)[-2]),
        float(.5 * np.abs(expert - market).sum()),
        float(np.argmax(expert) == np.argmax(market)),
        float(expert[np.argmax(market)] - market.max()),
        float(np.log1p(example["provider_count"])),
        float((example["kickoff"] - example["decision"]).total_seconds() / 3600),
    ])


class TrustGate:
    def __init__(self, names, means, scales, theta):
        self.names = tuple(names)
        self.means = means
        self.scales = scales
        self.theta = theta

    def predict(self, examples):
        result = []
        for example in examples:
            active = [name for name in self.names if name in example["experts"]]
            if not active:
                result.append(example["market"].copy())
                continue
            feats = np.vstack([candidate_features(example, name) for name in active])
            normalized = (feats - self.means) / self.scales
            logits = np.r_[0.0, [self.theta[1 + self.names.index(name)] +
                float(normalized[i] @ self.theta[1 + len(self.names):]) + self.theta[0]
                for i, name in enumerate(active)]]
            weights = softmax(logits)
            vectors = np.vstack([example["market"]] + [example["experts"][name] for name in active])
            result.append(weights @ vectors)
        return result

    def serialize(self):
        return {"experts": list(self.names), "means": self.means.tolist(),
                "scales": self.scales.tolist(), "theta": self.theta.tolist(), "l2": L2}


def fit_gate(examples):
    names = sorted({name for ex in examples for name in ex["experts"]})
    if not names or len(examples) < MIN_TRAIN:
        raise ValueError("Insufficient TRAIN examples")
    rows = [candidate_features(ex, name) for ex in examples for name in names if name in ex["experts"]]
    matrix = np.vstack(rows)
    means, scales = matrix.mean(axis=0), matrix.std(axis=0)
    scales[scales < 1e-9] = 1
    flat = []
    for example in examples:
        active = [name for name in names if name in example["experts"]]
        f = np.vstack([candidate_features(example, name) for name in active])
        f = (f - means) / scales
        actual = np.array([example["market"][example["y"]]] +
                          [example["experts"][name][example["y"]] for name in active])
        flat.append((np.array([names.index(name) for name in active]), f, actual))

    # Market logit=0; experts have identity intercepts and shared regime slopes.
    def objective(theta):
        total, gradient = 0.0, np.zeros_like(theta)
        for indices, features, actual in flat:
            logits = np.r_[0.0, theta[0] + theta[1 + indices] +
                            features @ theta[1 + len(names):]]
            weights = softmax(logits)
            probability = max(float(weights @ actual), EPS)
            total -= np.log(probability)
            dlogits = weights - (weights * actual / probability)
            d = dlogits[1:]
            gradient[0] += d.sum()
            np.add.at(gradient, 1 + indices, d)
            gradient[1 + len(names):] += features.T @ d
        total /= len(flat)
        gradient /= len(flat)
        penalty = theta.copy()
        penalty[0] = 0
        total += .5 * L2 * float(penalty @ penalty)
        gradient += L2 * penalty
        return total, gradient

    x0 = np.zeros(1 + len(names) + 7)
    x0[0] = -2
    res = minimize(objective, x0, method="L-BFGS-B", jac=True, options={"maxiter": 350})
    if not res.success or not np.isfinite(res.x).all():
        raise RuntimeError(f"Optimizer failure: {res.message}")
    return TrustGate(names, means, scales, res.x)


def metrics(examples, probabilities):
    if not examples:
        return None
    y = np.array([ex["y"] for ex in examples])
    p = np.vstack(probabilities)
    if not np.isfinite(p).all() or not np.allclose(p.sum(axis=1), 1, atol=1e-8):
        raise ValueError("Incoherent probability distributions")
    return {"n": len(examples), "log_loss": float(-np.log(np.maximum(p[np.arange(len(p)), y], EPS)).mean()),
            "brier": float(np.mean(np.sum((p - np.eye(p.shape[1])[y]) ** 2, axis=1))),
            "accuracy": float(np.mean(np.argmax(p, axis=1) == y))}


def regime_summary(examples):
    result = {}
    for name in sorted({n for ex in examples for n in ex["experts"]}):
        observed = [ex for ex in examples if name in ex["experts"]]
        if not observed:
            continue
        m = metrics(observed, [ex["market"] for ex in observed])
        e = metrics(observed, [ex["experts"][name] for ex in observed])
        result[name] = {"n": len(observed), "model_minus_market_log_loss": e["log_loss"] - m["log_loss"],
                        "model_wrong_rate": 1 - e["accuracy"], "market_wrong_rate": 1 - m["accuracy"]}
    all_fail = [ex for ex in examples if all(np.argmax(p) != ex["y"] for p in ex["experts"].values())]
    return {"experts": result, "all_experts_wrong_n": len(all_fail),
            "all_experts_wrong_share": len(all_fail) / len(examples) if examples else None}


def experiment(features, targets):
    examples, skipped = build_examples(features, targets)
    report = {"version": VERSION, "source_rows": len(features),
              "eligible_samples": len(examples), "skipped": skipped,
              "families": {}, "status": "RESEARCH_ONLY_NO_PROMOTION",
              "warning": "Historical TEST may be previously exposed and is NOT "
                         "independent prospective confirmation. Do not tune on TEST."}
    # Never compare a no-odds V091 reference to a bookmaker market baseline.
    cohorts = [(family, "MARKET", family) for family in SIDES]
    if any(e["family"] == "1X2" and e["reference_kind"] == "V091_REFERENCE_NO_ODDS"
           for e in examples):
        cohorts.append(("1X2", "V091_REFERENCE_NO_ODDS", "1X2_V091_NO_ODDS"))
    for family, reference_kind, cohort_name in cohorts:
        subset = [e for e in examples if e["family"] == family and
                  e["reference_kind"] == reference_kind]
        splits, boundaries = split_examples(subset)
        train, valid, test = (splits[k] for k in ("TRAIN", "VALIDATION", "TEST"))
        item = {"reference_kind": reference_kind, "boundaries": boundaries,
                "eligible_samples": len(subset),
                "counts": {"train": len(train), "validation": len(valid), "test": len(test)}}
        if len(train) < MIN_TRAIN or len(valid) < MIN_VALID:
            item["decision"] = "INSUFFICIENT_CAUSAL_DATA"
            report["families"][cohort_name] = item
            continue
        gate = fit_gate(train)
        validation_reference = metrics(valid, [e["market"] for e in valid])
        validation_gate = metrics(valid, gate.predict(valid))
        choose_gate = (validation_gate["log_loss"] < validation_reference["log_loss"]
                       and validation_gate["brier"] < validation_reference["brier"])
        test_prediction = gate.predict(test)
        item.update({"gate": gate.serialize(),
                     "validation": {"reference": validation_reference, "gate": validation_gate},
                     "historical_errors": regime_summary(train)})
        if len(test) < MIN_TEST:
            item["decision"] = "DEVELOPMENT_ONLY_NO_TEST"
            item["validation_preference"] = "GATE" if choose_gate else "REFERENCE"
        else:
            test_prediction = gate.predict(test)
            item.update({
                "decision": "GATE" if choose_gate else "REFERENCE",
                "test": {"reference": metrics(test, [e["market"] for e in test]),
                         "gate": metrics(test, test_prediction),
                         "selected": metrics(test, test_prediction if choose_gate else
                                             [e["market"] for e in test])},
            })
        report["families"][cohort_name] = item
    return report
