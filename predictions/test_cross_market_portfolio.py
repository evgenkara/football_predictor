"""Cross-market prospective guards, rankings, finalization and reporting."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings")
import django
django.setup()

from predictions.services.model_arena import cross_market_portfolio as xm
from predictions.management.commands.report_magicscore_cross_market_portfolio import load_settlements,summary


FREEZE="2026-09-20T12:00:00+00:00"
DIGEST="portfolio-test"


def row(mid=1,market="1X2",outcome="H",p=.6,odds=1.8,kickoff="2026-09-21T12:00:00+00:00"):
    return dict(schema_version=1,experiment=xm.EXPERIMENT,market=market,match_id=mid,
                kickoff=kickoff,outcome=outcome,frozen_odds=odds,probability=p,
                predicted_ev=p*odds-1,market_probability=.55,
                m10r_probability=p if market=="1X2" else None,
                m13u_probability=p if market=="BTTS" else None,
                source_freeze_sha256="m10" if market=="1X2" else "m13",
                source_created_at="2026-09-20T11:00:00+00:00")


def observed(**kwargs):
    return {**row(**kwargs),"portfolio_observed_at":"2026-09-20T13:00:00+00:00",
            "portfolio_freeze_sha256":DIGEST}


def test_freeze_and_source_hash_guards(tmp_path):
    freeze,digest,sources=xm.load_freeze()
    assert digest==xm.sha256(xm.ROOT/"prospective_freeze.json")
    assert freeze["cross_market_match_limit"]==1 and freeze["no_backfill"]
    (tmp_path/"prospective_freeze.json").write_bytes((xm.ROOT/"prospective_freeze.json").read_bytes())
    (tmp_path/"prospective_freeze.sha256").write_text("bad\n")
    with pytest.raises(Exception,match="hash mismatch"):
        xm.load_freeze(root=tmp_path)


def test_future_source_eligibility_and_no_backfill(monkeypatch):
    monkeypatch.setattr(xm,"eligible_shadow_rows",lambda rows,freeze,digest:rows)
    monkeypatch.setattr(xm,"checked_btts",lambda rows,digest,when:None)
    source=(dict(),"m10",dict(),"m12",dict(frozen_at=FREEZE),"m13")
    portfolio=dict(created_at=FREEZE)
    m10=[dict(match_id=1,kickoff="2026-09-21T12:00:00+00:00",candidate_frozen_at="2026-09-20T11:00:00+00:00",
              odds=1.8,m10r_probability=.6,m10r_predicted_ev=.08,market_probability=.55,outcome_key="H"),
         dict(match_id=2,kickoff=FREEZE,candidate_frozen_at="2026-09-20T11:00:00+00:00",
              odds=1.8,m10r_probability=.6,m10r_predicted_ev=.08,market_probability=.55,outcome_key="H")]
    m13=[dict(match_id=3,kickoff="2026-09-21T12:00:00+00:00",candidate_created_at="2026-09-20T11:00:00+00:00",
              scoring_time="2026-09-20T11:00:00+00:00",band="PRIMARY_140_250",median_odds=1.8,
              m13u_probability=.6,predicted_ev=.08,market_probability=.55,outcome="YES"),
         dict(match_id=4,kickoff=FREEZE,candidate_created_at="2026-09-20T11:00:00+00:00",
              scoring_time="2026-09-20T11:00:00+00:00",band="PRIMARY_140_250",median_odds=1.8,
              m13u_probability=.6,predicted_ev=.08,market_probability=.55,outcome="NO")]
    rows,reasons=xm.source_rows(m10,m13,source,portfolio,datetime(2026,9,20,13,tzinfo=timezone.utc))
    assert {(r["market"],r["match_id"]) for r in rows}=={("1X2",1),("BTTS",3)}
    assert reasons["m10_started_or_before_portfolio_freeze"]==1
    assert reasons["btts_started_or_before_portfolio_freeze"]==1
    assert all(datetime.fromisoformat(r["source_created_at"])<datetime.fromisoformat(FREEZE) for r in rows)
    blocked,why=xm.source_rows(m10,m13,source,portfolio,datetime(2026,9,20,13,tzinfo=timezone.utc),
                               {("1X2",1,"H"),("BTTS",3,"YES")})
    assert blocked==[] and why["m10_already_settled"]==1 and why["btts_already_settled"]==1


def test_one_pick_cross_market_probability_ev_and_market_ties():
    one=row(market="1X2",p=.60)
    btts=row(market="BTTS",outcome="YES",p=.65)
    assert xm.decisions([one,btts])[0]["market"]=="BTTS"
    btts["probability"]=.6; btts["predicted_ev"]=.2
    assert xm.decisions([one,btts])[0]["market"]=="BTTS"
    btts["predicted_ev"]=one["predicted_ev"]
    assert xm.decisions([btts,one])[0]["market"]=="1X2"
    one_a=row(market="1X2",outcome="A",p=.6)
    assert xm.decisions([one_a,one])[0]["outcome"]=="H"


def test_top_k_floor_boundary_and_stable_daily_rank():
    rows=[row(mid=i,p=.7-i*.05) for i in range(1,5)]
    chosen=xm.by_day(xm.decisions(list(reversed(rows))))["2026-09-21"]
    assert [r["match_id"] for r in chosen]==[1,2,3,4]
    assert len(xm.policy_picks(chosen,"XM_TOP3")[0])==3
    assert len(xm.policy_picks(chosen,"XM_TOP20")[0])==4
    assert len(xm.policy_picks(chosen,"XM_P60")[0])==2  # .65 and inclusive .60
    assert len(xm.policy_picks([row(p=.5,odds=2)],"XM_EV00")[0])==1
    assert len(xm.policy_picks([row(p=.5,odds=2)],"XM_EV02")[0])==0


def test_observation_guard_and_repeat_dedupe(tmp_path):
    freeze=dict(created_at=FREEZE,source_freezes={"m10r":{"sha256":"m10"},"m13u":{"sha256":"m13"}})
    now=datetime(2026,9,20,13,tzinfo=timezone.utc)
    all_rows,new=xm.observe(tmp_path,[],[row()],freeze,DIGEST,now)
    assert len(new)==1 and len(all_rows)==1
    same,again=xm.observe(tmp_path,all_rows,[row()],freeze,DIGEST,now)
    assert again==[] and len(xm.read_jsonl(tmp_path/xm.CANDIDATES))==1
    with pytest.raises(Exception,match="Duplicate"):
        xm.check_observed([all_rows[0],all_rows[0]],freeze,DIGEST)
    with pytest.raises(Exception,match="backfill"):
        xm.check_observed([{**all_rows[0],"kickoff":FREEZE}],freeze,DIGEST)
    with pytest.raises(Exception,match="source freeze"):
        xm.check_observed([{**all_rows[0],"source_freeze_sha256":"wrong"}],freeze,DIGEST)


def test_finalization_missed_days_immutable_current_day_and_weakest(tmp_path):
    freeze=dict(created_at=FREEZE); now=datetime(2026,9,23,1,tzinfo=timezone.utc)
    rows=[observed(mid=i,p=.7-i*.01) for i in range(1,5)]
    live,new_days,days,picks=xm.finalize(tmp_path,rows,freeze,DIGEST,now)
    assert new_days==["2026-09-20","2026-09-21","2026-09-22"]
    assert all(d["local_date"]<xm.local_date(now) for d in days)
    top3=[r for r in picks if r["policy"]=="XM_TOP3" and r["local_date"]=="2026-09-21"]
    assert len(top3)==3 and len({r["match_id"] for r in top3})==3
    assert all(r["daily_weakest_selected_probability"]==pytest.approx(.67) for r in top3)
    before=(tmp_path/xm.DAYS).read_bytes(),(tmp_path/xm.SELECTIONS).read_bytes()
    current=observed(mid=99,kickoff="2026-09-23T12:00:00+00:00")
    live2,again,_,_=xm.finalize(tmp_path,rows+[current],freeze,DIGEST,now)
    assert again==[] and before==((tmp_path/xm.DAYS).read_bytes(),(tmp_path/xm.SELECTIONS).read_bytes())
    assert live2["status"]=="LIVE_NOT_FINALIZED" and live2["union_matches"]==1
    with pytest.raises(Exception,match="changed"):
        xm.finalize(tmp_path,rows[1:]+[current],freeze,DIGEST,now)


def test_dst_local_dates_and_deterministic_selection_rows():
    assert xm.local_date("2026-03-29T00:30:00+00:00")=="2026-03-29"
    assert xm.local_date("2026-10-25T00:30:00+00:00")=="2026-10-25"
    assert xm.local_date("2026-10-25T01:30:00+00:00")=="2026-10-25"
    ranked=[observed(),observed(mid=2,p=.55)]
    rows1=xm.selection_rows("2026-09-21","XM_TOP3",ranked,FREEZE,DIGEST)
    rows2=xm.selection_rows("2026-09-21","XM_TOP3",ranked,FREEZE,DIGEST)
    assert rows1==rows2 and len(rows1)==2


def test_settlement_source_join_and_pending_not_loss(tmp_path):
    candidate_root=tmp_path/"candidate"; m13_root=tmp_path/"btts"
    candidate_root.mkdir(); m13_root.mkdir()
    xm.append_jsonl(candidate_root/"settlements.jsonl",[dict(match_id=1,outcome=0,hit=True,profit_units=.8,freeze_sha256="candidate")])
    xm.append_jsonl(m13_root/"prospective_settlements.jsonl",[dict(match_id=2,outcome="NO",hit=False,profit_units=-1,m13_freeze_sha256="m13")])
    source=(dict(candidate_outcome_v2=dict(freeze_sha256="candidate")),"m10",{},"m12",{},"m13")
    settled=load_settlements(candidate_root,m13_root,source)
    assert settled[("1X2",1,"H")]["hit"]==1
    assert settled[("BTTS",2,"NO")]["hit"]==0
    picks=[{**observed(mid=1),"local_date":"2026-09-21"},
           {**observed(mid=2,market="BTTS",outcome="NO"),"local_date":"2026-09-21"},
           {**observed(mid=3),"local_date":"2026-09-21"}]
    s=summary(picks,["2026-09-21"],settled,k=3)
    assert s["picks"]==3 and s["settled"]==2 and s["pending"]==1
    assert s["accuracy"]==.5 and s["one_x_two"]==2 and s["btts"]==1
    assert s["pct_btts"]==pytest.approx(1/3) and s["unique_matches"]==3
    assert s["weakest_min"]==.6 and s["days_full_k"]==1
    assert s["mean_daily_accuracy"]==.5 and s["accuracy_days"]["60"]==0


def test_checkpoint_and_immutable_jsonl(tmp_path):
    assert xm.checkpoint(0)["status"]=="INSUFFICIENT PROSPECTIVE SAMPLE"
    assert xm.checkpoint(50)["next"]==100
    path=tmp_path/"rows.jsonl"; xm.append_jsonl(path,[observed()])
    original=path.read_bytes(); assert xm.read_jsonl(path)==[observed()]
    assert path.read_bytes()==original
