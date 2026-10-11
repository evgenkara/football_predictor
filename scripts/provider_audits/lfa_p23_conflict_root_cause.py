#!/usr/bin/env python3
"""P23: explain high-severity P20/P21 provider statistical disagreements.

Run from Magicscore repository root:
  python scripts/provider_audits/lfa_p23_conflict_root_cause.py

NO HTTP, NO DATABASE, NO Django, NO provider links, NO changes to frozen
manifests or receipts. Creates one immutable forensic report under P19.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import lfa_p22_discrepancy_forensics as p22
import lfa_p20_paired_pilot as p20
import lfa_p21_paired_wave as p21
from lfa_p18c_api_maturity_recheck import lfa_pairs, api_pairs, num

ROOT_OUT = p20.P19 / "p23_conflict_root_cause" / "reports"

# These are diagnostic field families, not declarations that all variants
# are semantically interchangeable across providers.
DIAGNOSTIC_WORDS = ("shot", "target", "goal", "possess", "corner", "block", "wood", "save", "penalt")


def relevant_label(label: object) -> bool:
    if label is None:
        return False
    s = str(label).casefold()
    return any(token in s for token in DIAGNOSTIC_WORDS)


def extract_lfa_raw(payload: dict) -> list[dict]:
    """Full original labels and home/away values, without value normalization."""
    data = payload.get("data") if isinstance(payload, dict) else None
    stats = data.get("stats") if isinstance(data, dict) else None
    if not isinstance(stats, list):
        return []
    rows = []
    for st in stats:
        if not isinstance(st, dict):
            continue
        label = st.get("label", st.get("type"))
        if relevant_label(label):
            rows.append({"label": str(label), "home": st.get("home"),
                         "away": st.get("away")})
    return rows


def extract_api_raw(payload: dict, home_id: str, away_id: str) -> dict:
    """Original raw statistics, tied to verified external home/away IDs."""
    result = {"home": [], "away": [], "team_ids": {}}
    blocks = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(blocks, list):
        return result
    seen = set()
    for block in blocks:
        if not isinstance(block, dict):
            continue
        team = block.get("team")
        if not isinstance(team, dict):
            continue
        eid = str(team.get("id"))
        side = "home" if eid == str(home_id) else "away" if eid == str(away_id) else None
        if side is None or side in seen:
            continue
        seen.add(side)
        result["team_ids"][side] = eid
        for item in block.get("statistics") or []:
            if not isinstance(item, dict):
                continue
            label = item.get("type")
            if relevant_label(label):
                result[side].append({"label": str(label), "value": item.get("value")})
    return result


def lfa_last_updated_age_hours(data: dict, fetched_at: str):
    """Metadata age is diagnostic only, NOT a timestamp for each statistic."""
    updated = data.get("last_updated")
    if not isinstance(updated, str):
        return None
    updated = updated.strip()
    if updated.upper().endswith(" UTC"):
        updated = updated[:-4] + "+00:00"
    u = p20.parse_date(updated, naive_utc=True)
    f = p20.parse_date(fetched_at)
    if u is None or f is None:
        return None
    return round((f-u).total_seconds()/3600, 4)


def possession_50_50(pair: dict) -> bool:
    """Just a diagnostic indicator; a 50/50 game can be perfectly genuine."""
    if not isinstance(pair, dict) or "possession" not in pair:
        return False
    values = pair["possession"]
    return len(values) == 2 and all(x is not None and float(x) == 50.0 for x in values)


def shot_zero_review(parsed: dict) -> list[str]:
    """Check internal numerical constraints, without assuming a provider is right."""
    warnings = []
    shots = parsed.get("shots")
    target = parsed.get("shots_on_target")
    if not shots or not target:
        return warnings
    for side, i in (("home",0), ("away",1)):
        if shots[i] == 0 and target[i] > 0:
            warnings.append(side + "_ZERO_SHOTS_POSITIVE_SOT")
    return warnings


def summarize(rows):
    counts = Counter()
    for row in rows:
        if row["lfa_possession_50_50"]:
            counts["LFA_50_50_GAMES"] += 1
        if row["api_possession_50_50"]:
            counts["API_50_50_GAMES"] += 1
        if row["lfa_possession_50_50"] and row.get("api_possession") and not row["api_possession_50_50"]:
            counts["LFA_50_50_WHEN_API_DIFFERS"] += 1
        counts["ALL_VALID_PAIRS"] += 1
        if row["outside_tolerance"]:
            counts["GAMES_OUTSIDE_TOLERANCE"] += 1
    return dict(counts)


def main():
    pilot, wave, _, wp = p22.load_and_verify_manifest()
    all_rows = []
    for target, kind, folder, hash_value in (
        *((t, "P20", p20.RUN, None) for t in pilot),
        *((t, "P21", p21.RUN, wp["wave_sha256"]) for t in wave),
    ):
        lrec = p22.receipt_verified(target, folder, "LFA", hash_value)
        arec = p22.receipt_verified(target, folder, "API", hash_value)
        comparison = p22.audit_one(target, lrec, arec, kind)
        ld = lrec["payload"]["data"]
        lp = lfa_pairs(ld)
        ap, api_status = api_pairs(arec["payload"], target["api_home_team_id"], target["api_away_team_id"])
        if api_status != "TEAM_IDS_VERIFIED" and comparison["category"] in ("BOTH_CORE", "API_ONLY"):
            raise SystemExit("STOP: API team-ID agreement invalid")
        row = {
            "canonical_id": comparison["canonical_id"],
            "external_id": target["external_id"],
            "api_fixture_id": target["api_fixture_id"],
            "wave": kind,
            "league_key": comparison["league_key"],
            "research_bucket": comparison["bucket"],
            "category": comparison["category"],
            "scores_at_capture": target.get("canonical_score_at_pilot"),
            "pair_gap_seconds": comparison["pair_gap_s"],
            "lfa_last_updated": ld.get("last_updated"),
            "lfa_last_updated_age_hours": lfa_last_updated_age_hours(ld, lrec["fetched_at_utc"]),
            "lfa_stale": ld.get("stale"),
            "lfa_fetched_at_utc": lrec["fetched_at_utc"],
            "api_fetched_at_utc": arec["fetched_at_utc"],
            "lfa_possession": lp.get("possession"),
            "api_possession": ap.get("possession"),
            "lfa_possession_50_50": possession_50_50(lp),
            "api_possession_50_50": possession_50_50(ap),
            "lfa_shot_zero_warnings": shot_zero_review(lp),
            "api_shot_zero_warnings": shot_zero_review(ap),
            "outside_tolerance": comparison["outside_tolerance"],
            "field_differences": comparison["disagreements"],
        }
        # Print comprehensive raw metadata ONLY for matches outside tolerance.
        if comparison["outside_tolerance"]:
            row["original_lfa_fields"] = extract_lfa_raw(lrec["payload"])
            row["original_api_fields"] = extract_api_raw(
                arec["payload"], target["api_home_team_id"], target["api_away_team_id"])
            row["field_resolution"] = "QUARANTINE_CONFLICTING_FIELDS_NO_SOURCE_OF_TRUTH"
        all_rows.append(row)
    if len(all_rows) != 20 or {r["canonical_id"] for r in all_rows if r["outside_tolerance"]} != {1507626, 1506798}:
        raise SystemExit("STOP: Unexpected cohort disagreement with P22; no report written")
    totals = summarize(all_rows)
    flagged = [r for r in all_rows if r["outside_tolerance"]]
    output = {
        "type": "LFA_P23_OFFLINE_CONFLICT_FORENSICS",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "p19_cohort": p20.COHORT,
        "p21_wave": wp["wave_sha256"],
        "totals": totals,
        "flagged": flagged,
        "possession_scan": [{"canonical_id": r["canonical_id"], "lfa":r["lfa_possession"], "api":r["api_possession"],
                             "lfa_50_50":r["lfa_possession_50_50"]} for r in all_rows],
        "constraints": ["This is an intentionally stratified sample, not population prevalence.",
                        "Only immutable P20/P21 receipts are inspected; no third-party ground truth.",
                        "LFA last_updated does not prove time of last statistics correction.",
                        "A 50/50 possession split is not proof of a placeholder.",
                        "No automatic preferred provider or SAFE identity promotion."],
    }
    report = ROOT_OUT / ("p23_conflicts_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    p20.write_once(report, output)
    print("LFA P23 — CONFLICT ROOT CAUSE / NO HTTP / NO DB")
    print("TOTALS", totals)
    for row in flagged:
        print("\nOUTLIER_MATCH",row["canonical_id"],row["research_bucket"],row["league_key"])
        print(" TIMING", "gap_s",row["pair_gap_seconds"], "LFA_last_updated", row["lfa_last_updated"],
              "age_h",row["lfa_last_updated_age_hours"],"stale",row["lfa_stale"])
        print(" SCORES",row["scores_at_capture"], "SHOT_FLAGS",row["lfa_shot_zero_warnings"],row["api_shot_zero_warnings"])
        for diff in row["field_differences"]:
            print(" DIFF",diff["field"],diff["side"],"LFA",diff["lfa"],"API",diff["api"],
                  "ABS",diff["abs_diff"],diff["category"])
        print(" LFA RAW",json.dumps(row["original_lfa_fields"],ensure_ascii=False))
        print(" API RAW",json.dumps(row["original_api_fields"],ensure_ascii=False))
        print(" DECISION",row["field_resolution"])
    print("REPORT",report)
    print("PRODUCTION_SAFE 0 / NO HTTP / NO DATABASE")
    return output

if __name__ == "__main__":
    main()
