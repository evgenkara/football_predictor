#!/usr/bin/env python3
"""P24: Re-evaluate xG in IMMUTABLE P20/P21 (plus historical P15) RAW receipts.

Usage from Magicscore repository root:
    python scripts/provider_audits/lfa_p24_xg_reaudit.py

Zero HTTP, zero DB, zero modifications to source receipts/manifests/reports.
All identity validations reused from the frozen P20/P21 research cohort.
Creates a separate, immutable JSON report, never updates prior P20/P21 metrics.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median

DIR = Path(__file__).resolve().parent
if str(DIR) not in sys.path:
    sys.path.insert(0, str(DIR))

import lfa_p20_paired_pilot as p20
import lfa_p21_paired_wave as p21
import lfa_p22_discrepancy_forensics as p22

OUT = p20.P19 / "p24_xg_reaudit" / "reports"
SHADOW15 = p20.ROOT / "p15_shadow_v1"

# Explicit allowlist: do NOT infer xG from generic words like 'Goals' or
# 'Goal Kicks'. The actual LFA label observed in P23 is 'Expected Goals (xG)'.
XG_NAMES = {
    "expected_goals_xg", "expected_goals", "expected_goal", "xg",
    "expected_goals_total", "expected_goals_x_g",
}


def label_key(label):
    return re.sub(r"[^a-z0-9]+", "_", str(label or "").casefold()).strip("_")


def is_xg_label(label):
    return label_key(label) in XG_NAMES


def number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
        if not value or value.casefold() in {"-", "n/a", "null", "none", "nan"}:
            return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    # Unusual but plausible xG can exceed 10. Don't silently clip; flag at report level.
    return v if math.isfinite(v) and v >= 0 else None


def unique_or_none(items):
    """Return a numeric value only if duplicate labels don't disagree."""
    if not items:
        return None, "MISSING"
    if any(v is None for v in items):
        return None, "INVALID_VALUE"
    if any(abs(v - items[0]) > 1e-9 for v in items[1:]):
        return None, "CONFLICTING_DUPLICATE_XG"
    return items[0], "OK"


