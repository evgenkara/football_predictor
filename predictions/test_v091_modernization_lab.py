import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from django.test import SimpleTestCase

from predictions.services.v091_modernization.lab import (
    MarketResidualModel, TwoStageDrawModel, audit_features, metrics,
    read_jsonl_gz, temporal_protocol, validate_probability_vector,
    validate_rows, write_jsonl_gz,
)


def rows(n=30, market=True):
    start=datetime(2026,1,1,tzinfo=timezone.utc); result=[]
    for i in range(n):
        kickoff=start+timedelta(days=i); actual=("H","D","A")[i%3]
        m={"p_home":.45,"p_draw":.30,"p_away":.25,"captured_at":(kickoff-timedelta(hours=25)).isoformat(),"entropy":1.06,"overround":1.05}
        result.append({"fixture_id":i+1,"kickoff":kickoff.isoformat(),"actual_class":actual,"p_home":.5,"p_draw":.25,"p_away":.25,
            "predicted_class":"H","confidence":.5,"generated_at":(kickoff-timedelta(hours=26)).isoformat(),"data_cutoff":(kickoff-timedelta(hours=26)).isoformat(),"market":m if market else None})
    return result


class V091ModernizationLabTests(SimpleTestCase):
    def test_probability_contract(self):
        self.assertEqual(validate_probability_vector((.2,.3,.5)),(.2,.3,.5))
        for bad in ((.2,.3,.4),(.2,float("nan"),.8),(-.1,.2,.9)):
            with self.assertRaises(ValueError): validate_probability_vector(bad)

    def test_duplicate_and_order_rejection(self):
        sample=rows(6); validate_rows(sample)
        duplicate=sample+[dict(sample[-1])]
        with self.assertRaisesRegex(ValueError,"duplicate"): validate_rows(duplicate)
        with self.assertRaisesRegex(ValueError,"chronologically"): validate_rows(list(reversed(sample)))

    def test_future_odds_and_postmatch_cutoff_rejected(self):
        sample=rows(6); sample[0]["market"]["captured_at"]=sample[0]["kickoff"]
        with self.assertRaisesRegex(ValueError,"future odds"): validate_rows(sample)
        sample=rows(6); sample[0]["data_cutoff"]=sample[0]["kickoff"]
        with self.assertRaisesRegex(ValueError,"data_cutoff"): validate_rows(sample)

    def test_leakage_fail_closed(self):
        value=audit_features(["home_elo","market_p_draw","final_score","prediction_correct"])
        self.assertFalse(value["passed"])
        self.assertEqual([r["classification"] for r in value["features"]],["SAFE_PREMATCH","SAFE_MARKET","FORBIDDEN","FORBIDDEN"])

    def test_temporal_splits_do_not_overlap_and_holdout_is_later(self):
        protocol=temporal_protocol(rows(20)); groups=[set(protocol[name]["dates"]) for name in ("development_train","development_validation","locked_holdout")]
        self.assertFalse(groups[0]&groups[1] or groups[0]&groups[2] or groups[1]&groups[2])
        self.assertLess(max(groups[1]),min(groups[2])); self.assertFalse(protocol["locked_holdout"]["opened"])

    def test_two_stage_normalization_and_draw_mass(self):
        sample=rows(30,False); model=TwoStageDrawModel().fit(sample); p=model.predict_proba(sample)
        self.assertTrue(np.all(np.isfinite(p))); self.assertTrue(np.allclose(p.sum(axis=1),1)); self.assertTrue(np.all(p[:,1]>=0))

    def test_market_model_and_core_missing_odds(self):
        sample=rows(30); model=MarketResidualModel().fit(sample); p=model.predict_proba(sample)
        self.assertTrue(np.allclose(p.sum(axis=1),1)); self.assertIsNotNone(metrics(rows(9,False)))

    def test_deterministic_export_and_metrics(self):
        sample=rows(12)
        with tempfile.TemporaryDirectory() as directory:
            one=Path(directory)/"one.gz"; two=Path(directory)/"two.gz"
            write_jsonl_gz(one,sample); write_jsonl_gz(two,sample)
            self.assertEqual(one.read_bytes(),two.read_bytes()); self.assertEqual(read_jsonl_gz(one),sample)
        self.assertEqual(metrics(sample),metrics(sample))

    def test_draw_contributions_and_reliability_reconcile(self):
        value=metrics(rows(12))
        self.assertGreaterEqual(value["draw_brier_contribution"],0)
        self.assertGreaterEqual(value["draw_binary_log_loss"],0)
        self.assertEqual(sum(item["n"] for item in value["p_draw_reliability_bins"]),12)
