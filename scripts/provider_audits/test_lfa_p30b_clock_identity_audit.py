import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lfa_p30_one_paid_decision as p30
import lfa_p30b_clock_identity_audit as p30b


def wr(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf-8')

class AuditTests(unittest.TestCase):
    def test_aligned(self):
        cls, delta=p30b.clock_classification('2026-10-10T13:30:00','2026-10-10 13:30:00')
        self.assertEqual(cls,'ALIGNED');self.assertEqual(delta,0)

    def test_shift_plus_minus_one_day(self):
        self.assertEqual(p30b.clock_classification('2026-10-10T13:30:00','2026-10-11 13:30:00')[0], 'DAY_SHIFT_24H_REVIEW')
        self.assertEqual(p30b.clock_classification('2026-10-10T13:30:00','2026-10-09 13:30:00')[0], 'DAY_SHIFT_24H_REVIEW')

    def test_real_clock_displacement(self):
        self.assertEqual(p30b.clock_classification('2026-10-10T13:30:00','2026-10-10 14:30:00')[0],'OTHER_CLOCK_CONFLICT')

    def test_invalid_time(self):
        self.assertEqual(p30b.clock_classification('BAD','2026-10-10 13:30:00')[0],'MISSING_OR_INVALID_TIME')

    def test_candidate_categories(self):
        self.assertEqual(p30b.candidate_category('a',{'a':{}},{}),'P10_PRIOR_CANDIDATE')
        self.assertEqual(p30b.candidate_category('a',{}, {'a':{}}),'P13_PRIOR_CANDIDATE')
        self.assertEqual(p30b.candidate_category('a',{}, {}),'NOT_IN_PRIOR_P10_P13_INVENTORY')

    def fixture(self, root, source):
        target={'kind':'detail','key':'test-match','id':'test-match','stratum':'RANDOM',
                'calendar_day':'2026-10-10','kickoff':'13:30:00','league_name':'Test League',
                'home_id':'11','away_id':'22','home_score':1,'away_score':0}
        with patch.object(p30b,'EXPECTED_PLAN_SHA256',p30.sha([target])):
            manifest={'targets':[target], 'plan_sha256':p30.sha([target]),'seed':p30.SEED}
            wr(root/'manifest.json',manifest)
            payload={'success':True,'data':{'match_id':'test-match','match_date':'2026-10-11 13:30:00',
                'header':{'home':{'id':'11','score':1},'away':{'id':'22','score':0}},
                'stats':[{'label':z,'home':'10','away':'9'} for z in ['Total Shots','Shots on Target','Possession','Corners']]}}
            wr(root/'attempts/detail_test-match.json',{'plan_sha256':p30.sha([target]),'target':target})
            wr(root/'receipts/detail_test-match.json',{'plan_sha256':p30.sha([target]),'target':target,
                'status':200,'payload':payload,'payload_sha256':p30.sha(payload),'credits_remaining':417})
            wr(source/'lfa_p10_group_aware.json',{'rows':[]})
            wr(source/'lfa_p13_calendar_alias.json',{'new_candidates':[]})
            return p30b.audit(root,source)

    def test_single_receipt_audit_and_day_shift(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'p30';source=Path(td)/'p0'
            r=self.fixture(root,source)
            self.assertEqual(r['summary']['CLOCK_DAY_SHIFT_24H_REVIEW'],1)
            self.assertEqual(r['summary']['NOT_IN_PRIOR_P10_P13_INVENTORY'],1)
            self.assertEqual(r['summary']['CORE_FOUR'],1)
            self.assertEqual(r['observed_balance'],417)
            self.assertEqual(r['exceptions'][0]['signed_minutes'],1440)

    def test_detect_tampering(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'p30';source=Path(td)/'p0'
            wr(root/'manifest.json',{'seed':p30.SEED,'plan_sha256':'WRONG','targets':[]})
            with self.assertRaises(ValueError):
                p30b.audit(root,source)

if __name__=='__main__':unittest.main()
