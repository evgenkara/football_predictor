#!/usr/bin/env python3
"""P16: offline-only audit of P15 receipts. No HTTP, no Django, no DB writes.
Run from Magicscore repository root:
    python scripts/provider_audits/lfa_p16_receipt_integrity.py
"""
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

CORE = {"shots", "shots_on_target", "corners", "possession"}
ALIASES = {
    "shots": "shots", "total_shots": "shots",
    "shots_on_target": "shots_on_target", "shots_on_goal": "shots_on_target",
    "corners": "corners", "corner_kicks": "corners",
    "possession": "possession", "ball_possession": "possession",
    "expected_goals": "expected_goals", "xg": "expected_goals",
}

def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))

def digest(obj):
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()

def keyname(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")

def number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace("%", "").replace(",", ".")
        if not value or value in ("-", "N/A", "null"):
            return None
    try:
        n = float(value)
    except (ValueError, TypeError):
        return None
    return n if -1e12 < n < 1e12 else None

def parse_date(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None

def main():
    roots = sorted(Path("artifacts/provider_audits").glob("lfa_p0_*"))
    if not roots:
        raise SystemExit("No LFA P0 directory")
    root = roots[-1]
    shadow = root / "p15_shadow_v1"
    manifest = json_file(shadow / "manifest.json")
    targets = manifest["targets"]
    if digest(targets) != manifest["cohort_sha256"]:
        raise SystemExit("FROZEN MANIFEST HASH MISMATCH; STOP")
    totals = Counter()
    buckets = defaultdict(Counter)
    labels, xg_like, recognized = Counter(), Counter(), Counter()
    shapes, header_shapes, statuses = Counter(), Counter(), Counter()
    unknown_numeric = Counter()
    findings = []

    for row in targets:
        mid = str(row["external_id"])
        src = next((fp for fp in (
            shadow / "details" / f"{mid}.json",
            root / "p14_time_details" / f"{mid}.json",
            root / "p5_details" / f"{mid}.json",
        ) if fp.is_file()), None)
        if src is None:
            totals["NO_RECEIPT"] += 1
            continue
        rec = json_file(src)
        obj = rec.get("response") or rec
        if "response_sha256" in rec:
            if digest(obj) != rec["response_sha256"]:
                raise SystemExit(f"RECEIPT CHECKSUM MISMATCH: {mid}; STOP")
            totals["CHECKSUM_OK"] += 1
        data = obj.get("data") if isinstance(obj, dict) else None
        if not isinstance(data, dict):
            totals["BAD_DATA"] += 1
            continue
        if str(data.get("match_id") or "") != mid:
            totals["ID_MISMATCH"] += 1
            continue
        actual, expected = parse_date(data.get("match_date")), parse_date(row["canonical_utc"])
        delta = (actual - expected).total_seconds()/60 if actual and expected else None
        if delta is None or abs(delta) > 15:
            totals["TIME_CONFLICT_OR_UNAVAILABLE"] += 1
            continue
        if data.get("stale") is True:
            totals["STALE"] += 1
            continue
        stats = data.get("stats")
        shapes[type(stats).__name__] += 1
        header = data.get("header")
        header_shapes[",".join(sorted(map(str, header.keys()))) if isinstance(header, dict) else type(header).__name__] += 1
        rows = stats if isinstance(stats, list) else []
        paired = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            original = str(item.get("label") or item.get("type") or "<MISSING_LABEL>")
            norm = keyname(original)
            labels[original] += 1
            mapped = ALIASES.get(norm)
            if re.search(r"expected.?goal|\bxg\b|xgoal", original, flags=re.I):
                xg_like[original] += 1
            home, away = number(item.get("home")), number(item.get("away"))
            if mapped and home is not None and away is not None:
                recognized[mapped] += 1
                paired[mapped] = (home, away)
            elif home is not None and away is not None:
                unknown_numeric[original] += 1
        tier = row["research_bucket"]
        buckets[tier]["n"] += 1
        totals["ALIGNED"] += 1
        if CORE.issubset(paired):
            buckets[tier]["core_four"] += 1
            totals["CORE_FOUR"] += 1
        if "expected_goals" in paired:
            buckets[tier]["xg"] += 1
            totals["XG_PAIR"] += 1
        raw = row.get("api_raw") or {}
        norm = row.get("api_normalized") or {}
        if CORE.issubset(paired) and not raw.get("core_four"):
            totals["POTENTIAL_RAW_CORE_GAIN"] += 1
            if not norm.get("core_four"):
                totals["POTENTIAL_NORMALIZED_CORE_GAIN"] += 1
            else:
                totals["API_NORMALIZED_ALREADY_COMPLETE"] += 1
        statuses[(row.get("api_raw_status") or "UNKNOWN")] += 1
        findings.append({
            "mid": mid, "canonical": row["canonical_id"], "bucket": tier,
            "core": len(CORE.intersection(paired)), "xg": "expected_goals" in paired,
            "stat_items": len(rows), "offset_min": delta,
            "api_raw_status": row.get("api_raw_status"),
            "api_norm_core": norm.get("core_four"),
            "api_raw_fetch": row.get("api_raw_fetched_at"),
            "lfa_fetch": rec.get("fetched_at_utc"),
            "lfa_home": row.get("lfa_home"), "lfa_away": row.get("lfa_away"),
            "canonical_home": row.get("canonical_home"), "canonical_away": row.get("canonical_away"),
        })

    print("LFA P16 — OFFLINE RECEIPT INTEGRITY / NO HTTP / NO DB WRITES")
    print("FROZEN_COHORT", len(targets), "COHORT_HASH", manifest["cohort_sha256"])
    print("TOTALS", dict(totals))
    print("BUCKETS", {k: dict(v) for k,v in sorted(buckets.items())})
    print("RAW_STAT_SHAPES", dict(shapes))
    print("RAW_STATUS", dict(statuses))
    print("HEADER_KEYSETS", dict(header_shapes))
    print("ALL_STAT_LABELS", dict(labels.most_common()))
    print("RECOGNIZED_PAIRED", dict(recognized))
    print("XG_LIKE_LABELS", dict(xg_like))
    print("UNMAPPED_NUMERIC_LABELS", dict(unknown_numeric.most_common(30)))
    print("PER_MATCH:")
    for item in findings:
        print(" ", item)
    print("RESEARCH_ONLY; NO SAFE LINK PROMOTION")

if __name__ == "__main__":
    main()