def lfa_xg(payload):
    """Return pair if both home and away xG explicitly present."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {"status": "INVALID_DOCUMENT", "labels": [], "values": None}
    stats = data.get("stats")
    if not isinstance(stats, list):
        return {"status": "INVALID_STATS_SHAPE", "labels": [], "values": None}
    matches = [v for v in stats if isinstance(v, dict)
               and is_xg_label(v.get("label") or v.get("type"))]
    labels = sorted({str(v.get("label") or v.get("type")) for v in matches})
    if not matches:
        return {"status": "MISSING", "labels": labels, "values": None}
    home, hs = unique_or_none([number(v.get("home")) for v in matches])
    away, as_ = unique_or_none([number(v.get("away")) for v in matches])
    status = "PAIRED" if hs == as_ == "OK" else f"INCOMPLETE_{hs}_{as_}"
    return {"status": status, "labels": labels,
            "values": [home, away] if status == "PAIRED" else None}


def api_xg(payload, expected_home, expected_away):
    if not isinstance(payload, dict):
        return {"status": "INVALID_DOCUMENT", "labels": [], "values": None}
    blocks = payload.get("response")
    if blocks == [] and payload.get("results") == 0 and not payload.get("errors"):
        return {"status": "CONFIRMED_EMPTY", "labels": [], "values": None}
    if not isinstance(blocks, list) or len(blocks) != 2:
        return {"status": "INVALID_BLOCKS", "labels": [], "values": None}
    by_id = {}
    for block in blocks:
        team = block.get("team") if isinstance(block, dict) else None
        team_id = team.get("id") if isinstance(team, dict) else None
        if team_id is None or str(team_id) in by_id:
            return {"status": "INVALID_TEAM_ID", "labels": [], "values": None}
        by_id[str(team_id)] = block
    if (expected_home == expected_away or
            set(by_id) != {str(expected_home), str(expected_away)}):
        return {"status": "TEAM_MISMATCH", "labels": [], "values": None}
    values, labels, side_status = [], [], []
    for tid in (str(expected_home), str(expected_away)):
        entries = by_id[tid].get("statistics")
        if not isinstance(entries, list):
            return {"status": "INVALID_STATS_SHAPE", "labels": [], "values": None}
        found = [v for v in entries if isinstance(v, dict) and is_xg_label(v.get("type"))]
        labels += [str(v.get("type")) for v in found]
        n, st = unique_or_none([number(v.get("value")) for v in found])
        values.append(n)
        side_status.append(st)
    status = "PAIRED" if side_status == ["OK", "OK"] else "INCOMPLETE_" + "_".join(side_status)
    return {"status": status, "labels": sorted(set(labels)),
            "values": values if status == "PAIRED" else None}


def paired_study():
    pilot, wave, pp, wp = p22.load_and_verify_manifest()
    all_rows = []
    for target, cohort, folder, h in (
        *((t, "P20", p20.RUN, None) for t in pilot),
        *((t, "P21", p21.RUN, wp["wave_sha256"]) for t in wave),
    ):
        lrec = p22.receipt_verified(target, folder, "LFA", h)
        arec = p22.receipt_verified(target, folder, "API", h)
        assessment = p21.assess_pair(target, lrec, arec)
        if assessment.get("status") != "VALID_RESEARCH_PAIR":
            raise SystemExit(f"STOP: invalid paired identity for {target['canonical_id']}")
        left = lfa_xg(lrec["payload"])
        right = api_xg(arec["payload"], target["api_home_team_id"], target["api_away_team_id"])
        diffs = None
        if left["values"] is not None and right["values"] is not None:
            diffs = [round(a-b, 6) for a,b in zip(left["values"], right["values"])]
        all_rows.append({
            "canonical_id": int(target["canonical_id"]),
            "external_id": target["external_id"],
            "wave": cohort,
            "research_bucket": target["research_bucket"],
            "baseline": "API_CORE" if target["api_raw_core"] else "API_GAP",
            "lfa": left,
            "api": right,
            "lfa_minus_api": diffs,
            "pair_gap_seconds": assessment["gap_seconds"],
        })
    if len(all_rows) != 20:
        raise SystemExit("STOP: expected exactly 20 valid P20/P21 pairs")
    return all_rows, pp["pilot_sha256"], wp["wave_sha256"]


def historical_p15():
    """P15 is a different-time, selected-gap study; report separately."""
    m = p20.load(SHADOW15 / "manifest.json")
    targets = m.get("targets")
    if (not isinstance(targets, list) or len(targets) != 24
            or p20.sha(targets) != m.get("cohort_sha256")):
        raise SystemExit("STOP: P15 frozen manifest mismatch")
    checked = []
    missing = 0
    for t in targets:
        mid = str(t["external_id"])
        file = next((candidate for candidate in (
            SHADOW15 / "details" / (mid + ".json"),
            p20.ROOT / "p14_time_details" / (mid + ".json"),
            p20.ROOT / "p5_details" / (mid + ".json"),
        ) if candidate.is_file()), None)
        if file is None:
            missing += 1
            continue
        rec = p20.load(file)
        payload = rec.get("response") or rec
        if "response_sha256" in rec and p20.sha(payload) != rec["response_sha256"]:
            raise SystemExit(f"STOP: P15 receipt SHA mismatch: {mid}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or str(data.get("match_id")) != mid:
            raise SystemExit(f"STOP: P15 receipt identity mismatch: {mid}")
        d = p20.parse_date(data.get("match_date"), naive_utc=True)
        c = p20.parse_date(t["canonical_utc"])
        if not d or not c or abs((d-c).total_seconds()) > 900 or data.get("stale") is True:
            raise SystemExit(f"STOP: P15 timestamp/metadata mismatch: {mid}")
        checked.append({"canonical_id": int(t["canonical_id"]),
                        "external_id": mid,
                        "lfa": lfa_xg(payload)})
    return checked, missing, m["cohort_sha256"]


def totals_for(rows):
    c = Counter()
    deviations = []
    labels = Counter()
    for row in rows:
        c["VALID_PAIRS"] += 1
        l = row["lfa"]
        a = row["api"]
        c["LFA_XG"] += int(l["status"] == "PAIRED")
        c["API_XG"] += int(a["status"] == "PAIRED")
        c[row["wave"] + "_LFA_XG"] += int(l["status"] == "PAIRED")
        c[row["wave"] + "_API_XG"] += int(a["status"] == "PAIRED")
        for lab in l["labels"]:
            labels[lab] += 1
        if l["status"] not in ("PAIRED", "MISSING"):
            c["LFA_INCOMPLETE_OR_INVALID"] += 1
        if a["status"] not in ("PAIRED", "MISSING", "CONFIRMED_EMPTY"):
            c["API_INCOMPLETE_OR_INVALID"] += 1
        if l["status"] == a["status"] == "PAIRED":
            c["BOTH_XG"] += 1
            deviations.extend([abs(x) for x in row["lfa_minus_api"]])
        elif l["status"] == "PAIRED":
            c["LFA_ONLY_XG"] += 1
        elif a["status"] == "PAIRED":
            c["API_ONLY_XG"] += 1
        elif l["status"] == "MISSING" and a["status"] in ("MISSING", "CONFIRMED_EMPTY"):
            c["NEITHER_XG"] += 1
        else:
            c["UNRESOLVED_XG"] += 1
    for k in ("LFA_XG", "API_XG", "P20_LFA_XG", "P21_LFA_XG",
              "P20_API_XG", "P21_API_XG", "BOTH_XG", "LFA_ONLY_XG",
              "API_ONLY_XG", "NEITHER_XG", "UNRESOLVED_XG"):
        c.setdefault(k, 0)
    return dict(c), {
        "absolute_values_compared": len(deviations),
        "mean_abs_diff": round(mean(deviations), 5) if deviations else None,
        "median_abs_diff": round(median(deviations), 5) if deviations else None,
        "max_abs_diff": round(max(deviations), 5) if deviations else None,
        "exact_values": sum(x < 1e-9 for x in deviations),
    }, dict(labels)


def main():
    paired, pilot_sha, wave_sha = paired_study()
    p15, missing, p15_sha = historical_p15()
    totals, diff, labels = totals_for(paired)
    historical = {
        "aligned_receipts": len(p15),
        "missing_receipts": missing,
        "lfa_paired_xg": sum(r["lfa"]["status"] == "PAIRED" for r in p15),
        "xg_labels": dict(Counter(label for row in p15 for label in row["lfa"]["labels"])),
    }
    out = {
        "type": "LFA_P24_CORRECTED_XG_READONLY",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "cohort_p19_sha256": p20.COHORT,
        "pilot_p20_sha256": pilot_sha,
        "wave_p21_sha256": wave_sha,
        "p15_cohort_sha256": p15_sha,
        "totals": totals,
        "paired_lfa_labels": labels,
        "xg_value_agreement": diff,
        "p15_historical": historical,
        "rows": paired,
        "p15_rows": p15,
        "interpretation_limits": [
            "P20/P21 are stratified cohorts, not population-level estimates.",
            "P15 receipts were collected on another schedule, so do not pool coverage ratios.",
            "Matching xG values are not independent truth verification.",
            "Source RAW and original P20/P21 reports remain immutable; this is a corrected derived audit.",
            "All identities remain research-only; no canonical or product writes.",
        ],
    }
    path = OUT / ("p24_corrected_xg_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    p20.write_once(path, out)
    print("LFA P24 — CORRECTED RAW xG / NO HTTP / NO DATABASE")
    print("PAIRED_TOTALS", totals)
    print("LFA_RAW_XG_LABELS", labels)
    print("XG_AGREEMENT", diff)
    print("P15_HISTORICAL", historical)
    print("PER_MATCH_XG")
    for row in paired:
        print(" ", row["canonical_id"], row["wave"],
              "LFA", row["lfa"]["values"], row["lfa"]["status"],
              "API", row["api"]["values"], row["api"]["status"],
              "DELTA", row["lfa_minus_api"])
    print("REPORT", path)
    print("RESEARCH_ONLY; NO SAFE, HTTP 0, DB 0")
    return out


if __name__ == "__main__":
    main()
