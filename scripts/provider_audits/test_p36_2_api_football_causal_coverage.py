"""Offline, zero-DB/HTTP tests of P36.2 SQL and gates."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parent))
import p36_2_api_football_causal_coverage as a

class P362Tests(unittest.TestCase):
    def test_boundaries(self):
        for n in (1,14,30): self.assertEqual(a.bounded_days(n),n)
        for n in (0,31,-1,True,3.2,'14'):
            with self.assertRaises(ValueError): a.bounded_days(n)
    def test_status_requires_status_column(self):
        with self.assertRaises(ValueError): a.status_query({'football_match':['id','start_timestamp']})
    def test_status_no_links(self):
        q=a.status_query({'football_match':['id','start_timestamp','status']})
        self.assertIn('NULL::bigint',q)
        self.assertIn('GROUP BY m.status',q)
    def test_status_includes_link(self):
        q=a.status_query({'football_match':['id','start_timestamp','status'],
                          'football_externalmatchid':['provider','match_id']})
        self.assertIn("provider='api_football'",q)
    def test_queries_reject_arbitrary_table(self):
        with self.assertRaises(ValueError): a.snapshot_coverage_query('football_match',['captured_at','match_id'])
    def test_snapshot_requires_explicit_capture_and_match_id(self):
        with self.assertRaises(ValueError):a.snapshot_coverage_query(a.TABLES[0],['created_at','match_id'])
        with self.assertRaises(ValueError):a.snapshot_coverage_query(a.TABLES[0],['captured_at'])
    def test_cutoff_uses_exact_before_and_fresh_windows(self):
        q=a.snapshot_coverage_query(a.TABLES[0],['match_id','captured_at'],14)
        for minutes in ('1440','360','60','30','15'):
            self.assertIn("interval '"+minutes+" minutes'",q)
        self.assertIn('eligible_t24',q)
        self.assertIn('fresh_t15',q)
        self.assertIn('GROUP BY s.match_id',q)
        self.assertNotIn('created_at',q)
        self.assertIn("interval '21 days'",q)
    def test_snapshot_cohort_join(self):
        q=a.snapshot_coverage_query(a.TABLES[1],['match_id','captured_at'])
        self.assertIn('JOIN cohort c ON c.id=s.match_id',q)
    def test_raw_pairs_bounded(self):
        q=a.raw_coupling_query(14)
        self.assertIn("r.provider='api_football'",q)
        self.assertIn('pairs_fetched_within_5_seconds',q)
        self.assertIn("interval '14 days'",q)
    def test_no_transport_or_django(self):
        body=Path(a.__file__).read_text()
        self.assertNotIn('import requests',body)
        self.assertNotIn('import django',body)
        self.assertNotIn('client.get(',body)
    def test_collect_failclosed_db(self):
        with patch.object(a.p0,'db_metadata',side_effect=RuntimeError('no db')):
            with self.assertRaises(RuntimeError):a.collect(14)
    def test_collect_aggregates(self):
        meta={'football_match':['id','start_timestamp','status'],
             'football_rawmatchdata':['match_id','provider','data_type','created_at','fetched_at'],
             **{t:['match_id','captured_at'] for t in a.TABLES}}
        with patch.object(a.p0,'db_metadata',return_value=meta),patch.object(a.p0,'db_json',return_value=[{'sample':1}]) as mocked:
            r=a.collect(14)
            self.assertEqual(r['audit'],'P36.2')
            self.assertEqual(len(r['snapshots']),3)
            self.assertEqual(mocked.call_count,5)

if __name__=='__main__': unittest.main()
