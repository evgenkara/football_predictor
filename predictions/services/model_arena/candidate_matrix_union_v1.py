"""Independent per-market historical universe from existing on-disk predictions.

Data sources: M10/V091 replay, M16D and M13 shadow ledgers, canonical odds
already in PostgreSQL, and settled Match scores. NO remote/provider calls.
Unlike Candidate Matrix v2 this uses a UNION of source match IDs, not the
intersection requiring all three model families on one fixture.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import json

from . import candidate_matrix_v2 as base
from .meta_decision_v2 import digest

ROOT = Path("artifacts/model_arena/candidate_matrix_union_v1")
FEATURES = ROOT / "features.jsonl.gz"
TARGETS = ROOT / "targets.jsonl.gz"
MANIFEST = ROOT / "manifest.json"
FAMILY_ORDER = ("1X2", "OU25", "BTTS")
X1_FIELDS = ("m2b", "m3b", "m4", "m5", "m6", "all5_avg", "fp3_avg", "rich_avg")
OU_FIELDS = ("m2b_over_25",)
FORBIDDEN_RAW = base.FORBIDDEN_FEATURE_KEYS


def _sources():
    paths = {"1X2": base.X1_SOURCE, "OU25": base.M16D_SOURCE, "BTTS": base.M13_SOURCE}
    rows, missing = {}, []
    for family, path in paths.items():
        if path.is_file():
            rows[family] = base.read_jsonl(path)
        else:
            rows[family] = []
            missing.append(family)
    if all(not rows[name] for name in FAMILY_ORDER):
        raise FileNotFoundError("No historical prediction ledgers found in M10/M16D/M13 paths")
    return rows, paths, missing


def _x1_raw(rows):
    by_match = defaultdict(list)
    for row in rows:
        by_match[int(row["match_id"])].append(row)
    return by_match


def _state_time(state):
    return state.get("state_asof")


def _json_state(state):
    return {key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in state.items()}


def build_union_states(source_rows):
    x1 = base.build_x1_index(source_rows["1X2"]) if source_rows["1X2"] else {}
    ou = base.build_m16d_index(source_rows["OU25"]) if source_rows["OU25"] else {}
    bt = base.build_m13_index(source_rows["BTTS"]) if source_rows["BTTS"] else {}
    indexed = {"1X2": x1, "OU25": ou, "BTTS": bt}
    all_ids = sorted(set(x1) | set(ou) | set(bt))
    counters = Counter()
    states = []
    x1_raw = _x1_raw(source_rows["1X2"])
    ou_raw = _x1_raw(source_rows["OU25"])
    for match_id in all_ids:
        participating = {family: indexed[family][match_id]
                         for family in FAMILY_ORDER if match_id in indexed[family]}
        if len({state["kickoff"] for state in participating.values()}) != 1:
            counters["conflicting_kickoff_match"] += 1
            continue
        for family, state in participating.items():
            kickoff, decision = state["kickoff"], _state_time(state)
            if decision is None or decision >= kickoff:
                counters["invalid_pre_match_state"] += 1
                continue
            captured = state.get("captured_at")
            scoring = state.get("scoring_time")
            if (captured is not None and captured > decision or
                    scoring is not None and scoring > decision):
                counters["source_time_after_decision"] += 1
                continue
            enriched = {}
            if family == "1X2":
                candidates = [r for r in x1_raw[match_id]
                              if (r.get("snapshot_id") == state.get("snapshot_id") and
                                  base._x1_state_asof(r) == decision)]
                if len(candidates) == 1:
                    enriched["x1"] = {field: candidates[0].get(field) for field in X1_FIELDS}
                else:
                    counters["missing_x1_expansion"] += 1
            if family == "OU25":
                candidates = [r for r in ou_raw[match_id]
                              if (r.get("snapshot_id") == state.get("snapshot_id") and
                                  base._model_output_asof(r) == decision)]
                if len(candidates) == 1:
                    enriched["ou25"] = {field: candidates[0].get(field) for field in OU_FIELDS}
                else:
                    counters["missing_ou_expansion"] += 1
            row = {
                "experiment": "candidate_matrix_union_v1",
                "schema_version": 1,
                "match_id": match_id,
                "kickoff": kickoff.isoformat(),
                "decision_asof": decision.isoformat(),
                "active_market": family,
                "hours_to_kickoff": (kickoff - decision).total_seconds() / 3600,
                "models": {family: _json_state(state)},
                "markets": {},
                "feature_expansion": enriched,
                "quality": {"temporal_valid": True, "independent_market_union": True},
            }
            states.append(row)
            counters[f"state_{family}"] += 1
    states.sort(key=lambda r: (r["kickoff"], r["match_id"], FAMILY_ORDER.index(r["active_market"])))
    return states, counters


def build_from_existing():
    sources, paths, missing = _sources()
    features, counts = build_union_states(sources)
    # Read only the local canonical odds ledger; no provider calls.
    canonical, roles = base.build_canonical_state_index(features)
    market_counts = Counter()
    for feature in features:
        family = feature["active_market"]
        decision = base.parse_dt(feature["decision_asof"])
        kickoff = base.parse_dt(feature["kickoff"])
        payload = base.build_market_payload(
            canonical.get(feature["match_id"], {}).get(roles[family], {}),
            decision_asof=decision, kickoff=kickoff,
        )
        feature["markets"][family] = payload
        market_counts[f"{family}_market_available" if payload["available"]
                      else f"{family}_market_unavailable"] += 1
    base.validate_features(features)
    targets, target_counts = base.build_targets(features)
    # No changes to production tables or any source artifact.
    ROOT.mkdir(parents=True, exist_ok=True)
    base.write_jsonl_gz(FEATURES, features)
    base.write_jsonl_gz(TARGETS, targets)
    manifest = {
        "version": "candidate_matrix_union_v1", "status": "LOCAL_READ_ONLY_REBUILDABLE",
        "policy": "Independent per-market sources / strict decision-time cutoff",
        "files": {p.name: {"sha256": digest(p), "bytes": p.stat().st_size}
                  for p in (FEATURES, TARGETS)},
        "source_ledger_sha256": {name: digest(paths[name]) if paths[name].is_file() else None
                                 for name in FAMILY_ORDER},
        "missing_sources": missing,
        "rows": len(features),
        "unique_matches": len({r["match_id"] for r in features}),
        "settled_matches": len(targets),
        "model_states": dict(sorted(counts.items())),
        "markets": dict(sorted(market_counts.items())),
        "targets": dict(sorted(target_counts.items())),
        "provider_http_requests": 0,
        "database_writes": 0,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest
