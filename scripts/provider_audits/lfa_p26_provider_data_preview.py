#!/usr/bin/env python3
"""P26: offline compatibility of frozen P20/P21 LFA RAW with provider_data normalizer.

Research only. Requires project P25/P20/P21 scripts and immutable receipts.
No HTTP, no ORM queries/writes, no SAFE or product routing.
Run after installing live_football_api.py and registering stats normalizer:
  python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p26_provider_data_preview.py', run_name='__main__')"
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
for path in (str(ROOT), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import lfa_p25_shadow_projection as p25
from provider_data.models import ProviderCapabilityCode
from provider_data.normalizers.registry import get_normalizer

MAP = {"shots": "shots", "shots_on_target": "shots_on_goal",
       "corners": "corners", "possession": "possession",
       "expected_goals": "xg"}


def main():
    ver, normalizer = get_normalizer("live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS)
    assert ver == "live_football_api_stats_shadow_v1", f"STOP unexpected version {ver}"
    rows, _, wp = p25.build()  # strict frozen receipt verification from P25
    pilot, wave, _, _ = p25.p22.load_and_verify_manifest()
    targets = {int(t["canonical_id"]): t for t in pilot + wave}
    assert len(rows) == len(targets) == 20, "STOP: cohort changed"
    counts = Counter()
    differences = []
    zero_pair_research = []

    for row in rows:
        from lfa_p20_paired_pilot import RUN as P20_RUN
        from lfa_p21_paired_wave import RUN as P21_RUN
        from lfa_p22_discrepancy_forensics import receipt_verified
        # P25 verified every match above. Replay exact immutable receipt again.
        target = targets[row["canonical_id_research_hint"]]
        folder = P20_RUN if row["wave"] == "P20" else P21_RUN
        wave_sha = wp["wave_sha256"] if row["wave"] == "P21" else None
        receipt = receipt_verified(target, folder, "LFA", wave_sha)
        output = normalizer(receipt["payload"])
        counts["pairs_normalized"] += 1
        counts["stats_values"] += len(output.stats)
        counts["conflict_fields"] += len(output.conflicts)
        if all(k in output.stats for k in (
            "home_shots", "away_shots", "home_shots_on_goal", "away_shots_on_goal",
            "home_corners", "away_corners", "home_possession", "away_possession"
        )):
            counts["core_four"] += 1
        if "home_xg" in output.stats and "away_xg" in output.stats:
            counts["xg_usable"] += 1
        if output.conflicts.get("xg", {}).get("reason") == "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE":
            zero_pair_research.append(row["canonical_id_research_hint"])
            counts["xg_zero_pair_quarantine"] += 1
        for field, canonical in MAP.items():
            for side in ("home", "away"):
                expect = row["fields"][f"{side}_{field}"]["lfa_value"]
                got = output.stats.get(f"{side}_{canonical}")
                zero_review = canonical == "xg" and \
                    output.conflicts.get("xg", {}).get("reason") == "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE"
                if zero_review and expect == 0:
                    continue
                if (expect is None) != (got is None) or (expect is not None and abs(expect-got) > 1e-8):
                    differences.append({"match": row["canonical_id_research_hint"],
                                        "field": f"{side}_{field}", "p25": expect,
                                        "normalizer": got})
    counts["value_mismatches_vs_P25"] = len(differences)
    print("LFA P26 — PROVIDER_DATA NORMALIZER OFFLINE PREVIEW")
    print("VERSION", ver, "PAIRS", len(rows), "COUNTS", dict(counts))
    print("ZERO_XG_REVIEW", zero_pair_research)
    print("MISMATCHES", differences[:15])
    print("HTTP 0 / DB 0 / SAFE 0 / PRODUCT 0")
    if differences or counts["core_four"] != 18 or counts["xg_usable"] != 8 or \
            zero_pair_research != [1506153]:
        raise SystemExit("STOP: normalizer disagrees with frozen P25; investigate, do not import")
    print("P26 OFFLINE NORMALIZER VALIDATED; NO DATABASE IMPORT PERFORMED")


if __name__ == "__main__":
    main()
