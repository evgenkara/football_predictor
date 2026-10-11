import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lfa_p30_one_paid_decision as p30

class P30Tests(unittest.TestCase):
    def test_finished(self):
        self.assertTrue(p30.finished({'status':{'status':'FT'}}))
        self.assertTrue(p30.finished({'status':{'state':'postgame'}}))
        self.assertFalse(p30.finished({'status':{'status':'live'}}))
    def test_stats_and_xg_label(self):
        data={'stats':[{'label':k,'home':a,'away':b} for k,a,b in [
              ('Total Shots','10','8'),('Shots on Target','3','2'),
              ('Corners','6','4'),('Possession','50','50'),
              ('Expected Goals (xG)','0.83','1.04')]]}
        self.assertEqual(p30.stat_coverage(data)[:3],(True,True,False))
        data['stats'][-1]['home']='0';data['stats'][-1]['away']='0'
        self.assertEqual(p30.stat_coverage(data)[:3],(True,False,True))
    def test_uniform_and_diverse_distinct(self):
        rows=[{'id':str(i),'league_id':str(i%20)} for i in range(180)]
        out=p30.sample_candidates(rows,100,20)
        self.assertEqual(len(out),120)
        self.assertEqual(len({r['id'] for r in out}),120)
        self.assertEqual(sum(r['stratum']=='RANDOM' for r in out),100)
        self.assertEqual(out,p30.sample_candidates(list(reversed(rows)),100,20))
    def test_time_naive_utc(self):
        self.assertEqual(p30.parse_time('2026-10-10T10:00:00').hour,10)
        self.assertIsNone(p30.parse_time('garbage'))
    def test_write_once_exclusive(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'x.json'
            p30.write_once(p,{'x':1})
            self.assertEqual(p30.load(p),{'x':1})
            with self.assertRaises(FileExistsError):p30.write_once(p,{'x':2})
    def test_population_filters_duplicate_and_prior(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            rows=[]
            for i in range(1723):
                rows.append({'id':str(i),'home':{'id':'H','name':'home','score':1},
                             'away':{'id':'A','name':'away','score':2},
                             'kickoff':'12:00','league':{'id':'1','name':'One'},
                             'status':{'status':'FT'}})
            doc={'data':{'timezone':'UTC','date':'2026-10-07','matches':rows}}
            (root/'07_matches.json').write_text(json.dumps(doc))
            with patch.object(p30,'ROOT',root),patch.object(p30,'prior_ids',return_value={'1'}):
                res,excl,n=p30.population(now=dt.datetime(2026,10,10,tzinfo=dt.timezone.utc))
            self.assertEqual(n,1723);self.assertEqual(len(res),1722)
            self.assertEqual(excl['PREVIOUSLY_TESTED'],1)
    def test_history_budget(self):
        self.assertEqual(p30.REQUEST_BUDGET,138)
        self.assertEqual(100+20+len(p30.HISTORY),130)
        self.assertGreater(p30.FROZEN_LFA_BALANCE-(100+20+len(p30.HISTORY)),p30.RESERVE)

if __name__=='__main__':unittest.main()
