"""Magicscore Express Router v1.1: immutable prospective, non-product shadow.

Reads Pairwise v2 frozen candidates + causal T24 candidate matrix; does not
change v1, provider collectors, production DB, or customer picks.
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import math
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

EXPERIMENT = "express_router_v1_1"
PARENT_EXPERIMENT = "unified_market_pairwise_v2"
PARENT_SHA = "7ca9297340a55e14bec880f3e55dd34f331012c4ce09614bc1f59f59d70977e5"
V1_SHA = "b042f843345a0dd2909abdd1195bf290abeb66e7da50d3c701dd1b48a9cf9afb"
PARENT_DIR = Path("artifacts/model_arena/unified_market_pairwise_v2")
PARENT_FREEZE = PARENT_DIR / "prospective_freeze.json"
PARENT_CANDIDATES = PARENT_DIR / "prospective_candidates.jsonl"
PARENT_SETTLEMENTS = PARENT_DIR / "prospective_settlements.jsonl"
MATRIX = Path("artifacts/model_arena/candidate_matrix_v1/candidate_matrix.jsonl.gz")
V1_FREEZE = Path("artifacts/model_arena/express_router_v1/prospective_freeze.json")
ARTIFACTS = Path("artifacts/model_arena/express_router_v1_1")
FREEZE = ARTIFACTS / "prospective_freeze.json"
FREEZE_DIGEST = ARTIFACTS / "prospective_freeze.sha256"
LEGS = ARTIFACTS / "prospective_leg_evaluations.jsonl"
EXPRESSES = ARTIFACTS / "prospective_expresses.jsonl"
SETTLEMENTS = ARTIFACTS / "prospective_settlements.jsonl"
REPORT_JSON = ARTIFACTS / "prospective_report.json"
REPORT_TXT = ARTIFACTS / "prospective_report.txt"
LOCK = ARTIFACTS / ".prospective.lock"
KYIV = ZoneInfo("Europe/Kyiv")
LEG_MIN = 1.30
LEG_MAX = 1.50
EXPRESS_MIN = 2.00
STRATEGY_2 = "PAIRWISE_2LEG"
STRATEGY_3 = "PAIRWISE_3LEG"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_dt(v):
    if v is None or v == "":
        return None
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if d.tzinfo is None or d.utcoffset() is None:
        raise ValueError(f"naive datetime forbidden: {v}")
    return d.astimezone(timezone.utc)


def utc_now():
    return datetime.now(timezone.utc)


def jsonl(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def append_jsonl(path, rows):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(value, f, indent=2, sort_keys=True, ensure_ascii=False,
                      allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def verify_parents():
    for path, expected in ((PARENT_FREEZE, PARENT_SHA),
                           (V1_FREEZE, V1_SHA)):
        if not path.is_file():
            raise RuntimeError(f"required original freeze missing: {path}")
        if sha256(path) != expected:
            raise RuntimeError(f"original freeze digest mismatch: {path}")


def freeze():
    """One-time creation. Never auto-run from the collector."""
    verify_parents()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if FREEZE.exists():
            raise RuntimeError(f"v1.1 freeze already exists (do not overwrite): {FREEZE}")
        payload = {
            "schema_version": 1, "experiment": EXPERIMENT,
            "status": "PROSPECTIVE_ONLY", "product_use": False,
            "auto_promotion": False, "threshold_tuning": False,
            "frozen_at": utc_now().isoformat(), "timezone": "Europe/Kyiv",
            "parent_selector": PARENT_EXPERIMENT,
            "parent_freeze_sha256": PARENT_SHA,
            "control_v1_freeze_sha256": V1_SHA,
            "leg_rule": {"markets": ["1X2"], "sides": ["H", "A"],
                         "odds_min_inclusive": LEG_MIN,
                         "odds_max_inclusive": LEG_MAX},
            "express_rule": {"min_combined_odds_inclusive": EXPRESS_MIN,
                             "leg_counts": [2, 3],
                             "max_daily_expresses": None,
                             "reuse_match_within_day_portfolio": False,
                             "selection": "DETERMINISTIC_GREEDY_DISJOINT_PAIR_FIRST"},
            "price_basis": "PARENT_T24_MATRIX_MEDIAN_REFERENCE_NOT_EXECUTABLE_QUOTE",
            "score_basis": "NO_CALIBRATED_PROBABILITY_OR_EDGE_IN_VERIFIED_SOURCE",
            "settlement_rule": "VOID_LEG_MULTIPLIER_1_STANDARD_SIMULATION",
            "scientific_guard": [
                "Freeze first; never backfill pre-freeze parent decisions.",
                "Record observations and commit combinations before kickoff.",
                "Do not infer independent parlay probabilities from odds.",
                "No claims of SAFE/VALUE model scoring without verified p and edge.",
                "Never show research shadow as product recommendations.",
            ],
        }
        # 'x' avoids accidental overwrite even in races.
        with FREEZE.open("x", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        # Separate checksum protects the freeze before any candidate is written.
        with FREEZE_DIGEST.open("x", encoding="ascii") as f:
            f.write(sha256(FREEZE) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return payload


def load_freeze():
    verify_parents()
    if not FREEZE.is_file():
        raise RuntimeError("No v1.1 freeze: run freeze_magicscore_express_router_v11")
    digest = sha256(FREEZE)
    if not FREEZE_DIGEST.is_file() or FREEZE_DIGEST.read_text(encoding="ascii").strip() != digest:
        raise RuntimeError("v1.1 freeze checksum missing or mismatched")
    raw = json.loads(FREEZE.read_text(encoding="utf-8"))
    if (raw.get("experiment") != EXPERIMENT or
        raw.get("status") != "PROSPECTIVE_ONLY" or
        raw.get("product_use") is not False or
        raw.get("auto_promotion") is not False or
        raw.get("threshold_tuning") is not False or
        raw.get("parent_freeze_sha256") != PARENT_SHA or
        raw.get("control_v1_freeze_sha256") != V1_SHA or
        raw.get("leg_rule") != {"markets": ["1X2"], "sides": ["H", "A"],
                                  "odds_min_inclusive": LEG_MIN,
                                  "odds_max_inclusive": LEG_MAX} or
        raw.get("express_rule", {}).get("min_combined_odds_inclusive") != EXPRESS_MIN or
        raw.get("express_rule", {}).get("leg_counts") != [2, 3] or
        raw.get("express_rule", {}).get("reuse_match_within_day_portfolio") is not False or
        raw.get("express_rule", {}).get("max_daily_expresses", "unexpected") is not None):
        raise RuntimeError("v1.1 frozen policy drift: stop collector")
    parse_dt(raw["frozen_at"])
    return raw, digest


def matrix_for(match_ids):
    """Stream gz; retain only requested rows to limit RAM use."""
    if not match_ids:
        return {}
    if not MATRIX.is_file():
        raise RuntimeError(f"candidate matrix missing: {MATRIX}")
    selected = {}
    with gzip.open(MATRIX, "rt", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            match_id = int(row["match_id"])
            if match_id not in match_ids:
                continue
            if match_id in selected:
                raise RuntimeError(f"duplicate matrix row for match={match_id}")
            selected[match_id] = row
    return selected


def evaluate(parent, matrix_row, freeze_at, now, freeze_sha):
    """Evaluate one parent decision without revisiting its decision later."""
    mid = int(parent["match_id"])
    if parent.get("freeze_sha256") != PARENT_SHA:
        raise RuntimeError(f"Pairwise candidate freeze mismatch match={mid}")
    decision = parse_dt(parent.get("decision_asof"))
    kickoff = parse_dt(parent.get("kickoff"))
    if decision is None or kickoff is None:
        return None, "MISSING_TEMPORAL"
    if decision <= freeze_at:
        return None, "BEFORE_FREEZE"
    if kickoff <= now or decision >= kickoff or decision > now:
        return None, "NON_CAUSAL_OR_EXPIRED"
    date = kickoff.astimezone(KYIV).date().isoformat()
    market = str(parent.get("selected_market", ""))
    side = str(parent.get("selected_outcome", ""))
    odds = None
    eligible = False
    if market != "1X2":
        reason = "REJECT_MARKET"
    elif side not in ("H", "A"):
        reason = "REJECT_SIDE"
    elif matrix_row is None:
        reason = "REJECT_MISSING_MATRIX"
    else:
        goal_asof = parse_dt(matrix_row.get("feature_asof"))
        x1_asof = parse_dt(matrix_row.get("x1_t24_captured_at"))
        if (goal_asof is None or x1_asof is None or
            goal_asof != parse_dt(parent.get("goal_state_asof")) or
            x1_asof != parse_dt(parent.get("x1_state_asof")) or
            goal_asof > decision or x1_asof > decision):
            reason = "REJECT_STATE_MISMATCH_OR_LOOKAHEAD"
        elif matrix_row.get("x1_available") is not True:
            reason = "REJECT_PRICE_UNAVAILABLE"
        elif matrix_row.get("x1_market_predicted_outcome") != side:
            reason = "REJECT_PRICE_OUTCOME_MISMATCH"
        else:
            raw_odds = matrix_row.get("x1_market_median_odds_home" if side == "H"
                                      else "x1_market_median_odds_away")
            try:
                odds = float(raw_odds)
            except (TypeError, ValueError):
                odds = None
            if odds is None or not math.isfinite(odds) or odds <= 1:
                reason = "REJECT_INVALID_PRICE"
                odds = None
            elif LEG_MIN <= odds <= LEG_MAX:
                reason = "ELIGIBLE"
                eligible = True
            else:
                reason = "REJECT_ODDS"
    return {
        "schema_version": 1, "experiment": EXPERIMENT,
        "freeze_sha256": freeze_sha,
        "parent_selector": PARENT_EXPERIMENT,
        "parent_selector_freeze_sha256": PARENT_SHA,
        "match_id": mid, "kickoff": kickoff.isoformat(),
        "kyiv_date": date, "decision_asof": decision.isoformat(),
        "selected_market": market, "selected_outcome": side,
        "selected_odds": odds, "eligible": eligible, "reason": reason,
        "observed_at": now.isoformat(), "price_type": "T24_MATRIX_MEDIAN",
    }, reason


def make_portfolio(eligible, previous, now, freeze_sha):
    """Greedy disjoint pair-first builder, unlimited by arbitrary daily cap.

    Pairing extreme prices can produce more feasible pairs under a product
    threshold. Remaining legs form triples. No scoring model is implied.
    """
    by_day = defaultdict(list)
    used = defaultdict(set)
    for expr in previous:
        if expr.get("freeze_sha256") != freeze_sha:
            raise RuntimeError("v1.1 express freeze mismatch")
        day = expr["kyiv_date"]
        for leg in expr["legs"]:
            mid = int(leg["match_id"])
            if mid in used[day]:
                raise RuntimeError(f"existing portfolio reuses fixture day={day} mid={mid}")
            used[day].add(mid)
    for leg in eligible:
        if not leg.get("eligible") or leg.get("freeze_sha256") != freeze_sha:
            continue
        day, mid = leg["kyiv_date"], int(leg["match_id"])
        if mid not in used[day] and parse_dt(leg["kickoff"]) > now:
            by_day[day].append(leg)
    selected = []
    for day, candidates in sorted(by_day.items()):
        if len({int(x["match_id"]) for x in candidates}) != len(candidates):
            raise RuntimeError(f"duplicated eligible fixture for Kyiv date {day}")
        # Cheapest price first; high odds used to support lower odds.
        candidates.sort(key=lambda x: (float(x["selected_odds"]),
                                       parse_dt(x["kickoff"]), int(x["match_id"])))
        pairs = []
        left, right = 0, len(candidates) - 1
        while left < right:
            cheap, expensive = candidates[left], candidates[right]
            if float(cheap["selected_odds"]) * float(expensive["selected_odds"]) + 1e-12 < EXPRESS_MIN:
                # Even the largest available price cannot qualify this leg for a 2-leg.
                left += 1
            else:
                pairs.append((cheap, expensive))
                left += 1
                right -= 1
        taken = {int(x["match_id"]) for pair in pairs for x in pair}
        leftover = [x for x in candidates if int(x["match_id"]) not in taken]
        leftover.sort(key=lambda x: (parse_dt(x["kickoff"]), int(x["match_id"])))
        groups = [(STRATEGY_2, pair) for pair in pairs]
        groups += [(STRATEGY_3, tuple(leftover[i:i+3]))
                   for i in range(0, len(leftover) - 2, 3)]
        for strategy, combo in groups:
            # Composition and selection are persisted only before every kickoff.
            if any(parse_dt(leg["kickoff"]) <= now for leg in combo):
                raise RuntimeError("causality violation in portfolio")
            combined = math.prod(float(x["selected_odds"]) for x in combo)
            if combined + 1e-12 < EXPRESS_MIN:
                continue
            mids = sorted(int(leg["match_id"]) for leg in combo)
            fingerprint = f"{freeze_sha}|{day}|{strategy}|{','.join(map(str,mids))}"
            eid = hashlib.sha256(fingerprint.encode()).hexdigest()[:24]
            ordered = sorted(combo, key=lambda x: (parse_dt(x["kickoff"]), int(x["match_id"])))
            selected.append({
                "schema_version": 1, "experiment": EXPERIMENT,
                "freeze_sha256": freeze_sha, "express_id": eid,
                "strategy": strategy, "kyiv_date": day, "leg_count": len(combo),
                "combined_odds": combined, "built_at": now.isoformat(),
                "selection_policy": "DETERMINISTIC_GREEDY_DISJOINT_PAIR_FIRST",
                "probability_score": None, "estimated_ev": None,
                "price_type": "T24_MATRIX_MEDIAN_NOT_EXECUTABLE",
                "legs": [{"match_id": int(x["match_id"]), "kickoff": x["kickoff"],
                          "decision_asof": x["decision_asof"],
                          "selected_market": x["selected_market"],
                          "selected_outcome": x["selected_outcome"],
                          "odds": float(x["selected_odds"])} for x in ordered],
            })
    return sorted(selected, key=lambda x: (x["kyiv_date"], x["strategy"], x["express_id"]))


def collect(now=None, dry_run=False):
    raw, digest = load_freeze()
    now = parse_dt(now) if now is not None else utc_now()
    since = parse_dt(raw["frozen_at"])
    if now <= since:
        raise RuntimeError("collector clock must be after frozen_at")
    if not PARENT_CANDIDATES.is_file():
        raise RuntimeError(f"parent candidates missing: {PARENT_CANDIDATES}")
    parents = jsonl(PARENT_CANDIDATES)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        existing_legs = jsonl(LEGS)
        existing_expresses = jsonl(EXPRESSES)
        ids = set()
        for x in existing_legs:
            mid = int(x["match_id"])
            if mid in ids or x.get("freeze_sha256") != digest:
                raise RuntimeError("duplicate or foreign v1.1 leg state")
            ids.add(mid)
        incoming = {}
        reasons = Counter()
        for p in parents:
            mid = int(p["match_id"])
            if mid in ids:
                continue
            if mid in incoming:
                raise RuntimeError(f"duplicate parent match_id={mid}")
            if p.get("freeze_sha256") != PARENT_SHA:
                raise RuntimeError(f"parent candidate freeze mismatch for {mid}")
            d = parse_dt(p.get("decision_asof"))
            k = parse_dt(p.get("kickoff"))
            if d is None or k is None:
                reasons["MISSING_TEMPORAL"] += 1
                continue
            if d <= since:
                reasons["BEFORE_FREEZE"] += 1
                continue
            if d > now or k <= now or d >= k:
                reasons["NON_CAUSAL_OR_EXPIRED"] += 1
                continue
            incoming[mid] = p
        required = {mid for mid, p in incoming.items()
                    if p.get("selected_market") == "1X2" and
                    p.get("selected_outcome") in ("H", "A")}
        matrix = matrix_for(required) if required else {}
        new_legs = []
        for mid, parent in sorted(incoming.items()):
            row, reason = evaluate(parent, matrix.get(mid), since, now, digest)
            reasons[reason] += 1
            # Missing matrix is a transient upstream condition, not a stable
            # decision. Retry until kickoff rather than sealing a false reject.
            if row is not None and reason != "REJECT_MISSING_MATRIX":
                new_legs.append(row)
        eligible = [r for r in existing_legs + new_legs if r["eligible"]]
        new_expresses = make_portfolio(eligible, existing_expresses, now, digest)
        if not dry_run:
            append_jsonl(LEGS, new_legs)
            append_jsonl(EXPRESSES, new_expresses)
    return {"parent_candidates": len(parents),
            "new_leg_evaluations": len(new_legs),
            "eligible_new": sum(x["eligible"] for x in new_legs),
            "new_expresses": len(new_expresses),
            "new_2leg": sum(x["leg_count"] == 2 for x in new_expresses),
            "new_3leg": sum(x["leg_count"] == 3 for x in new_expresses),
            "dry_run": dry_run, "reasons": dict(reasons)}


def normalize_hit(value):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    raise RuntimeError(f"invalid hit_selected: {value!r}")


def settle(now=None, dry_run=False):
    _, digest = load_freeze()
    now = parse_dt(now) if now is not None else utc_now()
    if not PARENT_SETTLEMENTS.is_file():
        raise RuntimeError(f"parent settlement source missing: {PARENT_SETTLEMENTS}")
    parent = {}
    for r in jsonl(PARENT_SETTLEMENTS):
        mid = int(r["match_id"])
        if mid in parent:
            raise RuntimeError(f"duplicate parent settlement match_id={mid}")
        parent[mid] = r
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        expresses = jsonl(EXPRESSES)
        existing = jsonl(SETTLEMENTS)
        ids = set()
        for r in existing:
            eid = r["express_id"]
            if eid in ids or r.get("freeze_sha256") != digest:
                raise RuntimeError("duplicate or foreign v1.1 settlement")
            ids.add(eid)
        new = []
        pending = 0
        for expr in expresses:
            if expr.get("freeze_sha256") != digest:
                raise RuntimeError("foreign v1.1 express")
            eid = expr["express_id"]
            if eid in ids:
                continue
            outcomes = []
            effective = 1.0
            loss = False
            for leg in expr["legs"]:
                mid = int(leg["match_id"])
                row = parent.get(mid)
                if row is None or row.get("settlement_type") not in ("FINISHED", "VOID"):
                    break
                typ = row["settlement_type"]
                hit = normalize_hit(row.get("hit_selected")) if typ == "FINISHED" else None
                if typ == "FINISHED":
                    if not hit:
                        loss = True
                    effective *= float(leg["odds"])
                outcomes.append({"match_id": mid, "settlement_type": typ, "hit": hit})
            if len(outcomes) != len(expr["legs"]):
                pending += 1
                continue
            all_void = all(x["settlement_type"] == "VOID" for x in outcomes)
            if all_void:
                typ, profit, won = "REFUNDED", 0.0, None
            elif loss:
                typ, profit, won = "FINISHED", -1.0, False
            else:
                typ, profit, won = "FINISHED", effective - 1.0, True
            new.append({
                "schema_version": 1, "experiment": EXPERIMENT,
                "freeze_sha256": digest, "express_id": eid,
                "strategy": expr["strategy"], "kyiv_date": expr["kyiv_date"],
                "settlement_type": typ, "combined_odds": expr["combined_odds"],
                "effective_odds": effective, "hit": won,
                "profit": profit, "legs": outcomes,
                "settled_at": now.isoformat(),
            })
            ids.add(eid)
        if not dry_run:
            append_jsonl(SETTLEMENTS, new)
    return {"expresses": len(expresses), "already_settled": len(existing),
            "new_settlements": len(new), "pending": pending,
            "wins": sum(x["hit"] is True for x in new),
            "losses": sum(x["hit"] is False for x in new),
            "refunded": sum(x["settlement_type"] == "REFUNDED" for x in new),
            "dry_run": dry_run}


def performance(rows):
    n = len(rows)
    profit = sum(float(x["profit"]) for x in rows)
    finished = [x for x in rows if x["settlement_type"] == "FINISHED"]
    won = sum(x["hit"] is True for x in finished)
    return {"n_resolved": n, "n_finished": len(finished),
            "n_refunded": n - len(finished), "wins": won,
            "hit_rate_ex_refunds": won / len(finished) if finished else None,
            "total_profit_1u_stake": profit,
            "roi_per_resolved_1u_stake": profit / n if n else None,
            "avg_original_odds": (sum(float(x["combined_odds"]) for x in rows) / n
                                  if n else None)}


def report():
    _, digest = load_freeze()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        legs, expresses, settled = jsonl(LEGS), jsonl(EXPRESSES), jsonl(SETTLEMENTS)
        valid = {x["express_id"] for x in expresses}
        if len(valid) != len(expresses) or any(x["express_id"] not in valid for x in settled):
            raise RuntimeError("express IDs duplicated / orphan settlements")
        if any(x.get("freeze_sha256") != digest for x in legs + expresses + settled):
            raise RuntimeError("report encountered foreign freeze")
        by_date = defaultdict(list)
        for row in settled:
            by_date[row["kyiv_date"]].append(row)
        metrics = performance(settled)
        strategies = {k: performance([x for x in settled if x["strategy"] == k])
                      for k in (STRATEGY_2, STRATEGY_3)}
        daily = {d: {"n": len(rows), "profit": sum(r["profit"] for r in rows),
                     "roi": sum(r["profit"] for r in rows) / len(rows)}
                 for d, rows in sorted(by_date.items())}
        v1_path = Path("artifacts/model_arena/express_router_v1/prospective_report.json")
        v1 = None
        if v1_path.exists():
            p = json.loads(v1_path.read_text(encoding="utf-8"))
            v1 = {"expresses": p.get("expresses"), "strategies": p.get("strategies"),
                  "note": "DIFFERENT PROSPECTIVE COHORTS; NOT CAUSAL ROI COMPARISON"}
        payload = {"schema_version": 1, "experiment": EXPERIMENT,
                   "freeze_sha256": digest,
                   "leg_evaluations": len(legs),
                   "eligible_legs": sum(x["eligible"] for x in legs),
                   "expresses": len(expresses), "resolved": len(settled),
                   "pending": len(expresses) - len(settled),
                   "distinct_kyiv_dates_with_resolutions": len(daily),
                   "performance": metrics, "strategies": strategies,
                   "daily": daily, "control_v1_descriptive_only": v1,
                   "contract": "PROSPECTIVE_ONLY / REFERENCE_PRICES / NO PRODUCT_USE / NO AUTO_PROMOTION"}
        lines = ["MAGICSCORE EXPRESS ROUTER v1.1 — PROSPECTIVE SHADOW", "=" * 74,
                 f"Leg evaluations: {len(legs)}, eligible: {payload['eligible_legs']}",
                 f"Expresses: {len(expresses)}, resolved: {len(settled)}, pending: {payload['pending']}",
                 f"Independent Kyiv dates with resolutions: {len(daily)}",
                 f"Profit: {metrics['total_profit_1u_stake']:+.3f} units",
                 f"ROI/resolved: {metrics['roi_per_resolved_1u_stake']}",
                 f"Hit rate (ex refunds): {metrics['hit_rate_ex_refunds']}", ""]
        for strategy, m in strategies.items():
            lines.append(f"{strategy}: {m}")
        lines += ["", "All prices are T24 reference medians, not executable bookmaker quotes.",
                  "Parlays on one day are correlated even when fixtures do not repeat.",
                  "SAFE/VALUE scoring pending verified calibrated probabilities and edge.",
                  "PROSPECTIVE ONLY / NO PRODUCT USE / NO AUTO PROMOTION"]
        message = "\n".join(lines) + "\n"
        atomic_json(REPORT_JSON, payload)
        tmp = REPORT_TXT.with_suffix(".txt.tmp")
        tmp.write_text(message, encoding="utf-8")
        os.replace(tmp, REPORT_TXT)
    return payload, message
