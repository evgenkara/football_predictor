"""M13 BTTS math, source guards, chronology and fixed selection rules."""

from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()

from predictions.services.model_arena import btts_m13
from predictions.services.model_arena.btts_m13 import (
    U_FEATURES, btts_poisson, btts_result, feature_vector, fit_offset,
    in_universe, local_day, no_vig, paired_market, read_inventory,
    replay_feature_rows, time_split, top_k_by_day, top_one, verify_model_hash,
    write_gzip_jsonl,
)
from predictions.services.model_arena.prospective_v2 import sha256


def row(mid=1, outcome="YES", p=.6, odds=1.8, kickoff="2026-09-15T12:00:00+00:00", hit=1):
    return dict(match_id=mid, kickoff=kickoff, local_date=local_day(kickoff),
                outcome=outcome, hit=hit, median_odds=odds, best_odds=odds+.1,
                bookmaker_count=3, market_probability=.55,
                m2b_lambda_home=1.2, m2b_lambda_away=.9,
                m2b_btts_probability=p, m6_available=False,
                m6_lambda_home=None, m6_lambda_away=None,
                m6_btts_probability=None, poisson_avg_probability=None,
                m13u_probability=p)


def test_poisson_known_values_and_complements():
    expected = (1-np.exp(-1.0))*(1-np.exp(-2.0))
    yes = btts_poisson(1.0, 2.0)
    assert yes == pytest.approx(expected)
    assert yes + (1-yes) == pytest.approx(1)
    assert btts_poisson(0.0, 2.0) == 0
    assert btts_poisson(2.0, 0.0) == 0
    with pytest.raises(ValueError): btts_poisson(-1, 2)


def test_no_vig_pair_complete_and_settlement():
    yes, no = no_vig(1.8, 2.1)
    assert yes + no == pytest.approx(1)
    assert yes == pytest.approx((1/1.8)/(1/1.8+1/2.1))
    assert btts_result(1,1) == "YES"
    assert btts_result(2,0) == "NO"
    assert btts_result(0,0) == "NO"
    incomplete, quality = paired_market([dict(match_id=1,outcome="YES",line=None,
        kickoff="2026-09-15T12:00:00+00:00",median_odds=1.8)])
    assert incomplete == {} and quality["incomplete_two_way_matches"] == 1


def test_primary_shadow_boundaries_and_deterministic_ties():
    assert in_universe(1.4,"PRIMARY")
    assert in_universe(2.499,"PRIMARY")
    assert not in_universe(2.5,"PRIMARY")
    assert in_universe(3.0,"SHADOW")
    assert not in_universe(3.001,"SHADOW")
    same = [row(1,"NO"),row(1,"YES")]
    assert top_one(same,"m13u_probability")[0]["outcome"] == "YES"
    assert top_one(same,"m13u_probability",reliability=True)[0]["outcome"] == "YES"
    same[0]["median_odds"] = 2.0
    assert top_one(same,"m13u_probability")[0]["outcome"] == "NO"


def test_feature_width_order_and_offset_zero_correction(tmp_path):
    rows = [row(i, "YES" if i%2 else "NO", p=.45+.02*i, odds=1.5+.05*i,
                kickoff=f"2026-09-1{5+i%2}T12:00:00+00:00", hit=i%2) for i in range(1,9)]
    vector = feature_vector(rows[0])
    assert len(vector) == len(U_FEATURES)
    assert vector[0] == rows[0]["median_odds"]
    assert vector[2:4].tolist() == [1,0]
    model = fit_offset(rows)
    model.coefficients[:] = 0
    model.intercept = 0
    assert model.predict_proba(rows) == pytest.approx([r["market_probability"] for r in rows])
    path = tmp_path / "m13u.joblib"
    joblib.dump(model,path)
    restored = joblib.load(path)
    assert restored.predict_proba(rows) == pytest.approx(model.predict_proba(rows))
    assert restored.feature_names == U_FEATURES


def test_replay_builds_whole_kickoff_before_update(monkeypatch):
    events=[]
    def build(_state,target):
        events.append(("build",target.match_id))
        return np.asarray([target.match_id])
    monkeypatch.setattr(btts_m13.ContextFeatureState,"build",build)
    class State:
        def is_eligible(self,target): return False
        def update(self,target): events.append(("update",target.match_id))
    kickoff=datetime(2026,9,15,12,tzinfo=timezone.utc)
    targets=[SimpleNamespace(match_id=i,kickoff=kickoff) for i in (1,2)]
    output=replay_feature_rows(targets,{1,2},State())
    assert set(output)=={1,2}
    assert events==[("build",1),("build",2),("update",1),("update",2)]


def test_time_split_and_kyiv_local_date():
    rows=[row(1,kickoff="2026-09-14T23:59:59+00:00"),
          row(2,kickoff="2026-09-15T00:00:00+00:00")]
    train,valid=time_split(rows)
    assert [r["match_id"] for r in train]==[1]
    assert [r["match_id"] for r in valid]==[2]
    with pytest.raises(ValueError,match="overlap"):
        time_split([rows[0],{**rows[1],"match_id":1}])
    assert local_day("2026-09-15T22:30:00+00:00")=="2026-09-16"


def test_hash_guards_and_deterministic_gzip(tmp_path):
    inventory=tmp_path/"inventory.jsonl.gz"
    payload=dict(match_id=1,market_family="BTTS",phase="historical",pre_match_valid=True,
                 outcome="YES",line=None,median_odds=1.8,kickoff="2026-09-15T12:00:00+00:00")
    write_gzip_jsonl(inventory,[payload])
    report=tmp_path/"market_universe_audit.json"
    report.write_text("{}")
    manifest=tmp_path/"manifest.json"
    manifest.write_text(json.dumps(dict(experiment="market_universe_audit_v1",
        source_model="predictions.ApiFootballOddsSnapshot.raw_data",
        artifact_sha256={"normalized_market_inventory.jsonl.gz":sha256(inventory),
                         "market_universe_audit.json":sha256(report)})))
    assert read_inventory(inventory,manifest)[0]==[payload]
    second=tmp_path/"again.gz"
    write_gzip_jsonl(second,[payload])
    assert inventory.read_bytes()==second.read_bytes()
    inventory.write_bytes(inventory.read_bytes()+b"changed")
    with pytest.raises(ValueError,match="inventory hash"):
        read_inventory(inventory,manifest)
    model=tmp_path/"frozen.joblib"
    model.write_bytes(b"model")
    verify_model_hash(dict(path=str(model),sha256=sha256(model)))
    with pytest.raises(ValueError,match="hash mismatch"):
        verify_model_hash(dict(path=str(model),sha256="bad"))
