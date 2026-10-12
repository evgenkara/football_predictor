import copy
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lfa_p20_paired_pilot as p20
import lfa_p22_discrepancy_forensics as p22


class P22Tests(unittest.TestCase):
    def target(self):
        return {
            'external_id': 'sample-000000012', 'canonical_id': 123456,
            'api_fixture_id': '112233', 'api_home_team_id': '17', 'api_away_team_id': '19',
            'lfa_home_id': 'lh-0123456789', 'lfa_away_id': 'la-0123456789',
            'canonical_kickoff_utc': '2026-10-09T10:00:00+00:00',
            'canonical_score_at_pilot': [2,1], 'research_bucket': 'P13_STRONG',
            'league_key': 'test-league', 'api_raw_core': True,
        }

    def docs(self):
        t = self.target()
        lfa = {'success':True,'data': {'match_id':t['external_id'],
            'match_date':'2026-10-09 10:00:00', 'stale': False,
            'header':{'home':{'id':t['lfa_home_id'],'score':'2'},
                      'away':{'id':t['lfa_away_id'],'score':'1'}},
            'stats':[
                {'label':'Total Shots','home':12,'away':10},
                {'label':'Shots on Target','home':5,'away':3},
                {'label':'Corners','home':6,'away':4},
                {'label':'Possession','home':'55%','away':'45%'},
            ]}}
        api = {'parameters':{'fixture':t['api_fixture_id']},'errors':[], 'results':2,
               'response':[
                   {'team':{'id':17},'statistics':[
                       {'type':'Total Shots','value':12},
                       {'type':'Shots on Goal','value':5},
                       {'type':'Corner Kicks','value':6},
                       {'type':'Ball Possession','value':'55%'},
                   ]},
                   {'team':{'id':19},'statistics':[
                       {'type':'Total Shots','value':10},
                       {'type':'Shots on Goal','value':3},
                       {'type':'Corner Kicks','value':4},
                       {'type':'Ball Possession','value':'45%'},
                   ]},
               ]}
        return lfa,api

    @staticmethod
    def receipt(data):
        return {'payload':data,'payload_sha256':p20.sha(data),
                'error':None,'fetched_at_utc':'2026-10-10T10:00:00+00:00'}

    def test_full_agreement(self):
        l,a=self.docs()
        r=p22.audit_one(self.target(),self.receipt(l),self.receipt(a),'P21')
        self.assertEqual(r['category'],'BOTH_CORE')
        self.assertEqual(r['exact_values'],8)
        self.assertEqual(r['disagreements'],[])

    def test_named_semantics(self):
        l,a=self.docs()
        t=self.target()
        result=p22.raw_labels(l,a,t['api_home_team_id'],t['api_away_team_id'],'shots_on_target')
        self.assertEqual(result['lfa'],['Shots on Target'])
        self.assertEqual(result['api']['home'],['Shots on Goal'])

    def test_small_diff_within_tolerance(self):
        self.assertEqual(p22.classify_difference('shots',12,10),'WITHIN_TOLERANCE')
        self.assertEqual(p22.classify_difference('possession',54,51),'WITHIN_TOLERANCE')

    def test_large_diff_outside_tolerance(self):
        self.assertEqual(p22.classify_difference('shots_on_target',1,3),'OUTSIDE_TOLERANCE')
        self.assertEqual(p22.classify_difference('corners',0,3),'OUTSIDE_TOLERANCE')

    def test_exact(self):
        self.assertEqual(p22.classify_difference('possession',50,50),'EXACT')

    def test_multiple_outliers_and_aggregate(self):
        l,a=self.docs()
        a['response'][0]['statistics'][0]['value']=20
        a['response'][1]['statistics'][3]['value']='49%'
        r=p22.audit_one(self.target(),self.receipt(l),self.receipt(a),'P21')
        self.assertEqual(r['matched_values'],8)
        self.assertEqual(r['exact_values'],6)
        self.assertEqual(r['outside_tolerance'],2)
        totals,fields,outliers=p22.summarize([r])
        self.assertEqual(totals['COMPARED_VALUES'],8)
        self.assertEqual(totals['OUTSIDE_TOLERANCE'],2)
        self.assertEqual(len(outliers),2)

    def test_partial_lfa_api_only(self):
        l,a=self.docs()
        l['data']['stats']=l['data']['stats'][:1]
        r=p22.audit_one(self.target(),self.receipt(l),self.receipt(a),'P21')
        self.assertEqual(r['category'],'API_ONLY')
        self.assertEqual(r['matched_values'],2)

    def test_api_confirmed_empty(self):
        l,a=self.docs()
        a['response']=[]; a['results']=0
        r=p22.audit_one(self.target(),self.receipt(l),self.receipt(a),'P21')
        self.assertEqual(r['category'],'LFA_ONLY')
        self.assertEqual(r['matched_values'],0)

    def test_corrupt_receipt_refused(self):
        l,a=self.docs()
        lr=self.receipt(l)
        lr['payload']['data']['stale']=True
        with self.assertRaises(ValueError):
            p22.audit_one(self.target(),lr,self.receipt(a),'P21')

    def test_wrong_team_refused(self):
        l,a=self.docs()
        l['data']['header']['home']['id']='wrong'
        with self.assertRaises(SystemExit):
            p22.audit_one(self.target(),self.receipt(l),self.receipt(a),'P21')

    def test_sanity_flags(self):
        l,a=self.docs()
        l['data']['stats'][1]['home']=15
        result=p22.audit_one(self.target(),self.receipt(l),self.receipt(a),'P21')
        self.assertIn('HOME_SOT_EXCEEDS_SHOTS',result['lfa_sanity'])


if __name__=='__main__':
    unittest.main()
