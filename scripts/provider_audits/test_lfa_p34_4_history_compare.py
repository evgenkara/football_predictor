import unittest
from datetime import datetime, timezone
from lfa_p34_4_history_compare import parse_score, label, snapshot_rows, dates_sql, match_candidates


def sim(a,b):
    return 1.0 if a==b else 0.0

class P344Tests(unittest.TestCase):
    def test_scores(self):
        self.assertEqual(parse_score('2 - 1'),(2,1))
        self.assertEqual(parse_score('0:0'),(0,0))
        self.assertIsNone(parse_score('2-1 pens 5-4'))
    def test_name_dict(self):
        self.assertEqual(label({'name':'Team X'}),'Team X')
    def test_dedupe_across_categories(self):
        entry={'date':'2026-10-03','home':{'name':'A'},'away':{'name':'B'},'score':'1-2'}
        rows,count=snapshot_rows({'home_form':[entry], 'away_form':[],'h2h':[entry]}, '2026-10-10T18:33:00+00:00')
        self.assertEqual((len(rows),count),(1,2))
        self.assertEqual(rows[0]['categories'],['home_form','h2h'])
    def test_future_history_rejected(self):
        entry={'date':'2026-10-10','home':{'name':'A'},'away':{'name':'B'},'score':'1-2'}
        with self.assertRaises(ValueError):
            snapshot_rows({'home_form':[entry], 'away_form':[],'h2h':[]}, '2026-10-10T18:33:00+00:00')
    def test_dates_bounded(self):
        s=dates_sql(['2026-10-03','2026-10-03'])
        self.assertEqual(s.count('m.start_timestamp >='),1)
    def test_name_score_matches_as_candidate_only(self):
        item={'date':'2026-10-03','home':'A','away':'B','lfa_score':'1-2','parsed_score':[1,2], 'categories':['h2h'], 'fingerprint_sha256':'x'}
        canonical=[{'id':8,'kickoff':'2026-10-03T19:00:00+00:00','home':'A','away':'B','home_score':1,'away_score':2,'created_at':'2026-10-03'}]
        rows,counts=match_candidates([item],canonical,sim)
        self.assertEqual(counts,{'SINGLE_NAMES_DATE_SCORE_CANDIDATE':1})
        self.assertIs(rows[0]['identity_verified'],False)
    def test_wrong_score_not_strong(self):
        item={'date':'2026-10-03','home':'A','away':'B','lfa_score':'1-2','parsed_score':[1,2],'categories':[], 'fingerprint_sha256':'x'}
        canonical=[{'id':8,'kickoff':'2026-10-03T19:00:00+00:00','home':'A','away':'B','home_score':0,'away_score':2,'created_at':'2026-10-03'}]
        rows,counts=match_candidates([item],canonical,sim)
        self.assertEqual(counts,{'NAMES_DATE_FOUND_SCORE_UNCONFIRMED':1})

if __name__=='__main__':
    unittest.main()
