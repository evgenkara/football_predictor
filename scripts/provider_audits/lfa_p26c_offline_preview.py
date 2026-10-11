#!/usr/bin/env python3
"""LFA P26C: offline replay of frozen P20/P21 receipts against the REAL
provider_data LFA normalizer in a separate Git worktree. Does NOT configure
Django, inspect database credentials, contact network, or create files.

Run FROM the Magicscore primary research root:
  python scripts/provider_audits/lfa_p26c_offline_preview.py

By default, provider worktree is /tmp/magicscore-provider-pipeline-v2.
Override with P26_PROVIDER_WORKTREE to a different pre-existing worktree.
"""
from __future__ import annotations

import ast
import hashlib
import os
import sys
from collections import Counter
from pathlib import Path

# Keep this read-only even when Python imports the existing research modules.
sys.dont_write_bytecode = True

AUDITED_SHA256 = "cc64565bc6d1e03cc4f442fac740e29064f0719bb9c1d7947392bc34e725039e"
VERSION = "live_football_api_stats_shadow_v1"
EXPECTED = {"pairs_normalized": 20, "core_four": 18, "xg_usable": 8,
            "xg_zero_pair_quarantine": 1, "value_mismatches_vs_P25": 0}
FIELDS = {"shots": "shots", "shots_on_target": "shots_on_goal",
          "corners": "corners", "possession": "possession", "expected_goals": "xg"}
CORE = ("shots", "shots_on_goal", "corners", "possession")
REGISTRY_LINE = ('("live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS): '
                 '(live_football_api.VERSION, live_football_api.normalize_statistics)')


def require(condition, message):
    if not condition:
        raise SystemExit("STOP: " + message)


def same_number(left, right):
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    try:
        return abs(float(left) - float(right)) < 1e-8
    except (TypeError, ValueError, OverflowError):
        return False


def evaluate_row(row, output):
    """Match-wise checks against P25, keeping quarantined zero-pair distinct."""
    stats = output.stats
    conflicts = output.conflicts
    core = all(f"{side}_{field}" in stats for field in CORE
               for side in ("home", "away"))
    xg = all(f"{side}_xg" in stats for side in ("home", "away"))
    quarantine = conflicts.get("xg", {}).get("reason") == "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE"
    mismatches = []
    for source, target in FIELDS.items():
        for side in ("home", "away"):
            key = f"{side}_{source}"
            expected = row["fields"][key]["lfa_value"]
            got = stats.get(f"{side}_{target}")
            if quarantine and source == "expected_goals" and expected == 0:
                if got is not None:
                    mismatches.append((key, expected, got))
                continue
            if not same_number(expected, got):
                mismatches.append((key, expected, got))
    return core, xg, quarantine, mismatches


def static_preflight(provider_root: Path, research_root: Path):
    p = provider_root / "provider_data/normalizers/live_football_api.py"
    registry = provider_root / "provider_data/normalizers/registry.py"
    base = provider_root / "provider_data/normalizers/base.py"
    p25 = research_root / "scripts/provider_audits/lfa_p25_shadow_projection.py"
    require(all(path.is_file() for path in (p, registry, base, p25)),
            "missing normalizer/registry/base/P25 script; check both worktrees")
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    require(digest == AUDITED_SHA256, f"LFA normalizer SHA mismatch {digest}")
    source = registry.read_text(encoding="utf8")
    ast.parse(source, filename=str(registry))
    require(source.count(REGISTRY_LINE) == 1,
            "LFA normalizer not registered exactly once")
    require("from provider_data.normalizers import api_football, bsd_football, live_football_api" in source,
            "LFA normalizer import missing")
    return digest


def main():
    research_root = Path.cwd().resolve()
    provider_root = Path(os.environ.get("P26_PROVIDER_WORKTREE",
                  "/tmp/magicscore-provider-pipeline-v2")).resolve()
    digest = static_preflight(provider_root, research_root)
    audit_dir = research_root / "scripts/provider_audits"
    for path in (str(provider_root), str(audit_dir)):
        if path in sys.path:
            sys.path.remove(path)
    sys.path.insert(0, str(audit_dir))
    sys.path.insert(0, str(provider_root))

    # Real, unmodified normalizer & NormalizationOutput. No registry import here:
    # registry imports provider_data.models and would initialize Django ORM.
    from provider_data.normalizers.live_football_api import (
        VERSION as installed_version, normalize_statistics,
    )
    import lfa_p25_shadow_projection as p25
    from lfa_p20_paired_pilot import RUN as pilot_dir
    from lfa_p21_paired_wave import RUN as wave_dir
    from lfa_p22_discrepancy_forensics import receipt_verified

    require(installed_version == VERSION, f"normalizer version changed: {installed_version}")
    rows, _, wp = p25.build()     # immutable receipts verified; NO reports written
    pilot, wave, _, _ = p25.p22.load_and_verify_manifest()
    targets = {int(t["canonical_id"]): t for t in pilot + wave}
    require(len(rows) == len(targets) == 20, "cohort not 20 unique matches")

    counts = Counter()
    failures = []
    zero_pair_games = []
    for row in rows:
        mid = row["canonical_id_research_hint"]
        require(mid in targets, f"unexpected match {mid}")
        target = targets[mid]
        folder = pilot_dir if row["wave"] == "P20" else wave_dir
        wave_sha = None if row["wave"] == "P20" else wp["wave_sha256"]
        receipt = receipt_verified(target, folder, "LFA", wave_sha)
        output = normalize_statistics(receipt["payload"])
        core, xg, quarantine, diffs = evaluate_row(row, output)
        counts["pairs_normalized"] += 1
        counts["core_four"] += int(core)
        counts["xg_usable"] += int(xg)
        counts["xg_zero_pair_quarantine"] += int(quarantine)
        counts["stats_values"] += len(output.stats)
        counts["conflict_fields"] += len(output.conflicts)
        counts["value_mismatches_vs_P25"] += len(diffs)
        if quarantine:
            zero_pair_games.append(mid)
        for field, exp, got in diffs:
            failures.append({"match": mid, "field": field, "p25": exp, "p26": got})

    print("LFA P26C — REAL PROVIDER_DATA NORMALIZER / FROZEN RAW / NO DJANGO")
    print("WORKTREE", provider_root)
    print("NORMALIZER_SHA256", digest)
    print("VERSION", installed_version)
    print("COUNTS", dict(counts))
    print("XG_ZERO_PAIR_QUARANTINE", zero_pair_games)
    print("MISMATCHES", failures[:20])
    print("HTTP 0 / DATABASE 0 / DJANGO 0 / FILE WRITES 0 / SAFE 0 / PRODUCT 0")
    for key, value in EXPECTED.items():
        require(counts[key] == value, f"{key}: expected {value}, got {counts[key]}")
    require(zero_pair_games == [1506153], "unexpected xG zero-pair quarantine match")
    print("P26C VALIDATED: OK. No RAW imported or production promotion.")


if __name__ == "__main__":
    main()
