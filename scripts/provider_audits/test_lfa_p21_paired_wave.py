import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lfa_p21_paired_wave as p21
import lfa_p20_paired_pilot as p20


class WaveTest(unittest.TestCase):
    def target(self, idx=0, core=True, mid=None):
        return dict(external_id=mid or f'team-{idx:012d}', canonical_id=1500+idx,
                    api_fixture_id=str(99000+idx), api_home_team_id='5', api_away_team_id='6',
                    lfa_home_id='lfaHOME45678',lfa_away_id='lfaAWAY45678',
                    canonical_kickoff_utc='2026-10-09T10:00:00+00:00',
                    canonical_score_at_pilot=[2,0], research_bucket=['P10_ORIGINAL','P13_ALIAS','P13_STRONG','P10_GROUP'][idx%4],
                    league_key=f'league-{idx%18}',api_raw_core=core)

    def docs(self,t):
        lfa={'success':True,'data':{'match_id':t['external_id'],
             'match_date':'2026-10-09 10:00:00','stale':False,
             'header':{'home':{'id':t['lfa_home_id'],'score':'2'},
                       'away':{'id':t['lfa_away_id'],'score':'0'}},
             'stats':[{'label':'Total Shots','home':14,'away':9},
                      {'label':'Shots on Target','home':6,'away':3},
                      {'label':'Corners','home':7,'away':5},
                      {'label':'Possession','home':'56%','away':'44%'}]}}
        api={'parameters':{'fixture':t['api_fixture_id']},'errors':[],
             'results':2,'response':[
                 {'team':{'id':5},'statistics':[{'type':'Total Shots','value':14},
                     {'type':'Shots on Goal','value':6},
                     {'type':'Corner Kicks','value':7},
                     {'type':'Ball Possession','value':'56%'}]},
                 {'team':{'id':6},'statistics':[{'type':'Total Shots','value':9},
                     {'type':'Shots on Goal','value':3},
                     {'type':'Corner Kicks','value':5},
                     {'type':'Ball Possession','value':'44%'}]}
             ]}
        return lfa,api

    def receipts(self, t, api_empty=False):
        lfa,api=self.docs(t)
        if api_empty: api={'parameters':{'fixture':t['api_fixture_id']},'errors':[],
                           'results':0,'response':[]}
        utc=datetime(2026,10,10,10,0,tzinfo=timezone.utc).isoformat()
        def r(doc):
            return {'error':None,'payload':doc,'payload_sha256':p20.sha(doc),'fetched_at_utc':utc}
        return r(lfa),r(api)

    def test_balanced_no_reused_match(self):
        prev=[self.target(i, i%2==0) for i in range(8)]
        others=[self.target(i, i%2==0) for i in range(8,44)]
        chosen=p21.select_wave(prev+others,prev)
        self.assertEqual(len(chosen),12)
        self.assertEqual(sum(x['api_raw_core'] for x in chosen),6)
        self.assertTrue({x['external_id'] for x in chosen}.isdisjoint({x['external_id'] for x in prev}))
        self.assertEqual(len({x['external_id'] for x in chosen}),12)

    def test_insufficient_stops(self):
        xs=[self.target(i,True) for i in range(20)]
        with self.assertRaises(ValueError): p21.select_wave(xs,[],12)

    def test_pairs_all_equal(self):
        t=self.target()
        l,a=self.receipts(t)
        r=p21.assess_pair(t,l,a)
        self.assertEqual(r['status'],'VALID_RESEARCH_PAIR')
        self.assertTrue(r['lfa_core'] and r['api_core'])
        self.assertEqual(r['comparison_values'],8)
        self.assertEqual(r['exact_values'],8)

    def test_empty_api_valid_lfa_only(self):
        t=self.target()
        l,a=self.receipts(t,api_empty=True)
        r=p21.assess_pair(t,l,a)
        self.assertEqual(r['status'],'VALID_RESEARCH_PAIR')
        self.assertTrue(r['lfa_core'])
        self.assertFalse(r['api_core'])

    def test_wrong_lfa_team_quarantines(self):
        t=self.target()
        l,a=self.receipts(t)
        l['payload']['data']['header']['home']['id']='bad'
        l['payload_sha256']=p20.sha(l['payload'])
        self.assertEqual(p21.assess_pair(t,l,a)['status'],'QUARANTINE')

    def test_checksum_catches_tamper(self):
        t=self.target()
        l,a=self.receipts(t)
        l['payload']['data']['stale']=True
        with self.assertRaises(ValueError): p21.assess_pair(t,l,a)

    def test_time_expired_quarantine(self):
        t=self.target(); l,a=self.receipts(t)
        a['fetched_at_utc']='2026-10-10T11:00:00+00:00'
        self.assertEqual(p21.assess_pair(t,l,a)['status'],'QUARANTINE')

    def test_numeric_difference_detected(self):
        t=self.target(); l,a=self.receipts(t)
        a['payload']['response'][0]['statistics'][0]['value']=20
        a['payload_sha256']=p20.sha(a['payload'])
        r=p21.assess_pair(t,l,a)
        self.assertEqual(r['comparison_values'],8)
        self.assertEqual(r['exact_values'],7)
        self.assertEqual(len(r['outliers']),1)

    def test_no_http_on_report(self):
        t=self.target()
        with tempfile.TemporaryDirectory() as d:
            with patch.object(p21,'RUN',Path(d)):
                output=StringIO()
                with redirect_stdout(output):
                    r=p21.report({'targets':[t],'p20_pilot_sha256':'old','wave_sha256':'new'})
                self.assertEqual(r['counts']['NO_PAIR'],1)
                self.assertEqual(len(list((Path(d)/'reports').glob('*.json'))),1)

    def test_p20_balance_and_receipt_integrity(self):
        old=[self.target(i, i%2==0) for i in range(8)]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            p20.write_once(root/'pilot_manifest.json',{
                'p19_cohort':p20.COHORT, 'targets':old,
                'pilot_sha256':p20.sha(old)})
            for i,t in enumerate(old):
                for src in ('LFA','API'):
                    body={'success':True,'fixture':t['api_fixture_id']}
                    rec={'source':src, 'external_id':t['external_id'],
                         'canonical_id':t['canonical_id'],'cohort_sha256':p20.COHORT,
                         'payload':body,'payload_sha256':p20.sha(body),
                         'fetched_at_utc':f'2026-10-10T10:00:{i:02d}+00:00'}
                    if src=='LFA':rec['credits_remaining']=437-i
                    p20.write_once(root/'receipts'/f"{t['external_id']}.{src.lower()}.json",rec)
            with patch.object(p21,'P20_DIR',root),patch.object(p20,'require_manifest',return_value={'targets':old}):
                p19,pilot=p21.validate_p20()
                self.assertEqual(len(p19['targets']),8)
                self.assertEqual(pilot['pilot_sha256'],p20.sha(old))

    def test_p20_wrong_final_balance_fail_closed(self):
        old=[self.target(i, i%2==0) for i in range(8)]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            p20.write_once(root/'pilot_manifest.json',{
                'p19_cohort':p20.COHORT,'targets':old,'pilot_sha256':p20.sha(old)})
            for i,t in enumerate(old):
                for src in ('LFA','API'):
                    body={'foo':'bar'}
                    rec={'source':src,'external_id':t['external_id'],'canonical_id':t['canonical_id'],
                         'cohort_sha256':p20.COHORT,'payload':body,'payload_sha256':p20.sha(body),
                         'fetched_at_utc':f'2026-10-10T10:00:{i:02d}+00:00'}
                    if src=='LFA':rec['credits_remaining']=436-i
                    p20.write_once(root/'receipts'/f"{t['external_id']}.{src.lower()}.json",rec)
            with patch.object(p21,'P20_DIR',root),patch.object(p20,'require_manifest',return_value={'targets':old}):
                with self.assertRaises(SystemExit):p21.validate_p20()

    def test_no_collect_without_explicit_cap(self):
        with patch.dict('os.environ',{'P21_MAX_PAIRS':'0'}):
            with self.assertRaises(SystemExit): p21.collect({'targets':[]})


if __name__=='__main__':
    unittest.main()
