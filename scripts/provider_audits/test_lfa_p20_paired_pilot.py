import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lfa_p20_paired_pilot as p


class TestPairedPilot(unittest.TestCase):
    def target(self, eid='abcDEf2345123', cid=100, baseline=False):
        return dict(external_id=eid, canonical_id=cid, api_fixture_id='12345',
                    api_home_team_id='5', api_away_team_id='6',
                    lfa_home_id='lfaHOME45678', lfa_away_id='lfaAWAY45678',
                    canonical_kickoff_utc='2026-10-09T10:00:00+00:00',
                    canonical_score_at_pilot=[2, 0], research_bucket='P10_ORIGINAL',
                    league_key=str(cid), api_raw_core=baseline)

    def lfa(self, t, kickoff='2026-10-09 10:00:00', score=(2,0)):
        return {'success': True, 'data': {
            'match_id':t['external_id'], 'match_date':kickoff, 'stale':False,
            'header':{'home':{'id':t['lfa_home_id'],'score':str(score[0])},
                      'away':{'id':t['lfa_away_id'],'score':str(score[1])}},
            'stats':[{'label':'Total Shots','home':15,'away':9},
                     {'label':'Shots on Target','home':6,'away':3},
                     {'label':'Corners','home':5,'away':4},
                     {'label':'Possession','home':'54%','away':'46%'}]}}

    def test_lfa_full_identity_pass(self):
        t=self.target(); self.assertEqual(p.lfa_gate(t,self.lfa(t)), 'RESEARCH_IDENTITY_VALIDATED')

    def test_lfa_wrong_match(self):
        t=self.target(); v=self.lfa(t); v['data']['match_id']='xyz'
        self.assertEqual(p.lfa_gate(t,v),'LFA_MATCH_ID_MISMATCH')

    def test_lfa_wrong_team(self):
        t=self.target(); v=self.lfa(t); v['data']['header']['home']['id']='other'
        self.assertEqual(p.lfa_gate(t,v),'LFA_TEAM_ID_MISMATCH')

    def test_lfa_wrong_time(self):
        t=self.target()
        self.assertEqual(p.lfa_gate(t,self.lfa(t,'2026-10-10 10:00:00')),'LFA_TIME_MISMATCH')

    def test_lfa_wrong_score(self):
        t=self.target(); self.assertEqual(p.lfa_gate(t,self.lfa(t,score=(1,0))),'LFA_SCORE_MISMATCH')

    def test_lfa_stale(self):
        t=self.target(); v=self.lfa(t); v['data']['stale']=True
        self.assertEqual(p.lfa_gate(t,v),'LFA_STALE')

    def test_valid_zero_api_empty(self):
        t=self.target()
        self.assertEqual(p.api_evaluation(t,{'parameters':{'fixture':'12345'},
            'errors':[], 'results':0,'response':[]}),('API_CONFIRMED_EMPTY',{}))

    def test_nonempty_wrong_api_fixture(self):
        t=self.target()
        self.assertEqual(p.api_evaluation(t,{'parameters':{'fixture':'54321'},
            'errors':[], 'results':0,'response':[]})[0],'API_FIXTURE_MISMATCH')

    def test_api_two_verified_teams(self):
        t=self.target()
        resp={'parameters':{'fixture':'12345'},'errors':[],'results':2,'response':[
            {'team':{'id':6},'statistics':[{'type':'Total Shots','value':10},
                                         {'type':'Corner Kicks','value':4}]},
            {'team':{'id':5},'statistics':[{'type':'Total Shots','value':15},
                                         {'type':'Corner Kicks','value':5}]}]}
        gate,stats=p.api_evaluation(t,resp)
        self.assertEqual(gate,'API_TEAMS_VERIFIED')
        self.assertEqual(stats['shots'],(15.,10.))
        self.assertEqual(stats['corners'],(5.,4.))

    def test_api_wrong_teams(self):
        t=self.target()
        gate,_=p.api_evaluation(t,{'response':[{'team':{'id':7},'statistics':[]},
                            {'team':{'id':6},'statistics':[]}],'errors':[]})
        self.assertEqual(gate,'API_UNVERIFIED_CANONICAL_TEAM_ID_MISMATCH')

    def test_explicit_utc_parse(self):
        self.assertIsNone(p.parse_date('2026-10-09 10:00:00'))
        self.assertEqual(p.parse_date('2026-10-09 10:00:00',naive_utc=True),
                         p.parse_date('2026-10-09T10:00:00Z'))

    def test_immutable_write(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/'receipt.json'
            p.write_once(f,{'ok':1})
            with self.assertRaises(FileExistsError): p.write_once(f,{'ok':2})
            self.assertEqual(p.load(f),{'ok':1})

    def test_pilot_balance_strata(self):
        rows=[]
        for i in range(24):
            t=self.target(eid=f'match-{'a' if i%2 else 'b'}-{i:04d}',cid=i,baseline=i%2==0)
            t['research_bucket']=['P10_GROUP','P10_ORIGINAL','P13_ALIAS','P13_STRONG'][i%4]
            rows.append(t)
        chosen=p.pilot_selection(rows)
        self.assertEqual(len(chosen),8)
        self.assertEqual(sum(bool(x['api_raw_core']) for x in chosen),4)
        self.assertEqual(len(set(x['external_id'] for x in chosen)),8)

    def test_report_valid_lfa_only_from_api_empty(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            t=self.target()
            fake=Path(d)/'run'
            now=datetime.now(timezone.utc)
            from contextlib import redirect_stdout
            from io import StringIO
            with patch.object(p,'RUN',fake):
                p.write_receipt(t,'LFA',self.lfa(t),now,now,None,437)
                p.write_receipt(t,'API',{'parameters':{'fixture':'12345'},
                                        'errors':[],'results':0,'response':[]},now,now)
                out=StringIO()
                with redirect_stdout(out): p.evaluate({'targets':[t], 'pilot_sha256':'hash'})
                reports=list((fake/'reports').glob('*.json'))
                self.assertEqual(len(reports),1)
                totals=p.load(reports[0])['counts']
                self.assertEqual(totals['VALID_PAIRS'],1)
                self.assertEqual(totals['LFA_ONLY'],1)
                self.assertEqual(totals['API_CONFIRMED_EMPTY'],1)

    def test_report_wrong_team_quarantined(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            t=self.target()
            now=datetime.now(timezone.utc)
            fake=Path(d)/'run'
            lfa=self.lfa(t); lfa['data']['header']['home']['id']='wrong'
            from contextlib import redirect_stdout
            from io import StringIO
            with patch.object(p,'RUN',fake):
                p.write_receipt(t,'LFA',lfa,now,now,None,437)
                p.write_receipt(t,'API',{'parameters':{'fixture':'12345'},
                                        'errors':[],'results':0,'response':[]},now,now)
                with redirect_stdout(StringIO()): p.evaluate({'targets':[t],'pilot_sha256':'hash'})
                report=list((fake/'reports').glob('*.json'))[0]
                totals=p.load(report)['counts']
                self.assertNotIn('VALID_PAIRS',totals)
                self.assertEqual(totals['QUARANTINE'],1)

    def test_balance_from_last_p15_receipt(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            folder=root/'p15_shadow_v1'/'details'
            folder.mkdir(parents=True)
            old={'success':True,'credits_remaining':438}
            with patch.object(p,'ROOT',root):
                p.write_once(folder/'id.json',{'response':old,'response_sha256':p.sha(old),
                   'fetched_at_utc':datetime.now(timezone.utc).isoformat()})
                self.assertEqual(p.lfa_balance_known(),438)

    def test_manifest_hash(self):
        t=self.target()
        self.assertNotEqual(p.sha([t]),p.sha([{**t,'canonical_id':101}]))

    def test_quota_without_config_fails(self):
        with patch.dict('os.environ',{},clear=True):
            with self.assertRaises(SystemExit): p.env_guard()

if __name__=='__main__':unittest.main()
