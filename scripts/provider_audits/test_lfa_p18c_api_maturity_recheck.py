"""Offline unit tests for P18C; no Django, no network, no ledger writes."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).with_name('lfa_p18c_api_maturity_recheck.py')
spec = importlib.util.spec_from_file_location('p18c', SCRIPT)
p18 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p18)


def details():
    return {
        'match_date': '2026-10-09 10:00:00',
        'stats': [
            {'label':'Total Shots','home':12,'away':8},
            {'label':'Shots on Target','home':6,'away':3},
            {'label':'Corners','home':0,'away':5},
            {'label':'Possession','home':'55%','away':'45%'},
        ]
    }


def api_response(ids=(11,22), xg=False, miss=False):
    blocks = []
    for team_id in ids:
        stats = [
            {'type':'Total Shots','value':10},
            {'type':'Shots on Goal','value':4},
            {'type':'Corner Kicks','value':0},
            {'type':'Ball Possession','value':'50%'},
        ]
        if xg:
            stats.append({'type':'expected_goals','value':'1.1'})
        if miss:
            stats.pop()
        blocks.append({'team':{'id':team_id}, 'statistics':stats})
    return {'parameters':{'fixture':'123'}, 'response':blocks}


class P18CUnitTests(unittest.TestCase):
    def target(self):
        return {'api_fixture_id':'123', 'canonical_kickoff_utc':'2026-10-09T10:00:00+00:00'}

    def test_lfa_label_and_zero(self):
        pair=p18.lfa_pairs(details())
        self.assertEqual(pair['corners'], (0.0,5.0))
        self.assertTrue(all(x in pair for x in p18.CORE))

    def test_api_home_away_id_reverse_block_order(self):
        raw=api_response(ids=(22,11),xg=True)
        values, gate=p18.api_pairs(raw,11,22)
        self.assertEqual(gate,'TEAM_IDS_VERIFIED')
        self.assertEqual(values['corners'], (0.0,0.0))
        self.assertIn('expected_goals',values)

    def test_api_wrong_teams_rejected(self):
        values, gate=p18.api_pairs(api_response(ids=(11,33)),11,22)
        self.assertEqual(values,{})
        self.assertEqual(gate,'CANONICAL_TEAM_ID_MISMATCH')

    def test_api_single_side_rejected(self):
        values, gate=p18.api_pairs({'response':[{'team':{'id':11},'statistics':[]}]},11,22)
        self.assertEqual(values,{})
        self.assertEqual(gate,'NOT_TWO_BLOCKS')

    def test_api_partial_core_is_not_full(self):
        result=p18.receipt_summary(self.target(), details(), api_response(miss=True),('11','22'))
        self.assertEqual(result['status'],'API_TEAMS_VERIFIED')
        self.assertFalse(result['api_core'])
        self.assertTrue(result['potential_lfa_core_gain_if_api_incomplete'])

    def test_full_core_means_no_new_core_gain(self):
        result=p18.receipt_summary(self.target(), details(), api_response(xg=True),('11','22'))
        self.assertEqual(result['status'],'API_TEAMS_VERIFIED')
        self.assertTrue(result['api_core'])
        self.assertTrue(result['api_xg'])
        self.assertFalse(result['potential_lfa_core_gain_if_api_incomplete'])

    def test_api_fixture_mismatch(self):
        raw=api_response(); raw['parameters']['fixture']='124'
        r=p18.receipt_summary(self.target(),details(),raw,('11','22'))
        self.assertEqual(r['status'],'API_FIXTURE_PARAMETER_MISMATCH')

    def test_time_gap_rejected(self):
        d=details();d['match_date']='2026-10-10 10:00:00'
        r=p18.receipt_summary(self.target(),d,api_response(),('11','22'))
        self.assertEqual(r['status'],'LFA_TIME_UNVERIFIED')

    def test_explicit_time_zone_on_canonical(self):
        self.assertIsNone(p18.parse_date('2026-10-09 10:00:00'))
        self.assertIsNotNone(p18.parse_date('2026-10-09 10:00:00',naive_utc=True))

    def test_quota_guard_requires_ledger_not_default(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit):
                p18.quota_env_guard()

    def test_frozen_plan_rejects_unexpected_target(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/'plan.json'
            f.write_text(json.dumps({'p15_cohort_sha256':p18.FIXED_COHORT,
                                      'targets':[{'canonical_id':1}],'targets_sha256':'x'}))
            with patch.object(p18,'PLAN',f):
                with self.assertRaises(SystemExit):
                    p18.frozen_plan()

    def test_receipt_immutable(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/'a.json'
            p18.new_json(f, {'x':1})
            with self.assertRaises(FileExistsError):
                p18.new_json(f, {'x':2})
            self.assertEqual(p18.load(f),{'x':1})


if __name__ == '__main__':
    unittest.main()
