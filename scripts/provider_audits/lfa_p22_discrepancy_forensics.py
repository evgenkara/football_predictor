#!/usr/bin/env python3
"""LFA P22: offline, immutable forensic comparison across the completed P20 + P21 cohorts.

Run from Magicscore project root:
    python scripts/provider_audits/lfa_p22_discrepancy_forensics.py

NO HTTP. NO Django. NO DATABASE reads/writes. NO cohort modifications.
Only writes a new report under P19/p22_discrepancy_forensics/reports/.
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import lfa_p20_paired_pilot as p20
import lfa_p21_paired_wave as p21
from lfa_p20b_field_agreement import ABS_TOLERANCE, CORE, sanity
from lfa_p18c_api_maturity_recheck import lfa_pairs

OUT = p20.P19 / "p22_discrepancy_forensics" / "reports"


def classify_difference(field: str, left: float, right: float) -> str:
    """Distinguish exact, small discrepancies, and domain-relevant disagreements."""
    a, b = float(left), float(right)
    if not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError("Nonfinite statistic")
    distance = abs(a - b)
    if distance < 1e-9:
        return "EXACT"
    return "WITHIN_TOLERANCE" if distance <= ABS_TOLERANCE[field] else "OUTSIDE_TOLERANCE"


def raw_labels(lfa_doc: dict, api_doc: dict, home_id: str, away_id: str, field: str) -> dict:
    """Return the underlying provider field names (not only normalized values)."""
    from lfa_p18c_api_maturity_recheck import STAT_NAMES, key

    lfa_names = sorted({str(item.get("label") or item.get("type"))
        for item in ((lfa_doc.get("data") or {}).get("stats") or [])
        if isinstance(item, dict) and STAT_NAMES.get(key(item.get("label") or item.get("type"))) == field})
    api_names = {"home": [], "away": []}
    if isinstance(api_doc, dict):
        for block in api_doc.get("response") or []:
            if not isinstance(block, dict) or not isinstance(block.get("team"), dict):
                continue
            bid = str(block["team"].get("id"))
            side = "home" if bid == str(home_id) else "away" if bid == str(away_id) else None
            if side:
                api_names[side] += sorted({str(item.get("type"))
                    for item in block.get("statistics") or [] if isinstance(item, dict)
                    and STAT_NAMES.get(key(item.get("type"))) == field})
    return {"lfa": lfa_names, "api": api_names}


def load_and_verify_manifest():
    """Require all frozen manifests and 8+12 unique matches; never select new ones."""
    p19 = p20.require_manifest()
    pp = p20.load(p20.RUN / "pilot_manifest.json")
    wp = p20.load(p21.RUN / "wave_manifest.json")
    pilot = pp.get("targets", [])
    wave = wp.get("targets", [])
    if (len(pilot) != 8 or pp.get("p19_cohort") != p20.COHORT or
        pp.get("pilot_sha256") != p20.sha(pilot) or
        len(wave) != 12 or wp.get("p19_cohort") != p20.COHORT or
        wp.get("p20_pilot_sha256") != pp["pilot_sha256"] or
        wp.get("wave_sha256") != p20.sha(wave)):
        raise SystemExit("STOP: frozen P20/P21 manifest failure")
    p19_by_id = {r["external_id"]: r for r in p19["targets"]}
    all_targets = pilot + wave
    if (len({r["external_id"] for r in all_targets}) != 20 or
        len({int(r["canonical_id"]) for r in all_targets}) != 20 or
        len({str(r["api_fixture_id"]) for r in all_targets}) != 20):
        raise SystemExit("STOP: reused external/canonical/API fixture ID")
    for target in all_targets:
        original = p19_by_id.get(target["external_id"])
        if original is None or any(target.get(k) != original.get(k) for k in p21.FIELDS):
            raise SystemExit("STOP: P19 source mismatch")
    return pilot, wave, pp, wp


def receipt_verified(target, run: Path, source: str, wave_hash: str | None = None) -> dict:
    file = run / "receipts" / f"{target['external_id']}.{source.lower()}.json"
    if not file.exists():
        raise SystemExit(f"STOP: missing {source} receipt for {target['canonical_id']}")
    rec = p20.load(file)
    conditions = (
        rec.get("source") == source,
        str(rec.get("external_id")) == str(target["external_id"]),
        int(rec.get("canonical_id", -1)) == int(target["canonical_id"]),
        str(rec.get("api_fixture_id")) == str(target["api_fixture_id"]),
        rec.get("cohort_sha256") == p20.COHORT,
        rec.get("payload") is not None,
        rec.get("payload_sha256") == p20.sha(rec.get("payload")),
    )
    if wave_hash is not None:
        conditions += (
            rec.get("wave_sha256") == wave_hash,
            rec.get("target_sha256") == p20.sha(target),
        )
    if not all(conditions):
        raise SystemExit(f"STOP: {source} receipt mismatch/hash error for {target['canonical_id']}")
    return rec


def audit_one(target: dict, lfa: dict, api: dict, wave: str):
    """Reuse the original P21 gates; independently compute field diagnostics."""
    assessment = p21.assess_pair(target, lfa, api)
    if assessment.get("status") != "VALID_RESEARCH_PAIR":
        raise SystemExit(f"STOP: {wave} pair invalidated: {target['canonical_id']}: {assessment.get('status')}")
    lv = lfa_pairs(lfa["payload"]["data"])
    api_gate, av = p20.api_evaluation(target, api["payload"])
    lcore = all(f in lv for f in CORE)
    acore = all(f in av for f in CORE)
    category = ("BOTH_CORE" if lcore and acore else
                "LFA_ONLY" if lcore else "API_ONLY" if acore else "NEITHER_CORE")
    lfa_data = lfa["payload"]["data"]
    disagreements = []
    agreements = []
    for field in CORE:
        if field not in lv or field not in av:
            continue
        if len(lv[field]) != 2 or len(av[field]) != 2:
            raise SystemExit("STOP: malformed paired core values")
        labels = raw_labels(lfa["payload"], api["payload"],
                            target["api_home_team_id"], target["api_away_team_id"], field)
        for side, lval, aval in zip(("home", "away"), lv[field], av[field]):
            cls = classify_difference(field, lval, aval)
            record = {"field": field, "side": side, "lfa": lval, "api": aval,
                      "abs_diff": round(abs(lval - aval), 6), "category": cls,
                      "tolerance": ABS_TOLERANCE[field], "raw_labels": labels}
            agreements.append(record)
            if cls != "EXACT":
                disagreements.append(record)
    return {
        "canonical_id": int(target["canonical_id"]),
        "lfa_id": str(target["external_id"]),
        "wave": wave, "bucket": target["research_bucket"],
        "league_key": target["league_key"],
        "baseline": "API_CORE" if target["api_raw_core"] else "API_GAP",
        "category": category, "api_gate": api_gate,
        "pair_gap_s": assessment["gap_seconds"],
        "lfa_core_fields": sorted(lv), "api_core_fields": sorted(av),
        "lfa_sanity": sanity(lv), "api_sanity": sanity(av),
        "lfa_last_updated": lfa_data.get("last_updated"),
        "lfa_stale": lfa_data.get("stale"),
        "lfa_fetch": lfa["fetched_at_utc"],
        "api_fetch": api["fetched_at_utc"],
        "score": target.get("canonical_score_at_pilot"),
        "matched_values": len(agreements),
        "exact_values": len(agreements) - len(disagreements),
        "within_tolerance_nonexact": sum(d["category"] == "WITHIN_TOLERANCE" for d in disagreements),
        "outside_tolerance": sum(d["category"] == "OUTSIDE_TOLERANCE" for d in disagreements),
        "field_comparisons": agreements, "disagreements": disagreements,
    }


def summarize(rows: list[dict]):
    totals = Counter()
    fields = defaultdict(Counter)
    outlier_list = []
    outlier_games = Counter()
    for row in rows:
        totals["VALID_PAIRS"] += 1
        for k in ("LFA_ONLY", "API_ONLY", "BOTH_CORE", "NEITHER_CORE"):
            totals[k] += int(row["category"] == k)
        totals["LFA_CORE"] += int(row["category"] in ("LFA_ONLY", "BOTH_CORE"))
        totals["API_CORE"] += int(row["category"] in ("API_ONLY", "BOTH_CORE"))
        totals["MATCHES_WITH_ANY_NONEXACT"] += int(bool(row["disagreements"]))
        totals["MATCHES_WITH_OUTSIDE_TOLERANCE"] += int(row["outside_tolerance"] > 0)
        totals["LFA_SANITY_FLAGGED"] += int(bool(row["lfa_sanity"]))
        totals["API_SANITY_FLAGGED"] += int(bool(row["api_sanity"]))
        for d in row["field_comparisons"]:
            totals["COMPARED_VALUES"] += 1
            fields[d["field"]]["compared"] += 1
            if d["category"] == "EXACT":
                totals["EXACT_VALUES"] += 1
                fields[d["field"]]["exact"] += 1
            elif d["category"] == "WITHIN_TOLERANCE":
                totals["WITHIN_TOLERANCE_NONEXACT"] += 1
                fields[d["field"]]["within_tolerance_nonexact"] += 1
            else:
                totals["OUTSIDE_TOLERANCE"] += 1
                fields[d["field"]]["outside_tolerance"] += 1
        for d in row["disagreements"]:
            outlier_games[row["canonical_id"]] += 1
            outlier_list.append({**d, "canonical_id": row["canonical_id"],
                                 "wave": row["wave"], "category_of_match": row["category"],
                                 "league_key": row["league_key"]})
    totals["NONEXACT_VALUES"] = totals["COMPARED_VALUES"] - totals["EXACT_VALUES"]
    return dict(totals), {k: dict(v) for k,v in sorted(fields.items())}, sorted(outlier_list,
        key=lambda d: (d["category"] != "OUTSIDE_TOLERANCE", -d["abs_diff"],d["canonical_id"]))


def main():
    pilot, wave, pp, wp = load_and_verify_manifest()
    rows = []
    for target in pilot:
        left = receipt_verified(target,p20.RUN,"LFA")
        right = receipt_verified(target,p20.RUN,"API")
        rows.append(audit_one(target,left,right,"P20"))
    for target in wave:
        left = receipt_verified(target,p21.RUN,"LFA",wp["wave_sha256"])
        right = receipt_verified(target,p21.RUN,"API",wp["wave_sha256"])
        rows.append(audit_one(target,left,right,"P21"))
    totals,field_summary,outliers = summarize(rows)
    if (totals["VALID_PAIRS"] != 20 or totals["LFA_CORE"] != 18 or
        totals["API_CORE"] != 10 or totals["LFA_ONLY"] != 9 or
        totals["API_ONLY"] != 1 or totals["BOTH_CORE"] != 9 or
        totals["NEITHER_CORE"] != 1 or totals["COMPARED_VALUES"] != 78 or
        totals["EXACT_VALUES"] != 68 or totals["NONEXACT_VALUES"] != 10):
        raise SystemExit("STOP: aggregate disagreement with frozen P20/P21 reports")
    output = {
        "type": "LFA_P22_RESEARCH_ONLY_OFFLINE_FORENSICS",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "p19_cohort_sha256": p20.COHORT,
        "p20_pilot_sha256": pp["pilot_sha256"],
        "p21_wave_sha256": wp["wave_sha256"],
        "totals": totals, "field_agreement": field_summary,
        "outliers": outliers, "rows": rows,
        "limits": ["Selection balanced on API coverage; not population prevalence.",
                   "Four basic statistical categories only; xG absent from these comparisons.",
                   "LFA naive match_date interpreted provisionally as UTC; production SAFE remains zero.",
                   "Differences are not source correctness labels; third-party ground truth required.",
                   "All provider responses are immutable P20/P21 receipts, no network or DB usage."],
    }
    path = OUT / ("p22_discrepancy_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    p20.write_once(path,output)
    print("LFA P22 — DISCREPANCY FORENSICS / NO HTTP / NO DB")
    print("TOTALS",totals)
    print("FIELD_AGREEMENT",field_summary)
    print("OUTSIDE_TOLERANCE",totals["OUTSIDE_TOLERANCE"],"MATCHES",totals["MATCHES_WITH_OUTSIDE_TOLERANCE"])
    print("MISMATCHES",len(outliers))
    for item in outliers:
        print(" ",item["canonical_id"],item["field"],item["side"],
              "LFA",item["lfa"],"API",item["api"],
              "DIFF",item["abs_diff"],item["category"], "LABELS", item["raw_labels"])
    for row in rows:
        if row["lfa_sanity"] or row["api_sanity"]:
            print(" SANITY",row["canonical_id"],"LFA",row["lfa_sanity"],"API",row["api_sanity"])
    print("REPORT",path)
    print("NO SAFE PROMOTIONS, NO HTTP, NO DATABASE")
    return output


if __name__ == "__main__":
    main()
