"""Append-only prospective M13U BTTS observations and frozen daily policies."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from django.core.management.base import CommandError

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot
from .btts_m13 import U_FEATURES, OffsetBTTSModel, btts_poisson, btts_result, no_vig
from .interfaces import ArenaTarget
from .market_universe_audit import normalize_snapshot, snapshot_valid
from .models.context_features import ContextFeatureState
from .models.poisson_context import predict_lambdas
from .post_holdout import build_post_holdout_targets
from .prospective_v2 import sha256


EXPERIMENT = "m13u_btts_shadow_v1"
ROOT = Path("artifacts/model_arena/btts_m13_v1")
TZ = ZoneInfo("Europe/Kyiv")
TOP_K = (1, 3, 5, 10, 20)
FLOORS = (.50, .55, .60, .65, .70, .75)
EV_FLOORS = (.00, .02, .05, .10)
POLICIES = tuple([f"M13U_TOP{k}" for k in TOP_K] + [f"M13U_P{int(p*100)}" for p in FLOORS]
                 + [f"M13U_EV{int(p*100):02d}" for p in EV_FLOORS])
CANDIDATES = "prospective_candidates.jsonl"
SETTLEMENTS = "prospective_settlements.jsonl"
SELECTIONS = "prospective_daily_selections.jsonl"
DAYS = "prospective_finalized_days.jsonl"
LIVE = "current_day_status.json"


def aware(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if value.tzinfo is None:
        raise ValueError("Naive timestamp")
    return value


def local_date(value):
    return aware(value).astimezone(TZ).date().isoformat()


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def append_jsonl(path, rows):
    rows = list(rows)
    if not rows:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n")


def load_freeze(root=ROOT):
    root = Path(root)
    path, sidecar = root / "prospective_freeze.json", root / "prospective_freeze.sha256"
    if not path.is_file() or not sidecar.is_file():
        raise CommandError("M13U prospective freeze missing")
    digest = sha256(path)
    if sidecar.read_text().split()[0] != digest:
        raise CommandError("M13U prospective freeze hash mismatch")
    freeze = json.loads(path.read_text())
    if (freeze.get("experiment") != EXPERIMENT or freeze.get("market") != "BTTS"
            or freeze.get("model_scope") != "M13U only; M13R excluded"
            or freeze.get("candidate_odds") != {"PRIMARY": {"min_inclusive": 1.4, "max_exclusive": 2.5},
                                                 "SHADOW": {"min_inclusive": 2.5, "max_inclusive": 3.0}}
            or freeze.get("probability_floors") != list(FLOORS)
            or freeze.get("ev_floors") != list(EV_FLOORS)
            or freeze.get("daily_top_k") != list(TOP_K)
            or freeze.get("scorer_checkpoints") != [50,100,250,500,1000,2000]
            or freeze.get("policy_checkpoints") != [50,100,250,500,1000]
            or freeze.get("timezone") != "Europe/Kyiv"
            or any(freeze.get(key) is not True for key in
                   ("no_model_changes", "no_threshold_changes", "no_historical_backfill"))):
        raise CommandError("M13U frozen policy mismatch")
    aware(freeze["frozen_at"])
    expected = {"m13u_model": root/"m13u_model.joblib", "m13_manifest": root/"manifest.json",
                "m2b_model": Path("artifacts/model_arena/v1/models/m2b_poisson_context/models.joblib")}
    audit = freeze["market_audit"]
    expected.update({"inventory": Path("artifacts/model_arena/market_universe_audit_v1/normalized_market_inventory.jsonl.gz"),
                     "normalizer": Path("predictions/services/model_arena/market_universe_audit.py")})
    for name, actual in expected.items():
        ref = audit if name in ("inventory", "normalizer") else freeze[name]
        path_key = name+"_path" if name in ("inventory", "normalizer") else "path"
        hash_key = name+"_sha256" if name in ("inventory", "normalizer") else "sha256"
        if Path(ref[path_key]).resolve() != actual.resolve() or sha256(actual) != ref[hash_key]:
            raise CommandError(f"M13U pinned asset hash/path mismatch: {name}")
    manifest = json.loads((root/"manifest.json").read_text())
    if (manifest["artifacts_sha256"]["m13u_model.joblib"] != freeze["m13u_model"]["sha256"]
            or manifest["m2b_artifact"]["sha256"] != freeze["m2b_model"]["sha256"]
            or manifest["source_inventory_sha256"] != audit["inventory_sha256"]):
        raise CommandError("M13U research manifest differs from prospective freeze")
    return freeze, digest


def load_models(root=ROOT):
    freeze, digest = load_freeze(root)
    m13 = joblib.load(freeze["m13u_model"]["path"])
    if not isinstance(m13, OffsetBTTSModel) or m13.feature_names != U_FEATURES or m13.market_eps != 1e-6 or m13.l2_lambda != 1.0:
        raise CommandError("Frozen M13U estimator schema mismatch")
    m2b = joblib.load(freeze["m2b_model"]["path"])
    return freeze, digest, m13, m2b


def candidate_key(row):
    return int(row["match_id"]), row["outcome"]


def checked_candidates(rows, digest, freeze_time=None):
    seen = set()
    for row in rows:
        key = candidate_key(row)
        if key in seen or row.get("m13_freeze_sha256") != digest:
            raise CommandError("Duplicate or wrong-freeze BTTS candidate")
        seen.add(key)
        if freeze_time is not None and aware(row["frozen_at"]) != aware(freeze_time):
            raise CommandError("BTTS candidate freeze time mismatch")
        if not (aware(row["scoring_time"]) > aware(row["frozen_at"])
                and aware(row["scoring_time"]) < aware(row["kickoff"])
                and aware(row["candidate_created_at"]) == aware(row["scoring_time"])
                and aware(row["captured_at"]) <= aware(row["scoring_time"])
                and aware(row["source_updated_at"]) <= aware(row["scoring_time"])):
            raise CommandError("BTTS candidate temporal guard failed")
        price=float(row["median_odds"])
        expected_band="PRIMARY_140_250" if 1.4<=price<2.5 else "SHADOW_250_300" if 2.5<=price<=3 else None
        if row["band"]!=expected_band:
            raise CommandError("BTTS candidate frozen odds band mismatch")
        p_yes,p_no=no_vig(row["odds_yes_median"],row["odds_no_median"])
        if abs(row["market_probability"]-(p_yes if row["outcome"]=="YES" else p_no))>1e-10:
            raise CommandError("BTTS candidate no-vig market mismatch")
        for field in ("m2b_lambda_home","m2b_lambda_away","m2b_btts_probability",
                      "m13u_probability","m13u_logit_correction","predicted_ev","hours_to_kickoff"):
            if not math.isfinite(float(row[field])):
                raise CommandError(f"Nonfinite frozen BTTS candidate {field}")
        if not (0<=row["m2b_btts_probability"]<=1 and 0<=row["m13u_probability"]<=1
                and abs(row["predicted_ev"]-(row["m13u_probability"]*price-1))<=1e-10):
            raise CommandError("BTTS candidate prediction/EV mismatch")
    return seen


def extract_future_market(snapshots, now):
    """Reuse audit normalization exactly; returns complete two-way future markets."""
    reasons = Counter()
    markets = []
    for snapshot in snapshots:
        reasons["snapshots_scanned"] += 1
        if snapshot.match.start_timestamp != snapshot.kickoff or snapshot.kickoff <= now or snapshot.match.status == "finished":
            reasons["started_or_kickoff_mismatch"] += 1
            continue
        source = dict(match_id=snapshot.match_id, kickoff=snapshot.kickoff,
                      captured_at=snapshot.captured_at, source_updated_at=snapshot.source_updated_at,
                      available=snapshot.available, raw_data=snapshot.raw_data, as_of=now)
        issue = snapshot_valid(source, now)
        if issue:
            reasons[issue] += 1
            continue
        quality = defaultdict(Counter)
        rows = [row for row in normalize_snapshot(source, quality) if row["market_family"] == "BTTS"]
        for key, count in quality["BTTS"].items():
            reasons[f"normalization_{key}"] += count
        sides = {row["outcome"]: row for row in rows if row["line"] is None}
        if set(sides) != {"YES", "NO"}:
            reasons["incomplete_two_way"] += 1
            continue
        p_yes, p_no = no_vig(sides["YES"]["median_odds"], sides["NO"]["median_odds"])
        markets.append((snapshot, sides, {"YES":p_yes,"NO":p_no}))
    return markets, dict(reasons)


def rebuild_m2b_features(matches, now):
    """Single historical pass, then build only future target feature rows."""
    state = ContextFeatureState()
    history = build_post_holdout_targets(now)
    for target in history:
        state.update(target)
    targets = [ArenaTarget(match_id=m.id, kickoff=m.start_timestamp, home_team_id=m.home_team_id,
                           away_team_id=m.away_team_id, tournament_id=m.tournament_id,
                           season_id=m.season_id, home_score=0, away_score=0)
               for m in sorted(matches, key=lambda m:(m.start_timestamp,m.id))]
    return len(history), np.asarray([state.build(target) for target in targets], dtype=float), targets


def prospective_rows(markets, existing, freeze, digest, m13, m2b, now):
    pending = [(snapshot,sides,prob) for snapshot,sides,prob in markets
               if any((snapshot.match_id,outcome) not in existing and
                      1.4 <= sides[outcome]["median_odds"] <= 3.0 for outcome in ("YES","NO"))]
    if not pending:
        return [], 0, 0
    history_n, features, targets = rebuild_m2b_features([item[0].match for item in pending], now)
    if not np.all(np.isfinite(features)):
        raise CommandError("Nonfinite M2b prospective features")
    lh, la = predict_lambdas(m2b, features)
    rows = []
    for i,(snapshot,sides,prob) in enumerate(pending):
        p_yes = float(btts_poisson(lh[i],la[i]))
        for outcome in ("YES","NO"):
            key = snapshot.match_id,outcome
            price = float(sides[outcome]["median_odds"])
            if key in existing or not 1.4 <= price <= 3.0:
                continue
            band = "PRIMARY_140_250" if price < 2.5 else "SHADOW_250_300"
            rows.append(dict(schema_version=1, experiment=EXPERIMENT,
                frozen_at=freeze["frozen_at"], candidate_created_at=now.isoformat(), scoring_time=now.isoformat(),
                match_id=snapshot.match_id, kickoff=snapshot.kickoff.isoformat(), outcome=outcome,
                band=band, median_odds=price, best_odds=float(sides[outcome]["best_odds"]),
                bookmaker_count=int(sides[outcome]["bookmaker_count"]),
                odds_yes_median=float(sides["YES"]["median_odds"]), odds_no_median=float(sides["NO"]["median_odds"]),
                market_probability=float(prob[outcome]), snapshot_id=snapshot.id,
                captured_at=snapshot.captured_at.isoformat(), source_updated_at=snapshot.source_updated_at.isoformat(),
                hours_to_kickoff=(snapshot.kickoff-now).total_seconds()/3600,
                m2b_lambda_home=float(lh[i]), m2b_lambda_away=float(la[i]),
                m2b_btts_probability=p_yes if outcome=="YES" else 1-p_yes,
                m13_freeze_sha256=digest))
    if rows:
        probabilities = m13.predict_proba(rows)
        corrections = m13.correction(rows)
        for row,p,c in zip(rows,probabilities,corrections):
            if not (math.isfinite(float(p)) and math.isfinite(float(c))):
                raise CommandError("Nonfinite M13U prospective score")
            row["m13u_probability"] = float(p)
            row["m13u_logit_correction"] = float(c)
            row["predicted_ev"] = float(p*row["median_odds"]-1)
    rows.sort(key=lambda r:(r["kickoff"],r["match_id"],0 if r["outcome"]=="YES" else 1))
    return rows, history_n, len(targets)


def best_per_match(rows, ev=False):
    grouped = defaultdict(list)
    for row in rows:
        if row["band"] == "PRIMARY_140_250":
            grouped[int(row["match_id"])].append(row)
    def rank(row):
        p, value = row["m13u_probability"],row["predicted_ev"]
        return (-value,-p,0 if row["outcome"]=="YES" else 1) if ev else (-p,-value,0 if row["outcome"]=="YES" else 1)
    return sorted((min(items,key=rank) for items in grouped.values()),key=lambda r:(r["kickoff"],r["match_id"]))


def policy_picks(day_rows, policy):
    if policy.startswith("M13U_TOP"):
        return day_rows[:int(policy.removeprefix("M13U_TOP"))]
    if policy.startswith("M13U_P"):
        floor=int(policy.removeprefix("M13U_P"))/100
        return [r for r in day_rows if r["m13u_probability"]>=floor]
    raise ValueError("EV policies require their own top-EV match decisions")


def rank_days(rows):
    reliability=best_per_match(rows)
    grouped=defaultdict(list)
    for row in reliability:
        grouped[local_date(row["kickoff"])].append(row)
    for day in grouped:
        grouped[day].sort(key=lambda r:(-r["m13u_probability"],-r["predicted_ev"],r["match_id"],0 if r["outcome"]=="YES" else 1))
    return grouped


def rank_policy_days(rows):
    reliability=rank_days(rows)
    ev_grouped=defaultdict(list)
    for row in best_per_match(rows,ev=True):
        ev_grouped[local_date(row["kickoff"])].append(row)
    for day in ev_grouped:
        ev_grouped[day].sort(key=lambda r:(-r["predicted_ev"],-r["m13u_probability"],r["match_id"],0 if r["outcome"]=="YES" else 1))
    return reliability,ev_grouped


def selected_rows(day, policy, reliability, ev_grouped, finalized_at, digest):
    source=ev_grouped.get(day,[]) if policy.startswith("M13U_EV") else reliability.get(day,[])
    picks=([r for r in source if r["predicted_ev"]>=int(policy.removeprefix("M13U_EV"))/100]
           if policy.startswith("M13U_EV") else policy_picks(source,policy))
    weakest=min((r["m13u_probability"] for r in picks),default=None)
    kind="EV_FLOOR" if policy.startswith("M13U_EV") else "TOP_K" if policy.startswith("M13U_TOP") else "PROBABILITY_FLOOR"
    return [dict(schema_version=1,experiment=EXPERIMENT,policy=policy,policy_type=kind,
                 local_date=day,local_weekday=date.fromisoformat(day).strftime("%A"),finalized_at=finalized_at,
                 rank_in_day=i+1,match_id=r["match_id"],kickoff=r["kickoff"],outcome=r["outcome"],
                 median_odds=r["median_odds"],market_probability=r["market_probability"],
                 m2b_btts_probability=r["m2b_btts_probability"],m13u_probability=r["m13u_probability"],
                 predicted_ev=r["predicted_ev"],daily_available_match_decisions=len(reliability.get(day,[])),
                 daily_weakest_selected_probability=weakest,m13_freeze_sha256=digest)
            for i,r in enumerate(picks)]


def checkpoint(n, points):
    next_point=next((point for point in points if n<point),None)
    return {"next":next_point,"progress":f"{n}/{next_point}" if next_point else "complete",
            "status":"INSUFFICIENT PROSPECTIVE SAMPLE" if n<points[0] else "DESCRIPTIVE"}


def incremental_overlap(picks, baseline_by_day):
    unique={(r["local_date"],int(r["match_id"])) for r in picks
            if int(r["match_id"]) not in baseline_by_day.get(r["local_date"],set())}
    return dict(total=len(picks), unique_incremental=len(unique),
                share=len(unique)/len(picks) if picks else None)


def finalize_days(root, rows, freeze, digest, now):
    root=Path(root)
    old_days=read_jsonl(root/DAYS); old_selections=read_jsonl(root/SELECTIONS)
    day_set={r["local_date"] for r in old_days}
    if len(day_set)!=len(old_days):
        raise CommandError("Duplicate finalized BTTS day")
    keys=[(r["policy"],r["local_date"],r["match_id"]) for r in old_selections]
    if len(set(keys))!=len(keys) or any(r["m13_freeze_sha256"]!=digest for r in old_days+old_selections):
        raise CommandError("Duplicate or wrong-freeze BTTS daily ledger")
    today=date.fromisoformat(local_date(now)); first=date.fromisoformat(local_date(freeze["frozen_at"]))
    if any(date.fromisoformat(day)>=today for day in day_set):
        raise CommandError("Current/future BTTS day already finalized")
    reliability,ev=rank_policy_days(rows)
    for marker in old_days:
        day=marker["local_date"]
        expected=[]
        for policy in POLICIES:
            expected.extend(selected_rows(day,policy,reliability,ev,marker["finalized_at"],digest))
        observed=[r for r in old_selections if r["local_date"]==day]
        if (observed!=expected or marker["policy_counts"]!={p:sum(r["policy"]==p for r in observed) for p in POLICIES}
                or marker["available_match_decisions"]!=len(reliability.get(day,[]))):
            raise CommandError("Finalized BTTS day changed or ledger incomplete")
    added=[]
    for offset in range((today-first).days):
        day=(first+timedelta(days=offset)).isoformat()
        if day in day_set:
            continue
        existing=[r for r in old_selections if r["local_date"]==day]
        finalized_at=existing[0]["finalized_at"] if existing else now.isoformat()
        records=[]
        for policy in POLICIES:
            records.extend(selected_rows(day,policy,reliability,ev,finalized_at,digest))
        if existing and existing!=records:
            raise CommandError("Incomplete BTTS day selections changed")
        counts=Counter(r["policy"] for r in records)
        marker=dict(schema_version=1,experiment=EXPERIMENT,local_date=day,
                    local_weekday=date.fromisoformat(day).strftime("%A"),finalized_at=finalized_at,
                    available_match_decisions=len(reliability.get(day,[])),
                    policy_counts={p:counts[p] for p in POLICIES},m13_freeze_sha256=digest)
        if not existing:
            append_jsonl(root/SELECTIONS,records)
        append_jsonl(root/DAYS,[marker])
        if not existing:
            old_selections.extend(records)
        old_days.append(marker); added.append(day)
    live_day=today.isoformat(); live_reliability=reliability.get(live_day,[])
    status=dict(schema_version=1,experiment=EXPERIMENT,status="LIVE / NOT FINALIZED",local_date=live_day,
                primary_matches=len(live_reliability),candidate_rows=sum(local_date(r["kickoff"])==live_day for r in rows),
                policy_counts={p:len(selected_rows(live_day,p,reliability,ev,now.isoformat(),digest)) for p in POLICIES},
                weakest_probability_by_top_k={f"M13U_TOP{k}":min((r["m13u_probability"] for r in live_reliability[:k]),default=None) for k in TOP_K},
                m13_freeze_sha256=digest)
    temporary=root/(LIVE+".tmp")
    temporary.write_text(json.dumps(status,indent=2,sort_keys=True,allow_nan=False)+"\n")
    temporary.replace(root/LIVE)
    return status,added,old_days,old_selections


def settle_rows(candidates, settlements, matches, now, digest):
    existing={candidate_key(r) for r in settlements}
    if len(existing)!=len(settlements):
        raise CommandError("Duplicate BTTS settlements")
    output=[]; reasons=Counter()
    for row in candidates:
        key=candidate_key(row)
        if key in existing:
            continue
        match=matches.get(row["match_id"])
        if match is None:
            reasons["pending"]+=1; continue
        if match.start_timestamp.isoformat()!=row["kickoff"]:
            reasons["kickoff_changed"]+=1; continue
        # Never settle before the frozen scheduled kickoff.
        if now <= match.start_timestamp:
            reasons["before_kickoff"] += 1
            continue

        # Accept only confirmed full-time results.
        if str(match.status).strip().lower() != "finished":
            reasons["not_finished"] += 1
            continue

        # Conservative minimum duration after scheduled kickoff.
        if (now - match.start_timestamp).total_seconds() < 7200:
            reasons["too_early_for_final"] += 1
            continue
        hit=int(btts_result(match.home_score,match.away_score)==row["outcome"])
        output.append(dict(schema_version=1,experiment=EXPERIMENT,match_id=row["match_id"],outcome=row["outcome"],
                           settled_at=now.isoformat(),home_goals=int(match.home_score),away_goals=int(match.away_score),
                           hit=hit,frozen_odds=row["median_odds"],profit_units=row["median_odds"]-1 if hit else -1,
                           m13_freeze_sha256=digest))
    output.sort(key=lambda r:(r["match_id"],0 if r["outcome"]=="YES" else 1))
    return output,dict(reasons)
