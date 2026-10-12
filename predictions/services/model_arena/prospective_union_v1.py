"""Read-only UNION of actual Model Arena prospective ledgers, not an intersection.

No providers, DB access, backfills, fitted models or product writes. Candidate
snapshots and their settlements are kept physically separate, with source
lineage. This is an evidence corpus, NOT a trained/meta-promoted model.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import gzip
import io
import json
import os

VERSION = "model_arena_prospective_union_v1"
SOURCE_ROOT = Path("artifacts/model_arena")
OUTPUT_ROOT = SOURCE_ROOT / "prospective_union_v1"
CANDIDATE_SUFFIXES = ("prospective_candidates.jsonl", "prospective_candidates.jsonl.gz")
INVALID_STATUS = {"void", "cancelled", "canceled", "postponed", "abandoned", "pending", "scheduled"}
TARGET_FIELDS = {
    "home_goals", "away_goals", "total_goals", "actual_1x2", "actual_ou25",
    "actual_btts", "actual_outcome", "actual_totals_side", "actual_btts_side",
    "hit", "market_correct", "v091_correct", "settled", "settled_at", "profit",
    "profit_units", "settlement_status", "settlement_type", "selection_advantage",
    "ou25_hit", "btts_hit", "over_15_hit", "over_25_hit", "over_35_hit",
}
TIMESTAMP_FIELDS = (
    "candidate_created_at", "decision_asof", "scoring_time", "feature_asof",
    "source_candidate_created_at", "captured_at", "t24_captured_at",
    "t24_source_updated_at", "source_updated_at", "v091_generated_at",
    "v091_data_cutoff", "m16d_scoring_time", "m13_scoring_time",
    "x1_state_asof", "goal_state_asof", "decision_point_at",
    "portfolio_observed_at", "source_created_at",
)


def as_utc(value):
    if value is None or value == "":
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def sha_file(path):
    digest = sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_jsonl(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"Not an object: {path}:{lineno}")
                yield row


def write_jsonl(path, rows):
    tmp = path.with_name(path.name + ".tmp")
    # Fixed mtime and header for byte-for-byte deterministic outputs.
    with tmp.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, filename="", mode="wb", mtime=0) as compressed:
            with io.TextIOWrapper(compressed, encoding="utf-8") as fh:
                for row in rows:
                    fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n")
    os.replace(tmp, path)


def paths(root):
    """Auto-discover current and future Arena candidate ledgers only."""
    if not root.exists():
        return []
    found = []
    for pattern in ("*prospective_candidates.jsonl", "*prospective_candidates.jsonl.gz"):
        found.extend(root.rglob(pattern))
    return sorted(set(p for p in found if OUTPUT_ROOT not in p.parents), key=str)


def ledger_role(source):
    """Derived selectors are risk evidence, not independent probability experts."""
    text = source.lower()
    if any(word in text for word in ("router", "selector", "pairwise", "predictability",
                                     "portfolio", "fragility", "movement", "risk")):
        return "ROUTER_CONTEXT"
    return "MODEL_CANDIDATE"


def safe_payload(row):
    """Exclude all target-like fields, even if a bad ledger mixed predictions/results."""
    def safe_key(key):
        low = str(key).lower()
        return (low not in TARGET_FIELDS
                and not low.startswith("actual_")
                and not low.endswith("_hit")
                and not low.endswith("_profit")
                and not low.startswith("profit_")
                and not low.endswith("_pnl")
                and "settlement" not in low
                and not low.startswith("realized_")
                and low not in {"result", "profit", "pnl", "score_ft"})
    def scrub(value):
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items() if safe_key(k)}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        return value
    return scrub(row)


def candidate_state(row, source, counters):
    if row.get("match_id") is None:
        counters["missing_match_id"] += 1
        return None
    try:
        match_id = int(row["match_id"])
    except (ValueError, TypeError):
        counters["invalid_match_id"] += 1
        return None
    kickoff = as_utc(row.get("kickoff"))
    if kickoff is None:
        counters["missing_kickoff"] += 1
        return None

    # A candidate must have a real pre-match issuance/decision timestamp.
    issued = [as_utc(row.get(k)) for k in ("candidate_created_at", "decision_asof",
               "scoring_time", "source_candidate_created_at", "portfolio_observed_at")]
    issued = [t for t in issued if t is not None]
    if not issued:
        counters["missing_issuance_time"] += 1
        return None
    evidence_times = [as_utc(row.get(k)) for k in TIMESTAMP_FIELDS]
    evidence_times = [t for t in evidence_times if t is not None]
    effective_at = max(issued + evidence_times)
    if effective_at >= kickoff:
        counters["post_kickoff_candidate_or_source"] += 1
        return None
    status = str(row.get("status") or "").strip().lower()
    if status in INVALID_STATUS:
        counters["invalid_candidate_status"] += 1
        return None

    # Record each prospectively captured forecast version; don't collapse
    # separate T24/T6/T1 observations, or silently count them as matches.
    payload = safe_payload(row)
    return {
        "match_id": match_id,
        "kickoff": kickoff.isoformat(),
        "source": source,
        "role": ledger_role(source),
        "effective_at": effective_at.isoformat(),
        "snapshot_id": row.get("snapshot_id", row.get("prediction_snapshot_id")),
        "experiment": row.get("experiment"),
        "candidate": payload,
    }


def final_score(row):
    status = str(row.get("settlement_status") or row.get("settlement_type")
                 or row.get("status") or "").strip().lower()
    if status in INVALID_STATUS or status in {"not_finished", "unsettled"}:
        return None
    if row.get("home_goals") is None or row.get("away_goals") is None:
        return None
    if not row.get("settled_at"):
        return None
    try:
        home, away = int(row["home_goals"]), int(row["away_goals"])
    except (ValueError, TypeError):
        return None
    if home < 0 or away < 0:
        return None
    if status and status not in {"finished", "ft", "settled", "full_time", "complete", "completed"}:
        return None
    return home, away


def _settlement_path(candidate_file):
    return candidate_file.with_name(
        candidate_file.name.replace("prospective_candidates", "prospective_settlements")
    )


def build(root=SOURCE_ROOT):
    root = Path(root)
    source_files = paths(root)
    states, results = defaultdict(list), defaultdict(list)
    sources, counts, identity_kickoffs = {}, Counter(), defaultdict(set)
    seen_observations = set()
    for candidate_path in source_files:
        source = str(candidate_path.parent.relative_to(root))
        candidate_n, accepted_n = 0, 0
        accepted_in_source = set()
        for row in read_jsonl(candidate_path):
            candidate_n += 1
            item = candidate_state(row, source, counts)
            if item is None:
                continue
            match_id = item["match_id"]
            identity_kickoffs[match_id].add(item["kickoff"])
            encoded = json.dumps(item["candidate"], sort_keys=True, ensure_ascii=False, allow_nan=False)
            signature = (match_id, source, item["effective_at"], sha256(encoded.encode()).hexdigest())
            if signature in seen_observations:
                counts["exact_duplicate_candidate"] += 1
                continue
            seen_observations.add(signature)
            states[match_id].append(item)
            accepted_in_source.add(match_id)
            accepted_n += 1
        settlement_path = _settlement_path(candidate_path)
        settlement_n = 0
        if settlement_path.is_file():
            for row in read_jsonl(settlement_path):
                settlement_n += 1
                try:
                    match_id = int(row["match_id"])
                except (ValueError, KeyError, TypeError):
                    counts["invalid_settlement_identity"] += 1
                    continue
                score = final_score(row)
                if score is None:
                    counts["unusable_settlement"] += 1
                    continue
                # An observed result must belong to a known candidate from its
                # source and match; never import unrelated outcome records.
                if match_id in accepted_in_source:
                    settled_at = as_utc(row["settled_at"])
                    if settled_at is None:
                        counts["invalid_settlement_time"] += 1
                        continue
                    results[match_id].append((source, score, settled_at))
        sources[source] = {
            "role": ledger_role(source),
            "candidate_rows": candidate_n,
            "accepted_rows": accepted_n,
            "settlement_rows": settlement_n,
            "candidate_sha256": sha_file(candidate_path),
            "settlement_sha256": sha_file(settlement_path) if settlement_path.is_file() else None,
            "candidate_file": str(candidate_path),
        }

    features, targets = [], []
    for match_id in sorted(states):
        items = states[match_id]
        kickoffs = identity_kickoffs[match_id]
        if len(kickoffs) != 1:
            counts["ambiguous_kickoff_matches"] += 1
            continue
        kickoff = next(iter(kickoffs))
        items.sort(key=lambda a: (a["effective_at"], a["source"], str(a["snapshot_id"])))
        features.append({
            "match_id": match_id, "kickoff": kickoff,
            "observations": [{key: val for key, val in item.items() if key not in ("match_id", "kickoff")}
                             for item in items],
        })
        # Settlement must have been confirmed strictly after the same scheduled kickoff.
        valid_results = [
            (source, score, settled)
            for source, score, settled in results.get(match_id, [])
            if settled > as_utc(kickoff)
        ]
        scores = {score for _, score, _ in valid_results}
        if len(scores) > 1:
            counts["conflicting_settlement_matches"] += 1
            continue
        if not scores:
            counts["no_confirmed_result_matches"] += 1
            continue
        home, away = scores.pop()
        targets.append({
            "match_id": match_id, "kickoff": kickoff,
            "home_goals": home, "away_goals": away,
            "actual_1x2": "H" if home > away else "A" if home < away else "D",
            "actual_ou25": "OVER" if home + away > 2 else "UNDER",
            "actual_btts": "YES" if home > 0 and away > 0 else "NO",
            "result_sources": sorted({source for source, _, _ in valid_results}),
            "result_available_at": min(t for _, _, t in valid_results).isoformat(),
        })
    report = {
        "version": VERSION, "sources": sources, "source_count": len(sources),
        "prospective_observations": sum(len(f["observations"]) for f in features),
        "unique_matches": len(features), "settled_matches": len(targets),
        "pending_or_unconfirmed": len(features) - len(targets),
        "coverage": {
            "sources_per_match": dict(sorted(Counter(len({o["source"] for o in f["observations"]})
                                              for f in features).items())),
            "market_specific_training_ready": "NOT_CALCULATED_UNTIL_SCHEMA_ADAPTERS",
        },
        "integrity": dict(sorted(counts.items())),
        "policy": {
            "no_new_api_calls": True, "no_db_access": True,
            "prospective_ledgers_only": True, "source_freezes_verified": False,
            "targets_physically_separate": True,
            "routers_are_context_not_independent_experts": True,
            "train_valid_test_not_assigned": True,
        },
    }
    return features, targets, report


def run(root=SOURCE_ROOT, output=OUTPUT_ROOT):
    features, targets, report = build(root)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    feature_path = output / "prematch_states.jsonl.gz"
    target_path = output / "targets.jsonl.gz"
    write_jsonl(feature_path, features)
    write_jsonl(target_path, targets)
    report["artifacts"] = {
        feature_path.name: sha_file(feature_path),
        target_path.name: sha_file(target_path),
    }
    temp = output / "manifest.json.tmp"
    temp.write_text(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    os.replace(temp, output / "manifest.json")
    return report
