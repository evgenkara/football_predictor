"""M17-v3 frozen prospective: compare market-first vs v0.9.1 1X2 decisions.

Standalone, stdlib-only and read-only. No database, product, Telegram, or provider access.
This is not a new classifier or tuned selection policy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path

DEFAULT_ROOT = Path("/data/projects/football_predictor/artifacts/model_arena/m17_v3_predictability_router_v1")
ODDS_KEYS = {
    "H": "market_median_odds_home",
    "D": "market_median_odds_draw",
    "A": "market_median_odds_away",
}
TIERS = ("HIGH_TRUST", "MEDIUM_TRUST", "LOW_TRUST")


def iso_datetime(value):
    value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Naive timestamp in frozen M17 ledger")
    return value


def load_jsonl(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def metric(rows, who):
    subset = [r for r in rows if r[who + "_odds"] >= 1.40]
    n = len(subset)
    if not n:
        return {"n": 0, "hit": None, "roi": None, "odds": None, "brier": None}
    hits = sum(int(r[who + "_correct"]) for r in subset)
    profit = sum((r[who + "_odds"] - 1.0) if r[who + "_correct"] else -1.0 for r in subset)
    return {
        "n": n,
        "hit": hits / n,
        "roi": profit / n,
        "odds": sum(r[who + "_odds"] for r in subset) / n,
        "brier": sum((r[who + "_p"] - int(r[who + "_correct"])) ** 2 for r in subset) / n,
    }


def fmt(m):
    if not m["n"]:
        return "N=0"
    return (f'N={m["n"]:4d} HIT={m["hit"]:6.1%} '
            f'ROI={m["roi"]:+7.1%} AVG_ODDS={m["odds"]:.2f} BRIER={m["brier"]:.4f}')


def evaluate_pair(cohort):
    """Match-matched comparison with no rank or policy optimization."""
    eligible = [r for r in cohort if r["market_odds"] >= 1.4 and r["v091_odds"] >= 1.4]
    return eligible, metric(eligible, "market"), metric(eligible, "v091")


def collect(root):
    freeze_path = root / "prospective_freeze.json"
    digest = hashlib.sha256(freeze_path.read_bytes()).hexdigest()
    assert digest == (root / "prospective_freeze.sha256").read_text().strip(), "Freeze hash mismatch"
    freeze = json.loads(freeze_path.read_text())
    assert freeze["state"] == "FROZEN_PROSPECTIVE_SHADOW"
    assert freeze["experiment"] == "m17_v3_predictability_router_v1"
    candidates = load_jsonl(root / "prospective_candidates.jsonl")
    settlements = load_jsonl(root / "prospective_settlements.jsonl")
    by_id = {}
    for row in candidates:
        assert row["freeze_sha256"] == digest
        mid = int(row["match_id"])
        assert mid not in by_id, f"Repeated candidate {mid}"
        by_id[mid] = row
    finished = []
    voids = 0
    seen = set()
    for settlement in settlements:
        assert settlement["freeze_sha256"] == digest
        mid = int(settlement["match_id"])
        assert mid not in seen, f"Repeated settlement {mid}"
        seen.add(mid)
        if settlement["settlement_status"] == "VOID":
            voids += 1
            continue
        if settlement["settlement_status"] != "FINISHED":
            raise ValueError(f"Unexpected settlement status {settlement['settlement_status']}")
        candidate = by_id[mid]
        kickoff = iso_datetime(candidate["kickoff"])
        market_ts = iso_datetime(candidate["t24_captured_at"])
        model_ts = iso_datetime(candidate["v091_generated_at"])
        cutoff_ts = iso_datetime(candidate["v091_data_cutoff"])
        candidate_ts = iso_datetime(candidate["candidate_created_at"])
        settled_at = iso_datetime(settlement["settled_at"])
        if not (cutoff_ts <= market_ts and model_ts <= market_ts < kickoff
                and candidate_ts < kickoff and candidate_ts <= settled_at):
            raise ValueError(f"Noncausal M17 candidate {mid}")
        source_ts = candidate.get("t24_source_updated_at")
        if source_ts and iso_datetime(source_ts) > market_ts:
            raise ValueError(f"Market source time after capture {mid}")
        outcomes = {}
        for who, field in (("market", "market_predicted_outcome"), ("v091", "v091_predicted_outcome")):
            outcome = str(candidate[field])
            if outcome not in ODDS_KEYS:
                raise ValueError(f"Invalid {who} outcome {mid}: {outcome}")
            odds = float(candidate[ODDS_KEYS[outcome]])
            p = float(candidate["market_confidence"] if who == "market" else candidate["v091_p_" + {"H": "home", "D": "draw", "A": "away"}[outcome]])
            if not (math.isfinite(odds) and odds > 1.0 and math.isfinite(p) and 0 <= p <= 1):
                raise ValueError(f"Invalid {who} probability or odds {mid}")
            correct = outcome == settlement["actual_outcome"]
            if bool(settlement[who + "_correct"]) != correct:
                raise ValueError(f"Settlement mismatch for {who} {mid}")
            outcomes.update({who + "_odds": odds, who + "_p": p, who + "_correct": correct})
        tier = candidate["trust_tier"]
        if tier not in TIERS:
            raise ValueError(f"Unexpected tier {tier}")
        finished.append({"mid": mid, "time": candidate_ts, "tier": tier, **outcomes})
    return sorted(finished, key=lambda x: (x["time"], x["mid"])), {
        "candidates": len(candidates), "settlements": len(settlements), "voids": voids,
        "finished": len(finished), "pending": len(candidates) - len(settlements),
        "freeze_sha256": digest,
    }


def block(label, rows):
    print(f"\n===== {label} =====")
    matched, market, v091 = evaluate_pair(rows)
    print(f"SAME MATCHES (both outcome odds >= 1.40): {len(matched)}")
    print("MARKET   ", fmt(market))
    print("V091     ", fmt(v091))
    print("UNMATCHED STREAMS (each outcome odds >= 1.40):")
    print("MARKET   ", fmt(metric(rows, "market")))
    print("V091     ", fmt(metric(rows, "v091")))
    return market, v091


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    rows, counts = collect(args.root)
    print("MAGICSCORE ALPHA: MARKET vs V091")
    print("FROZEN PROSPECTIVE M17 / RESULTS KNOWN / NO PARAMETER TUNING")
    print(json.dumps(counts, ensure_ascii=False, sort_keys=True))
    block("ALL FINISHED", rows)
    for tier in TIERS:
        block(tier, [r for r in rows if r["tier"] == tier])
    block("LATEST HALF — ALL", rows[len(rows)//2:])
    block("LATEST HALF — HIGH_TRUST", [r for r in rows[len(rows)//2:] if r["tier"] == "HIGH_TRUST"])
    print("\nREAD ONLY. No DB, Telegram, provider calls, or product changes.")


if __name__ == "__main__":
    main()
