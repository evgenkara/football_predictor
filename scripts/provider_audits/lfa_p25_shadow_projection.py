#!/usr/bin/env python3
"""P25 LFA/API-Football per-field shadow projection from frozen P20/P21 receipts.

Research-only foundation for provider_data: immutable source receipts are verified;
per-field values and provenance are kept separate; no winner/source is selected.
No HTTP, no Django, no PostgreSQL, no production/model/canonical writes.

Run from Magicscore project root after P20/P21/P24:
  python scripts/provider_audits/lfa_p25_shadow_projection.py
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import lfa_p20_paired_pilot as p20
import lfa_p21_paired_wave as p21
import lfa_p22_discrepancy_forensics as p22
import lfa_p24_xg_reaudit as p24
from lfa_p18c_api_maturity_recheck import lfa_pairs

VERSION = "lfa_dual_source_shadow_v1"
FIELDS = ("shots", "shots_on_target", "corners", "possession", "expected_goals")
OUT = p20.P19 / "p25_shadow_projection_v1" / "reports"


def finite_pair(value):
    """Return only complete nonnegative pairs. Never treat zero as missing."""
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    result = []
    for v in value:
        if v is None or isinstance(v, bool):
            return None
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(n) or n < 0:
            return None
        result.append(n)
    return result


def assess_field(field, lfa, api):
    """Never merge nonidentical numbers. xG may use distinct proprietary models."""
    if lfa is None and api is None:
        status = "BOTH_ABSENT"
    elif lfa is None:
        status = "API_ONLY"
    elif api is None:
        status = "LFA_ONLY"
    elif abs(lfa - api) < 1e-9:
        status = "AGREE_EXACT"
    else:
        status = "DISAGREE_NO_MERGE"
    return {
        "status": status,
        "absolute_difference": round(abs(lfa - api), 6)
            if lfa is not None and api is not None else None,
        "source_of_truth": None,
        "canonical_merged_value": None,
        "model_use_permitted": False,
        "note": ("xG is source/model-dependent; even small differences are retained"
                 if field == "expected_goals" else "no source-of-truth promotion"),
    }


def make_projection(target, lrec, arec, wave):
    gate = p21.assess_pair(target, lrec, arec)
    if gate.get("status") != "VALID_RESEARCH_PAIR":
        raise ValueError(f"Invalid research pair: {target['canonical_id']}: {gate.get('status')}")

    lfa_core = lfa_pairs(lrec["payload"]["data"])
    api_gate, api_core = p20.api_evaluation(target, arec["payload"])
    if api_gate not in ("API_CONFIRMED_EMPTY", "API_TEAMS_VERIFIED"):
        raise ValueError(f"Invalid API team identities: {target['canonical_id']}: {api_gate}")

    lx = p24.lfa_xg(lrec["payload"])
    ax = p24.api_xg(arec["payload"], target["api_home_team_id"],
                    target["api_away_team_id"])
    # xG MUST be supplied only by strict P24 duplicate-aware validation.
    # The older P18 normalizer silently overwrote duplicate labels.
    lfa_fields = {k: finite_pair(v) for k, v in lfa_core.items()
                  if k in FIELDS and k != "expected_goals"}
    api_fields = {k: finite_pair(v) for k, v in api_core.items()
                  if k in FIELDS and k != "expected_goals"}
    if lx["status"] == "PAIRED":
        lfa_fields["expected_goals"] = finite_pair(lx["values"])
    if ax["status"] == "PAIRED":
        api_fields["expected_goals"] = finite_pair(ax["values"])

    sources = {
        "LFA": {
            "provider": "live_football_api",
            "external_match_id": str(target["external_id"]),
            "payload_sha256": lrec["payload_sha256"],
            "observed_at_utc": lrec["fetched_at_utc"],
            "kickoff_timezone_assumption": "UTC_PROVISIONAL",
            "identity_gate": gate["status"],
            "source_xg_status": lx["status"],
            "source_xg_labels": lx["labels"],
        },
        "API": {
            "provider": "api_football",
            "external_match_id": str(target["api_fixture_id"]),
            "payload_sha256": arec["payload_sha256"],
            "observed_at_utc": arec["fetched_at_utc"],
            "identity_gate": api_gate,
            "source_xg_status": ax["status"],
            "source_xg_labels": ax["labels"],
        },
    }

    fields = {}
    for field in FIELDS:
        lpair = lfa_fields.get(field)
        apair = api_fields.get(field)
        # 0/0 is numeric evidence, but in xG can be an unpopulated placeholder.
        zero_pair_review = field == "expected_goals" and any(
            p == [0.0, 0.0] for p in (lpair, apair)
        )
        for side, index in (("home", 0), ("away", 1)):
            lv = lpair[index] if lpair is not None else None
            av = apair[index] if apair is not None else None
            evaluation = assess_field(field, lv, av)
            evaluation["lfa_value"] = lv
            evaluation["api_value"] = av
            evaluation["needs_review"] = bool(zero_pair_review or
                evaluation["status"] == "DISAGREE_NO_MERGE")
            evaluation["review_reasons"] = (
                (["XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE"] if zero_pair_review else [])
                + (["SOURCE_VALUES_DIFFER"] if evaluation["status"] == "DISAGREE_NO_MERGE" else [])
            )
            evaluation["source_receipts"] = {
                "LFA": sources["LFA"]["payload_sha256"],
                "API": sources["API"]["payload_sha256"],
            }
            fields[f"{side}_{field}"] = evaluation

    return {
        "normalization_version": VERSION,
        "research_only": True,
        "production_safe": False,
        "canonical_id_research_hint": int(target["canonical_id"]),
        "lfa_external_id": str(target["external_id"]),
        "api_fixture_id": str(target["api_fixture_id"]),
        "wave": wave,
        "baseline": "API_CORE" if target["api_raw_core"] else "API_GAP",
        "research_bucket": target["research_bucket"],
        "pair_gap_seconds": gate["gap_seconds"],
        "sources": sources,
        "fields": fields,
    }


def build():
    pilot, wave, pp, wp = p22.load_and_verify_manifest()
    rows = []
    for target, label, folder, wave_sha in (
        *((t, "P20", p20.RUN, None) for t in pilot),
        *((t, "P21", p21.RUN, wp["wave_sha256"]) for t in wave),
    ):
        lrec = p22.receipt_verified(target, folder, "LFA", wave_sha)
        arec = p22.receipt_verified(target, folder, "API", wave_sha)
        rows.append(make_projection(target, lrec, arec, label))
    if len(rows) != 20:
        raise SystemExit("STOP: expected 20 unique frozen paired observations")
    if len({r["canonical_id_research_hint"] for r in rows}) != 20:
        raise SystemExit("STOP: duplicate canonical research ID")
    return rows, pp, wp


def totals(rows):
    counts = Counter()
    reviews = Counter()
    for row in rows:
        counts["VALID_RESEARCH_PAIRS"] += 1
        for field, cell in row["fields"].items():
            counts[cell["status"]] += 1
            if field.endswith("expected_goals") and cell["lfa_value"] is not None:
                counts["LFA_XG_SIDES_PRESENT"] += 1
            if cell["needs_review"]:
                reviews["review_fields"] += 1
                for cause in cell["review_reasons"]:
                    reviews[cause] += 1
    return dict(counts), dict(reviews)


def main():
    rows, pp, wp = build()
    t, review = totals(rows)
    payload = {
        "type": "LFA_PROVIDER_DATA_SHADOW_PROJECTION_NOT_IMPORTED",
        "normalization_version": VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "p19_cohort_sha256": p20.COHORT,
        "p20_pilot_sha256": pp["pilot_sha256"],
        "p21_wave_sha256": wp["wave_sha256"],
        "counts": t,
        "reviews": review,
        "rows": rows,
        "conditions": [
            "No winner or merged value selected, including exact matches.",
            "All provider source observations are preserved individually.",
            "Naive LFA kickoff timestamps interpreted as UTC for research only.",
            "Zero/zero xG retained as numeric but quarantined as possible placeholder.",
            "No provider_data records created. No canonical or product/model use.",
            "Balanced P19 design is not representative of population prevalence.",
        ],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / ("p25_shadow_projection_" + datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ") + ".json")
    p20.write_once(path, payload)
    print("LFA P25 — PROVIDER_DATA SHADOW PROJECTION (OFFLINE, NOT IMPORTED)")
    print("PAIRS", len(rows), "FIELDS", len(rows) * len(FIELDS) * 2)
    print("COUNTS", t)
    print("REVIEWS", review)
    print("MATCH_XG_ZERO_ZERO_REVIEW", [r["canonical_id_research_hint"] for r in rows
        if "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE" in
        r["fields"]["home_expected_goals"]["review_reasons"]])
    print("OUTPUT", path)
    print("HTTP 0 / DB 0 / SAFE 0 / PRODUCT USE 0")


if __name__ == "__main__":
    main()
