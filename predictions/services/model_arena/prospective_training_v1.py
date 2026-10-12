"""Prepare one causal, market-specific Meta-Decision sample per match at T1/T6/T24.

Inputs: exclusively the read-only prospective union, never new API or ORM calls.
Do not mix predictions from different times into a fictitious simultaneous snap.
A model not published by the decision cutoff is absent, not backfilled.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
import json
import math

from .prospective_union_v1 import OUTPUT_ROOT, as_utc, read_jsonl, safe_payload, sha_file, write_jsonl

HORIZONS = {"T1": 1, "T6": 6, "T24": 24}
ROOT = OUTPUT_ROOT
M16G = "m16g_1x2_fragility_shadow_v1"
M17V3 = "m17_v3_predictability_router_v1"
M16D = "goal_distribution_m16d_shadow_v1"
M13 = "btts_m13_v1"
M14 = "totals_m14_v1"


def probability(candidate, names):
    try:
        values = [float(candidate[k]) for k in names]
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) and 0 <= v <= 1 for v in values):
        return None
    total = sum(values)
    if not 0.99 <= total <= 1.01:
        return None
    return [v / total for v in values]


def scalar(candidate, name):
    try:
        value = float(candidate[name])
    except (TypeError, KeyError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= 1 else None


def dictionary(values, sides):
    return dict(zip(sides, values)) if values is not None else None


def market_state(prob, obs, sides):
    if prob is None:
        return {"available": False}
    return {
        "available": True,
        "provider_count": 1,
        "consensus": {"probability": dictionary(prob, sides)},
        "providers": {"prospective_source": {
            "available": True, "captured_at": obs["effective_at"]
        }},
    }


def model_state(prob, obs, sides, source, **others):
    if prob is None:
        return None
    return {
        "probability": dictionary(prob, sides),
        "state_asof": obs["effective_at"],
        "source": source,
        **others,
    }


def most_recent(group):
    return max(group, key=lambda x: (x["effective_at"], x["source"],
                                    str(x.get("snapshot_id") or "")), default=None)


def m13_pair(observations):
    """M13 produces side-specific YES/NO rows; never invent a missing side."""
    groups = defaultdict(dict)
    for obs in observations:
        if obs["source"] != M13:
            continue
        c = obs["candidate"]
        side = str(c.get("outcome") or "").upper()
        if side not in {"YES", "NO"}:
            continue
        key = (str(obs.get("snapshot_id")), str(c.get("captured_at")),
               str(c.get("scoring_time")))
        previous = groups[key].get(side)
        if previous is None or obs["effective_at"] > previous["effective_at"]:
            groups[key][side] = obs
    valid = [group for group in groups.values() if set(group) == {"YES", "NO"}]
    if not valid:
        return None
    pair = max(valid, key=lambda g: max(x["effective_at"] for x in g.values()))
    yes, no = pair["YES"], pair["NO"]
    sources = {
        "M13U": ("m13u_probability",),
        "M2B_BTTS": ("m2b_btts_probability",),
        "MARKET": ("market_probability",),
    }
    vectors = {}
    for name, (key,) in sources.items():
        y, n = scalar(yes["candidate"], key), scalar(no["candidate"], key)
        if y is not None and n is not None and 0.01 < y + n <= 2:
            vectors[name] = [y / (y + n), n / (y + n)]
    return {"observed": most_recent((yes, no)), "vectors": vectors}


def m14_state(observations):
    """Collect an actual issued M14 O/U2.5 state, never join different captures.

    An independently fitted binary side probability determines its complement.
    When both sides were captured together, require a coherent distribution.
    """
    grouped = defaultdict(dict)
    for obs in observations:
        if obs["source"] != M14:
            continue
        c = obs["candidate"]
        try:
            line = float(c.get("line", -1))
        except (ValueError, TypeError):
            continue
        if line != 2.5:
            continue
        side = str(c.get("outcome") or "").upper()
        p = scalar(c, "m14_probability")
        if side not in {"OVER", "UNDER"} or p is None:
            continue
        key = (str(obs.get("snapshot_id")), str(c.get("captured_at")),
               str(c.get("scoring_time")))
        previous = grouped[key].get(side)
        if previous is None or obs["effective_at"] > previous["effective_at"]:
            grouped[key][side] = obs
    for group in sorted(grouped.values(),
                        key=lambda g: max(o["effective_at"] for o in g.values()),
                        reverse=True):
        if set(group) == {"OVER", "UNDER"}:
            over = scalar(group["OVER"]["candidate"], "m14_probability")
            under = scalar(group["UNDER"]["candidate"], "m14_probability")
            if over is None or under is None or abs(over + under - 1.0) > .01:
                continue
            chosen = most_recent(group.values())
            market_over = scalar(group["OVER"]["candidate"], "market_probability")
            market_under = scalar(group["UNDER"]["candidate"], "market_probability")
            market = None
            if (market_over is not None and market_under is not None
                    and abs(market_over + market_under - 1.0) <= .01
                    and market_over + market_under > 0):
                market = {"OVER": market_over / (market_over + market_under),
                          "UNDER": market_under / (market_over + market_under)}
            return {
                "probability": {"OVER": over / (over + under),
                                "UNDER": under / (over + under)},
                "market_probability": market,
                "state_asof": chosen["effective_at"],
                "source": M14, "method": "COMPLETE_SIDE_PAIR",
            }
        selected_side, selected = next(iter(group.items()))
        p = scalar(selected["candidate"], "m14_probability")
        if p is None:
            continue
        market_side = scalar(selected["candidate"], "market_probability")
        market = None if market_side is None else {
            "OVER": market_side if selected_side == "OVER" else 1 - market_side,
            "UNDER": 1 - market_side if selected_side == "OVER" else market_side,
        }
        return {
            "probability": {"OVER": p if selected_side == "OVER" else 1 - p,
                            "UNDER": 1 - p if selected_side == "OVER" else p},
            "market_probability": market,
            "state_asof": selected["effective_at"],
            "source": M14, "method": "BINARY_COMPLEMENT",
        }
    return None


def from_match(match, *, horizon):
    cutoff = as_utc(match["kickoff"]) - timedelta(hours=HORIZONS[horizon])
    observed = [o for o in match["observations"] if as_utc(o["effective_at"]) <= cutoff]
    by_source = defaultdict(list)
    for obs in observed:
        by_source[obs["source"]].append(obs)
    latest = {name: most_recent(rows) for name, rows in by_source.items()}
    one = latest.get(M16G) or latest.get(M17V3)
    totals = latest.get(M16D)
    btts = m13_pair(observed)
    m14 = m14_state(observed)
    model, market = {}, {}
    expansion = {"x1": {}, "ou25": {}}
    sides_1x2 = ("H", "D", "A")
    sides_ou = ("OVER", "UNDER")
    sides_btts = ("YES", "NO")
    if one:
        c = one["candidate"]
        if one["source"] == M16G:
            v091 = probability(c, ("v091_home", "v091_draw", "v091_away"))
            dc = probability(c, ("dc_home", "dc_draw", "dc_away"))
            bookmaker = probability(c, ("market_home", "market_draw", "market_away"))
            expansion["x1"]["m2b"] = dictionary(dc, sides_1x2)
        else:
            v091 = probability(c, ("v091_p_home", "v091_p_draw", "v091_p_away"))
            bookmaker = probability(c, ("market_p_home", "market_p_draw", "market_p_away"))
        if v091:
            model["1X2"] = model_state(v091, one, sides_1x2, "V091")
        market["1X2"] = market_state(bookmaker, one, sides_1x2)
    if totals:
        c = totals["candidate"]
        m16d = probability(c, ("m16d_over_25", "m16d_under_25"))
        joint = probability(c, ("joint_over_25", "joint_under_25"))
        bookmaker = probability(c, ("market_over_25", "market_under_25"))
        if m16d:
            model["OU25"] = model_state(
                m16d, totals, sides_ou, "M16D",
                joint_probability=dictionary(joint, sides_ou),
            )
            expansion["ou25"]["m2b_over_25"] = scalar(c, "m2b_over_25")
        market["OU25"] = market_state(bookmaker, totals, sides_ou)
        # Compare with the freshest bookmaker state available by the T1 cutoff.
        if (m14 and m14["market_probability"] is not None
                and as_utc(m14["state_asof"]) > as_utc(totals["effective_at"])):
            later = {"effective_at": m14["state_asof"]}
            market["OU25"] = market_state(
                [m14["market_probability"][side] for side in sides_ou],
                later, sides_ou,
            )
    elif m14 and m14["market_probability"] is not None:
        # M14 alone is a genuine standalone prospective totals expert.
        # Never require an M16D match to admit it to the training population.
        synthetic_obs = {"effective_at": m14["state_asof"]}
        model["OU25"] = model_state(
            [m14["probability"][side] for side in sides_ou],
            synthetic_obs, sides_ou, "M14",
        )
        market["OU25"] = market_state(
            [m14["market_probability"][side] for side in sides_ou],
            synthetic_obs, sides_ou,
        )
    if m14:
        expansion["ou25"]["m14"] = m14
    if btts:
        v = btts["vectors"]
        obs = btts["observed"]
        if "M13U" in v:
            model["BTTS"] = model_state(
                v["M13U"], obs, sides_btts, "M13U",
                m2b_probability=dictionary(v.get("M2B_BTTS"), sides_btts),
            )
        market["BTTS"] = market_state(v.get("MARKET"), obs, sides_btts)

    row = {
        "match_id": int(match["match_id"]),
        "kickoff": match["kickoff"],
        "decision_asof": cutoff.isoformat(),
        "horizon": horizon,
        "models": model,
        "markets": market,
        "feature_expansion": expansion,
        "context": {
            name: {"effective_at": obs["effective_at"], "candidate": safe_payload(obs["candidate"])}
            for name, obs in latest.items() if obs["role"] == "ROUTER_CONTEXT" or name == "m17c_btts_model_decisiveness_shadow_v1"
        },
    }
    return row


def build(pre_matches, settlements, horizon="T1"):
    if horizon not in HORIZONS:
        raise ValueError(f"Unrecognized cutoff {horizon}")
    targets = {int(row["match_id"]): row for row in settlements}
    if len(targets) != len(settlements):
        raise ValueError("Duplicate settled match ids")
    rows = []
    correct_targets = []
    counts = Counter()
    for match in sorted(pre_matches, key=lambda r: (r["kickoff"], int(r["match_id"]))):
        row = from_match(match, horizon=horizon)
        if not row["models"]:
            counts["no_complete_model_at_cutoff"] += 1
            continue
        match_id = int(match["match_id"])
        target = targets.get(match_id)
        if target is None:
            counts["pending_or_unconfirmed"] += 1
            continue
        if as_utc(target["kickoff"]) != as_utc(match["kickoff"]):
            raise ValueError(f"Target kickoff mismatch match={match_id}")
        correct_targets.append(target)
        rows.append(row)
        for family in row["models"]:
            counts[f"model_{family}"] += 1
            if row["markets"].get(family, {}).get("available"):
                counts[f"market_{family}"] += 1
    report = {
        "horizon": horizon, "matches": len(rows), "targets": len(correct_targets),
        "coverage": dict(sorted(counts.items())),
        "chronology": "OBSERVED_AT_OR_BEFORE_FIXED_PREMATCH_CUTOFF",
        "status": "RESEARCH_ONLY_NO_PRODUCT_PROMOTION",
        "note": "Same matches can appear in other horizon datasets; never treat them as independent.",
    }
    return rows, correct_targets, report


def run(union_root=ROOT, output=None, *, horizon="T1"):
    union_root = Path(union_root)
    if output is None:
        output = union_root / f"training_{horizon.lower()}"
    output = Path(output)
    manifest_path = union_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for name in ("prematch_states.jsonl.gz", "targets.jsonl.gz"):
        if sha_file(union_root / name) != manifest["artifacts"][name]:
            raise RuntimeError(f"Union source integrity failure: {name}")
    features, targets, report = build(
        list(read_jsonl(union_root / "prematch_states.jsonl.gz")),
        list(read_jsonl(union_root / "targets.jsonl.gz")),
        horizon,
    )
    output.mkdir(parents=True, exist_ok=True)
    feature_path, target_path = output / "features.jsonl.gz", output / "targets.jsonl.gz"
    write_jsonl(feature_path, features)
    write_jsonl(target_path, targets)
    freeze = {
        "status": "FROZEN_TRAINING_INPUT",
        "source": "PROSPECTIVE_UNION_RESEARCH",
        "causality": report["chronology"],
        "horizon": horizon,
        "union_manifest_sha256": sha_file(manifest_path),
        "files": {
            "features.jsonl.gz": {"sha256": sha_file(feature_path)},
            "targets.jsonl.gz": {"sha256": sha_file(target_path)},
        },
        "report": report,
    }
    tmp = output / "freeze.json.tmp"
    tmp.write_text(json.dumps(freeze, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    tmp.replace(output / "freeze.json")
    return report
