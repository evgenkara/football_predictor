"""Prospective cross-market daily portfolio over frozen M10R and M13U scores."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.base import CommandError

from .btts_m13_shadow import (checked_candidates as checked_btts, load_freeze as load_btts_freeze,
                               read_jsonl, append_jsonl)
from .m10r_shadow import load_prospective_freeze
from .m12_shadow import eligible_shadow_rows, load_freeze as load_m12_freeze
from .prospective_v2 import sha256


ROOT=Path("artifacts/model_arena/cross_market_portfolio_v1")
M10_ROOT=Path("artifacts/model_arena/market_residual_m10_v1")
M12_ROOT=Path("artifacts/model_arena/daily_selector_m12_v1")
M13_ROOT=Path("artifacts/model_arena/btts_m13_v1")
CANDIDATE_ROOT=Path("artifacts/model_arena/candidate_outcome_v2")
EXPERIMENT="cross_market_daily_portfolio_v1"
TZ=ZoneInfo("Europe/Kyiv")
TOP_K=(1,3,5,10,20)
FLOORS=(.50,.55,.60,.65,.70,.75)
EV_FLOORS=(0,.02,.05,.10)
POLICIES=tuple([f"XM_TOP{k}" for k in TOP_K]+[f"XM_P{int(p*100)}" for p in FLOORS]
               +[f"XM_EV{int(v*100):02d}" for v in EV_FLOORS])
CANDIDATES="prospective_candidates.jsonl"
SELECTIONS="prospective_daily_selections.jsonl"
DAYS="prospective_finalized_days.jsonl"
LIVE="current_day_status.json"
MARKET_ORDER={"1X2":0,"BTTS":1}
OUTCOME_ORDER={"H":0,"D":1,"A":2,"YES":3,"NO":4}


def aware(value):
    value=datetime.fromisoformat(value) if isinstance(value,str) else value
    if value.tzinfo is None:
        raise ValueError("Naive timestamp")
    return value


def local_date(value):
    return aware(value).astimezone(TZ).date().isoformat()


def load_freeze(root=ROOT,m10_root=M10_ROOT,m12_root=M12_ROOT,m13_root=M13_ROOT,candidate_root=CANDIDATE_ROOT):
    root=Path(root); path=root/"prospective_freeze.json"; side=root/"prospective_freeze.sha256"
    if not path.is_file() or not side.is_file():
        raise CommandError("Cross-market portfolio freeze missing")
    digest=sha256(path)
    if side.read_text().split()[0]!=digest:
        raise CommandError("Cross-market portfolio freeze hash mismatch")
    freeze=json.loads(path.read_text())
    if (freeze.get("experiment")!=EXPERIMENT or freeze.get("markets")!=["1X2","BTTS"]
            or freeze.get("odds")!={"min_inclusive":1.4,"max_exclusive":2.5}
            or freeze.get("cross_market_match_limit")!=1 or freeze.get("ranking")!="highest_probability"
            or freeze.get("tie_break")!=["predicted_ev","market_order_1X2_BTTS","outcome_order_H_D_A_YES_NO"]
            or freeze.get("top_k")!=list(TOP_K) or freeze.get("probability_floors")!=list(FLOORS)
            or freeze.get("ev_floors")!=list(EV_FLOORS) or freeze.get("timezone")!="Europe/Kyiv"
            or freeze.get("checkpoints")!=[50,100,250,500,1000,2000]
            or any(freeze.get(flag) is not True for flag in
                   ("no_backfill","no_model_training","no_threshold_optimization","no_product_publication"))):
        raise CommandError("Cross-market frozen policy mismatch")
    boundary=aware(freeze["created_at"])
    roots={"m10r":Path(m10_root)/"prospective_freeze.json",
           "m12":Path(m12_root)/"prospective_policy_freeze.json",
           "m13u":Path(m13_root)/"prospective_freeze.json"}
    for name,pinned in roots.items():
        ref=freeze["source_freezes"][name]
        if Path(ref["path"]).resolve()!=pinned.resolve() or sha256(pinned)!=ref["sha256"]:
            raise CommandError(f"Cross-market source freeze hash/path mismatch: {name}")
    m10,m10_hash=load_prospective_freeze(m10_root,candidate_root)
    m12,m12_hash=load_m12_freeze(m12_root,m10_root,candidate_root)
    m13,m13_hash=load_btts_freeze(m13_root)
    if (m10_hash!=freeze["source_freezes"]["m10r"]["sha256"]
            or m12_hash!=freeze["source_freezes"]["m12"]["sha256"]
            or m13_hash!=freeze["source_freezes"]["m13u"]["sha256"]):
        raise CommandError("Cross-market source freeze changed")
    return freeze,digest,(m10,m10_hash,m12,m12_hash,m13,m13_hash)


def key(row):
    return row["market"],int(row["match_id"]),row["outcome"]


def source_rows(m10_rows,m13_rows,source_freezes,portfolio_freeze,now,settled_keys=()):
    """Normalize frozen scores; ingest only source observations still future now."""
    m10,m10_hash,m12,m12_hash,m13,m13_hash=source_freezes
    boundary=aware(portfolio_freeze["created_at"])
    eligible_m10=eligible_shadow_rows(m10_rows,m12,m12_hash)
    checked_btts(m13_rows,m13_hash,m13["frozen_at"])
    rows=[]; reasons=Counter()
    for item in eligible_m10:
        kickoff=aware(item["kickoff"]); frozen=aware(item["candidate_frozen_at"])
        if ("1X2",int(item["match_id"]),item["outcome_key"]) in settled_keys:
            reasons["m10_already_settled"]+=1; continue
        if kickoff<=boundary or kickoff<=now or frozen>=kickoff:
            reasons["m10_started_or_before_portfolio_freeze"]+=1; continue
        p=float(item["m10r_probability"]); odds=float(item["odds"])
        if not (math.isfinite(p) and 0<=p<=1 and 1.4<=odds<2.5):
            raise CommandError("Invalid frozen M10R score")
        rows.append(dict(schema_version=1,experiment=EXPERIMENT,market="1X2",match_id=int(item["match_id"]),
            kickoff=item["kickoff"],outcome=item["outcome_key"],frozen_odds=odds,probability=p,
            predicted_ev=float(item["m10r_predicted_ev"]),market_probability=float(item["market_probability"]),
            m10r_probability=p,m13u_probability=None,source_freeze_sha256=m10_hash,
            source_created_at=item["candidate_frozen_at"]))
    for item in m13_rows:
        if item["band"]!="PRIMARY_140_250":
            reasons["btts_shadow_band"]+=1; continue
        kickoff=aware(item["kickoff"]); scoring=aware(item["scoring_time"])
        if ("BTTS",int(item["match_id"]),item["outcome"]) in settled_keys:
            reasons["btts_already_settled"]+=1; continue
        if kickoff<=boundary or kickoff<=now or scoring>=kickoff:
            reasons["btts_started_or_before_portfolio_freeze"]+=1; continue
        p=float(item["m13u_probability"]); odds=float(item["median_odds"])
        if not (math.isfinite(p) and 0<=p<=1 and 1.4<=odds<2.5):
            raise CommandError("Invalid frozen M13U score")
        rows.append(dict(schema_version=1,experiment=EXPERIMENT,market="BTTS",match_id=int(item["match_id"]),
            kickoff=item["kickoff"],outcome=item["outcome"],frozen_odds=odds,probability=p,
            predicted_ev=float(item["predicted_ev"]),market_probability=float(item["market_probability"]),
            m10r_probability=None,m13u_probability=p,source_freeze_sha256=m13_hash,
            source_created_at=item["candidate_created_at"]))
    rows.sort(key=lambda r:(r["kickoff"],r["match_id"],MARKET_ORDER[r["market"]],OUTCOME_ORDER[r["outcome"]]))
    return rows,dict(reasons)


def check_observed(rows,freeze,digest):
    seen=set(); boundary=aware(freeze["created_at"])
    for row in rows:
        identity=key(row)
        if identity in seen or row.get("portfolio_freeze_sha256")!=digest:
            raise CommandError("Duplicate/wrong-freeze portfolio candidate")
        seen.add(identity)
        if "source_freezes" in freeze:
            source_name="m10r" if row["market"]=="1X2" else "m13u"
            if row["source_freeze_sha256"]!=freeze["source_freezes"][source_name]["sha256"]:
                raise CommandError("Portfolio candidate source freeze mismatch")
        observed=aware(row["portfolio_observed_at"]); kickoff=aware(row["kickoff"])
        if not boundary<=observed<kickoff or aware(row["source_created_at"])>=kickoff:
            raise CommandError("Portfolio candidate backfill/temporal guard failed")
        if (not all(math.isfinite(float(row[field])) for field in
                    ("frozen_odds","probability","predicted_ev","market_probability"))
                or not 1.4<=float(row["frozen_odds"])<2.5
                or not 0<=float(row["probability"])<=1
                or not 0<=float(row["market_probability"])<=1):
            raise CommandError("Portfolio candidate odds/probability guard failed")
        if abs(row["predicted_ev"]-(row["probability"]*row["frozen_odds"]-1))>1e-10:
            raise CommandError("Portfolio candidate EV guard failed")
    return seen


def observe(root,existing,source,freeze,digest,now):
    seen=check_observed(existing,freeze,digest)
    new=[]
    for row in source:
        if key(row) not in seen:
            new.append({**row,"portfolio_observed_at":now.isoformat(),"portfolio_freeze_sha256":digest})
    check_observed(existing+new,freeze,digest)
    append_jsonl(Path(root)/CANDIDATES,new)
    return existing+new,new


def candidate_rank(row):
    return (-row["probability"],-row["predicted_ev"],MARKET_ORDER[row["market"]],OUTCOME_ORDER[row["outcome"]])


def daily_rank(row):
    return (-row["probability"],-row["predicted_ev"],int(row["match_id"]),
            MARKET_ORDER[row["market"]],OUTCOME_ORDER[row["outcome"]])


def decisions(rows,market=None):
    groups=defaultdict(list)
    for row in rows:
        if market is None or row["market"]==market:
            groups[int(row["match_id"])].append(row)
    return sorted((min(items,key=candidate_rank) for items in groups.values()),key=lambda r:(r["kickoff"],r["match_id"]))


def by_day(rows):
    output=defaultdict(list)
    for row in rows:
        output[local_date(row["kickoff"])].append(row)
    for day in output:
        output[day].sort(key=daily_rank)
    return output


def policy_picks(rows,policy):
    if policy.startswith("XM_TOP"):
        return rows[:int(policy.removeprefix("XM_TOP"))],"TOP_K"
    if policy.startswith("XM_P"):
        floor=int(policy.removeprefix("XM_P"))/100
        return [r for r in rows if r["probability"]>=floor],"PROBABILITY_FLOOR"
    floor=int(policy.removeprefix("XM_EV"))/100
    return [r for r in rows if r["predicted_ev"]>=floor],"EV_FLOOR"


def inventory(rows,day):
    one={r["match_id"] for r in rows if r["market"]=="1X2" and local_date(r["kickoff"])==day}
    btts={r["match_id"] for r in rows if r["market"]=="BTTS" and local_date(r["kickoff"])==day}
    return dict(eligible_1x2_matches=len(one),eligible_btts_matches=len(btts),
                overlap_matches=len(one&btts),union_matches=len(one|btts),one_pick_decisions=len(one|btts))


def selection_rows(day,policy,ranked,finalized_at,digest):
    picks,kind=policy_picks(ranked,policy)
    weakest=min((r["probability"] for r in picks),default=None)
    return [dict(schema_version=1,experiment=EXPERIMENT,policy=policy,policy_type=kind,
                 local_date=day,local_weekday=date.fromisoformat(day).strftime("%A"),
                 finalized_at=finalized_at,rank_in_day=i+1,match_id=r["match_id"],kickoff=r["kickoff"],
                 market=r["market"],outcome=r["outcome"],frozen_odds=r["frozen_odds"],
                 probability=r["probability"],predicted_ev=r["predicted_ev"],
                 market_probability=r["market_probability"],m10r_probability=r["m10r_probability"],
                 m13u_probability=r["m13u_probability"],daily_available_union_matches=len(ranked),
                 daily_weakest_selected_probability=weakest,source_freeze_sha256=r["source_freeze_sha256"],
                 portfolio_freeze_sha256=digest) for i,r in enumerate(picks)]


def finalize(root,observed,freeze,digest,now):
    root=Path(root); days=read_jsonl(root/DAYS); selections=read_jsonl(root/SELECTIONS)
    today=date.fromisoformat(local_date(now)); first=date.fromisoformat(local_date(freeze["created_at"]))
    markers={r["local_date"]:r for r in days}
    if len(markers)!=len(days) or any(date.fromisoformat(day)>=today for day in markers):
        raise CommandError("Duplicate/current finalized portfolio day")
    keys=[(r["policy"],r["local_date"],r["match_id"]) for r in selections]
    if len(set(keys))!=len(keys) or any(r.get("portfolio_freeze_sha256")!=digest for r in days+selections):
        raise CommandError("Duplicate/wrong-freeze portfolio selection")
    ranked=by_day(decisions(observed)); new_days=[]
    for marker in days:
        day=marker["local_date"]; expected=[]
        for policy in POLICIES:
            expected.extend(selection_rows(day,policy,ranked.get(day,[]),marker["finalized_at"],digest))
        present=[r for r in selections if r["local_date"]==day]
        if (present!=expected or marker["policy_counts"]!={p:sum(r["policy"]==p for r in present) for p in POLICIES}
                or marker["one_pick_decisions"]!=len(ranked.get(day,[]))):
            raise CommandError("Finalized portfolio day changed")
    for offset in range((today-first).days):
        day=(first+timedelta(days=offset)).isoformat()
        if day in markers:
            continue
        present=[r for r in selections if r["local_date"]==day]
        stamp=present[0]["finalized_at"] if present else now.isoformat()
        records=[]
        for policy in POLICIES:
            records.extend(selection_rows(day,policy,ranked.get(day,[]),stamp,digest))
        if present and present!=records:
            raise CommandError("Incomplete portfolio day changed")
        if not present:
            append_jsonl(root/SELECTIONS,records)
            selections.extend(records)
        inv=inventory(observed,day); counts=Counter(r["policy"] for r in records)
        marker=dict(schema_version=1,experiment=EXPERIMENT,local_date=day,
                    finalized_at=stamp,local_weekday=date.fromisoformat(day).strftime("%A"),
                    **inv,policy_counts={p:counts[p] for p in POLICIES},portfolio_freeze_sha256=digest)
        append_jsonl(root/DAYS,[marker]); days.append(marker); new_days.append(day)
    live_day=today.isoformat(); live_rows=ranked.get(live_day,[]); inv=inventory(observed,live_day)
    details={}
    for policy in POLICIES:
        picks,_=policy_picks(live_rows,policy)
        c=Counter(r["market"] for r in picks)
        details[policy]=dict(n=len(picks),one_x_two=c["1X2"],btts=c["BTTS"],
                             weakest_probability=min((r["probability"] for r in picks),default=None))
    live=dict(schema_version=1,experiment=EXPERIMENT,status="LIVE_NOT_FINALIZED",local_date=live_day,
              **inv,policy_counts={p:v["n"] for p,v in details.items()},policies=details,
              portfolio_freeze_sha256=digest)
    temporary=root/(LIVE+".tmp"); temporary.write_text(json.dumps(live,sort_keys=True,indent=2)+"\n")
    temporary.replace(root/LIVE)
    return live,new_days,days,selections


def checkpoint(n,points=(50,100,250,500,1000,2000)):
    next_point=next((p for p in points if n<p),None)
    return dict(next=next_point,progress=f"{n}/{next_point}" if next_point else "complete",
                status="INSUFFICIENT PROSPECTIVE SAMPLE" if n<points[0] else "DESCRIPTIVE")
