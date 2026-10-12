import sys
import unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import p36_5_causal_stats_shadow_gate as p


class TestP365(unittest.TestCase):
    def test_sql_scope_and_read_only_gateway(self):
        sql = p.sql_query()
        self.assertIn("s.provider='api_football'", sql)
        self.assertIn('h.raw_fetched < c.as_of', sql)
        self.assertIn('m.updated_at', sql)
        self.assertNotIn('UPDATE ', sql.upper())
        self.assertNotIn('DELETE ', sql.upper())

    def test_metadata_schema(self):
        vals = [dict(table=t, column=c) for t, cs in p.SCHEMA.items() for c in cs]
        with patch.object(p.p0, 'db_json', return_value=vals):
            self.assertIsNone(p.required_schema())

    def test_missing_schema_fails_closed(self):
        with patch.object(p.p0, 'db_json', return_value=[]):
            with self.assertRaisesRegex(RuntimeError, 'SCHEMA MISMATCH'):
                p.required_schema()

    def test_report_rejects_partial(self):
        with self.assertRaises(RuntimeError):
            p.report([{'label':'D1','finished_now_match_rows':1,'all_mutable_timestamps_pre_cutoff':0}])

    def test_report_cannot_certify_immutability(self):
        rows = [dict(label=k, finished_now_match_rows=10, all_mutable_timestamps_pre_cutoff=3) for k,_ in p.LABELS_DAYS]
        d = p.report(rows)
        self.assertIn('not IMMUTABLY_PROVEN', d['interpretation'])
        self.assertEqual(d['action'], 'SHADOW_ONLY_NO_FROZEN_MODEL_CHANGES')

    def test_invalid_counts_block(self):
        rows = [dict(label=k, finished_now_match_rows=2, all_mutable_timestamps_pre_cutoff=3) for k,_ in p.LABELS_DAYS]
        with self.assertRaises(RuntimeError):
            p.report(rows)

    def test_does_not_import_django_requests(self):
        source=Path(p.__file__).read_text()
        self.assertNotIn('import django', source)
        self.assertNotIn('import requests', source)
        self.assertNotIn('requests.get',source)


if __name__ == '__main__':
    unittest.main()
