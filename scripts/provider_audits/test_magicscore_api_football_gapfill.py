import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import magicscore_api_football_gapfill as m

NOW=datetime(2026,10,11,12,tzinfo=timezone.utc)

class Tests(unittest.TestCase):
    def row(self,minutes,status='scheduled'):
        return {'id':1,'external_id':'123','kickoff':NOW+timedelta(minutes=minutes),
                'status':status,'has_statistics':False,'has_players':False,'has_events':False}
    def test_lineup_t30(self):
        self.assertEqual(m.eligible(self.row(35),NOW),[('LINEUPS_T30','fixtures/lineups')])
    def test_lineup_t15(self):
        self.assertEqual(m.eligible(self.row(20),NOW),[('LINEUPS_T15','fixtures/lineups')])
    def test_no_uncausal_lineup(self):
        self.assertEqual(m.eligible(self.row(14),NOW),[])
    def test_finished_stats(self):
        self.assertEqual(m.eligible(self.row(-50,'finished'),NOW)[0],('STATISTICS','fixtures/statistics'))
    def test_no_result_prediction_leak(self):
        self.assertEqual(m.eligible(self.row(20,'finished'),NOW),[])
    def test_nonempty_stats(self):
        x={'response':[{'statistics':[{'type':'x','value':3}]},{'statistics':[]}]}
        self.assertTrue(m.usable(x,'STATISTICS'))
    def test_skip_collision(self):
        with TemporaryDirectory() as tmp:
            a=self.row(35)
            b={**a,'id':2}
            self.assertIsNone(m.choose([a,b],Counter(),Path(tmp),NOW))
    def test_dedupe_attempt(self):
        with TemporaryDirectory() as tmp:
            a=self.row(35)
            (Path(tmp)/m.attempt_key(a,'LINEUPS_T30')).touch()
            self.assertIsNone(m.choose([a],Counter(),Path(tmp),NOW))
    def test_budget_total(self):
        self.assertEqual(sum(m.CATEGORY_CAP.values()),m.MAX_DAILY)

if __name__=='__main__':
    unittest.main()
