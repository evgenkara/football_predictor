"""M13U prospective freeze, temporal guards, normalization and policy tests."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings")
import django
django.setup()

from predictions.services.model_arena.btts_m13 import btts_poisson, no_vig
from predictions.services.model_arena import btts_m13_shadow
from predictions.services.model_arena.btts_m13_shadow import (
    CANDIDATES, DAYS, LIVE, SELECTIONS, append_jsonl, best_per_match,
    candidate_key, checked_candidates, checkpoint, extract_future_market,
    finalize_days, incremental_overlap, load_freeze, local_date, policy_picks, prospective_rows, rank_policy_days,
    read_jsonl, selected_rows, settle_rows,
)
from predictions.services.model_arena.prospective_v2 import sha256
from predictions.management.commands.report_magicscore_btts_m13_shadow import policy_summary


FREEZE="2026-09-20T12:00:00+00:00"
DIGEST="test-freeze"


def candidate(mid=1,outcome="YES",p=.6,odds=1.8,kickoff="2026-09-21T12:00:00+00:00"):
    yes_odds,no_odds=(odds,2.0) if outcome=="YES" else (2.0,odds)
    market=no_vig(yes_odds,no_odds)[0 if outcome=="YES" else 1]
    return dict(match_id=mid,outcome=outcome,band="PRIMARY_140_250",kickoff=kickoff,
                median_odds=odds,m13u_probability=p,predicted_ev=p*odds-1,
                market_probability=market,m2b_btts_probability=.56,
                odds_yes_median=yes_odds,odds_no_median=no_odds,
                m2b_lambda_home=1.2,m2b_lambda_away=1.3,m13u_logit_correction=.03,hours_to_kickoff=23,
                frozen_at=FREEZE,candidate_created_at="2026-09-20T13:00:00+00:00",
                scoring_time="2026-09-20T13:00:00+00:00",
                captured_at="2026-09-20T11:00:00+00:00",
                source_updated_at="2026-09-20T11:00:00+00:00",m13_freeze_sha256=DIGEST)


def snapshot(now,odds_yes=(1.8,2.0),odds_no=(2.1,2.3),kickoff=None):
    kickoff=kickoff or now+timedelta(hours=4)
    books=[]
    for index,(yes,no) in enumerate(zip(odds_yes,odds_no),start=1):
        books.append(dict(id=index,bets=[dict(id=8,name="Both Teams Score",values=[
            dict(value="Yes",odd=str(yes)),dict(value="No",odd=str(no))])]))
    return SimpleNamespace(id=7,match_id=1,kickoff=kickoff,captured_at=now-timedelta(hours=2),
        source_updated_at=now-timedelta(hours=1),available=True,
        raw_data={"pages":[{"response":[{"bookmakers":books}]}]},
        match=SimpleNamespace(id=1,status="scheduled",start_timestamp=kickoff))


def test_freeze_hash_and_m13r_exclusion(tmp_path):
    root=Path("artifacts/model_arena/btts_m13_v1")
    freeze,digest=load_freeze(root)
    assert digest==sha256(root/"prospective_freeze.json")
    assert freeze["model_scope"]=="M13U only; M13R excluded"
    assert "m13r_model" not in json.dumps(freeze).lower()
    (tmp_path/"prospective_freeze.json").write_bytes((root/"prospective_freeze.json").read_bytes())
    (tmp_path/"prospective_freeze.sha256").write_text("bad\n")
    with pytest.raises(Exception,match="hash mismatch"):
        load_freeze(tmp_path)


def test_future_market_and_bookmaker_median_best():
    now=datetime(2026,9,20,14,tzinfo=timezone.utc)
    market,reasons=extract_future_market([snapshot(now)],now)
    assert len(market)==1
    _,sides,prob=market[0]
    assert sides["YES"]["median_odds"]==pytest.approx(1.9)
    assert sides["YES"]["best_odds"]==2.0
    assert sides["YES"]["bookmaker_count"]==2
    assert prob["YES"]+prob["NO"]==pytest.approx(1)
    incomplete,_=extract_future_market([snapshot(now,odds_no=())],now)
    assert incomplete==[]
    started,_=extract_future_market([snapshot(now,kickoff=now)],now)
    assert started==[]
    late=snapshot(now); late.source_updated_at=now+timedelta(seconds=1)
    assert extract_future_market([late],now)[0]==[]
    assert reasons["snapshots_scanned"]==1


def test_temporal_guards_allow_prefreeze_snapshot_but_not_started():
    row=candidate()
    assert checked_candidates([row],DIGEST)=={(1,"YES")}
    assert row["captured_at"]<row["frozen_at"]<row["scoring_time"]<row["kickoff"]
    with pytest.raises(Exception,match="temporal"):
        checked_candidates([{**row,"kickoff":row["scoring_time"]}],DIGEST)
    with pytest.raises(Exception,match="temporal"):
        checked_candidates([{**row,"scoring_time":FREEZE}],DIGEST)
    with pytest.raises(Exception,match="Duplicate"):
        checked_candidates([row,row],DIGEST)
    with pytest.raises(Exception,match="wrong-freeze"):
        checked_candidates([row],"wrong")


def test_m2b_btts_and_frozen_m13u_reproduces_research():
    assert btts_poisson(0,2)==0
    assert btts_poisson(1,2)==pytest.approx((1-2.718281828459045**-1)*(1-2.718281828459045**-2))
    assert sum(no_vig(1.8,2.2))==pytest.approx(1)
    root=Path("artifacts/model_arena/btts_m13_v1")
    model=joblib.load(root/"m13u_model.joblib")
    with gzip.open(root/"m13_validation_predictions.jsonl.gz","rt") as stream:
        row=json.loads(next(stream))
    assert model.predict_proba([row])[0]==pytest.approx(row["m13u_probability"])
    assert model.predict_proba([row])[0]==model.predict_proba([row])[0]


def test_new_candidate_scoring_and_repeat_dedupe(monkeypatch):
    now=datetime(2026,9,20,14,tzinfo=timezone.utc)
    snap=snapshot(now)
    snap.match.home_team_id=1; snap.match.away_team_id=2
    markets,_=extract_future_market([snap],now)
    monkeypatch.setattr(btts_m13_shadow,"rebuild_m2b_features",
                        lambda matches,as_of:(100,np.ones((1,2)),[object()]))
    monkeypatch.setattr(btts_m13_shadow,"predict_lambdas",
                        lambda model,features:(np.asarray([1.1]),np.asarray([1.2])))
    model=joblib.load(Path("artifacts/model_arena/btts_m13_v1/m13u_model.joblib"))
    rows,history,features=prospective_rows(markets,set(),{"frozen_at":FREEZE},DIGEST,model,object(),now)
    assert len(rows)==2 and history==100 and features==1
    assert checked_candidates(rows,DIGEST,FREEZE)=={(1,"YES"),(1,"NO")}
    assert rows[0]["m13u_probability"]==pytest.approx(model.predict_proba([rows[0]])[0])
    repeat,h,f=prospective_rows(markets,{candidate_key(r) for r in rows},
                                 {"frozen_at":FREEZE},DIGEST,model,object(),now)
    assert repeat==[] and h==0 and f==0


def test_settlement_yes_no_pending_and_dedupe():
    rows=[candidate(outcome="YES"),candidate(outcome="NO")]
    match=SimpleNamespace(start_timestamp=datetime.fromisoformat(rows[0]["kickoff"]),home_score=1,away_score=1)
    result,reasons=settle_rows(rows,[],{1:match},datetime.now(timezone.utc),DIGEST)
    assert {r["outcome"]:r["hit"] for r in result}=={"YES":1,"NO":0}
    assert {r["outcome"]:r["profit_units"] for r in result}=={"YES":.8,"NO":-1}
    assert settle_rows(rows,result,{1:match},datetime.now(timezone.utc),DIGEST)[0]==[]
    match.home_score,match.away_score=2,0
    result,_=settle_rows(rows,[],{1:match},datetime.now(timezone.utc),DIGEST)
    assert {r["outcome"]:r["hit"] for r in result}=={"YES":0,"NO":1}
    pending,reasons=settle_rows(rows,[],{},datetime.now(timezone.utc),DIGEST)
    assert pending==[] and reasons["pending"]==2


def test_best_one_probability_ev_and_inclusive_policies():
    rows=[candidate(outcome="NO"),candidate(outcome="YES")]
    assert best_per_match(rows)[0]["outcome"]=="YES"
    rows[0]["median_odds"]=2.0; rows[0]["predicted_ev"]=.2
    assert best_per_match(rows,ev=True)[0]["outcome"]=="NO"
    assert best_per_match(rows)[0]["outcome"]=="NO"  # equal P, higher EV
    p_row=candidate(p=.55)
    assert policy_picks([p_row],"M13U_P55")==[p_row]
    assert policy_picks([p_row],"M13U_P60")==[]
    ev_row=candidate(p=.5,odds=2.0)
    reliability,ev=rank_policy_days([ev_row])
    day=local_date(ev_row["kickoff"])
    assert len(selected_rows(day,"M13U_EV00",reliability,ev,FREEZE,DIGEST))==1
    assert len(selected_rows(day,"M13U_EV02",reliability,ev,FREEZE,DIGEST))==0


def test_top_k_finalization_missed_days_immutability_and_live_change(tmp_path):
    freeze={"frozen_at":FREEZE}
    now=datetime(2026,9,23,1,tzinfo=timezone.utc)
    rows=[candidate(mid=i,kickoff="2026-09-21T12:00:00+00:00",p=.7-i*.01) for i in range(1,5)]
    live,added,days,selections=finalize_days(tmp_path,rows,freeze,DIGEST,now)
    assert added==["2026-09-20","2026-09-21","2026-09-22"]
    assert all(d["local_date"]<local_date(now) for d in days)
    day="2026-09-21"
    assert sum(r["policy"]=="M13U_TOP3" and r["local_date"]==day for r in selections)==3
    assert sum(r["policy"]=="M13U_TOP20" and r["local_date"]==day for r in selections)==4
    top3=[r for r in selections if r["policy"]=="M13U_TOP3" and r["local_date"]==day]
    assert all(r["daily_weakest_selected_probability"]==pytest.approx(.67) for r in top3)
    before=(tmp_path/SELECTIONS).read_bytes(),(tmp_path/DAYS).read_bytes()
    current=candidate(mid=99,kickoff="2026-09-23T12:00:00+00:00")
    live2,added2,_,_=finalize_days(tmp_path,rows+[current],freeze,DIGEST,now)
    assert added2==[] and (tmp_path/SELECTIONS).read_bytes()==before[0] and (tmp_path/DAYS).read_bytes()==before[1]
    assert live2["primary_matches"]==1 and live2["status"]=="LIVE / NOT FINALIZED"


def test_dst_overlap_and_checkpoint_and_jsonl(tmp_path):
    assert local_date("2026-03-29T00:30:00+00:00")=="2026-03-29"
    assert local_date("2026-10-25T00:30:00+00:00")=="2026-10-25"
    assert local_date("2026-10-25T01:30:00+00:00")=="2026-10-25"
    assert checkpoint(0,(50,100))["status"]=="INSUFFICIENT PROSPECTIVE SAMPLE"
    assert checkpoint(50,(50,100))["next"]==100
    path=tmp_path/CANDIDATES; append_jsonl(path,[candidate()]); assert read_jsonl(path)==[candidate()]


def test_m12_incremental_match_overlap():
    picks=[dict(local_date="2026-09-21",match_id=1),dict(local_date="2026-09-21",match_id=2),
           dict(local_date="2026-09-22",match_id=2)]
    result=incremental_overlap(picks,{"2026-09-21":{1},"2026-09-22":{4}})
    assert result==dict(total=3,unique_incremental=2,share=pytest.approx(2/3))


def test_policy_report_pending_is_not_a_loss():
    day="2026-09-21"
    marker=dict(local_date=day)
    picks=[dict(policy="M13U_TOP3",local_date=day,match_id=i,outcome="YES",
                m13u_probability=.6,median_odds=1.8) for i in (1,2)]
    result=policy_summary("M13U_TOP3",[marker],picks,{(1,"YES"):dict(hit=1,profit_units=.8)})
    assert result["total"]==2 and result["settled"]==1 and result["pending"]==1
    assert result["accuracy"]==1.0 and result["profit"]==pytest.approx(.8)
    assert result["days_ge1"]==1 and result["days_full_k"]==0
