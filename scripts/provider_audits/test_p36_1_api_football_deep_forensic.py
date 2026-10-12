import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p36_1_api_football_deep_forensic as d


class P361Tests(unittest.TestCase):
    def test_lifecycle_bounded(self):
        q = d.raw_lifecycle_sql(14)
        self.assertIn("interval '14 days'", q)
        self.assertIn('created_pre_fetched_post', q)

    def test_lineup_shape_includes_startxi(self):
        q = d.lineup_shape_sql()
        self.assertIn('startXI', q)
        self.assertIn('full_11x2', q)

    def test_invalid_days(self):
        for bad in [0, 31, -1]:
            with self.assertRaises(AssertionError):
                d.raw_lifecycle_sql(bad)
            with self.assertRaises(AssertionError):
                d.lineup_shape_sql(bad)

    def test_requires_capture_column(self):
        q, s = d.snapshot_sql('predictions_apifootballoddssnapshot', ['id','match_id'])
        self.assertFalse(q)
        self.assertEqual(s, 'NO_IMMUTABLE_CAPTURE_COLUMN_CONFIRMED')

    def test_match_column_optional(self):
        q, s = d.snapshot_sql('predictions_apifootballoddssnapshot', ['id','captured_at'])
        self.assertEqual(s,'OK')
        self.assertNotIn('m.start_timestamp',q)
        self.assertIn('captured_at',q)

    def test_snapshot_timing_not_created_at(self):
        q, s = d.snapshot_sql('predictions_apifootballoddssnapshot', ['id','created_at','captured_at','match_id'])
        self.assertEqual(s,'OK')
        self.assertIn('unique_pre_kickoff_matches',q)
        self.assertNotIn('s."created_at"',q)

    def test_reject_unknown_table(self):
        with self.assertRaises(ValueError):
            d.snapshot_sql('football_match', ['id','captured_at'])

    def test_table_columns(self):
        self.assertTrue(d.table_columns({'t':['x','y']}, 't', {'x'}))
        self.assertFalse(d.table_columns({'t':['x']}, 't', {'y'}))

    def test_shadow_receipts_without_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            r=d.shadow_receipt_summary(Path(tmp))
            self.assertEqual(r['count'],0)

    def test_no_transport_or_django_import(self):
        source=Path(d.__file__).read_text()
        self.assertNotIn('requests.get(',source)
        self.assertNotIn('import django',source)
        self.assertNotIn('requests.post(',source)


if __name__ == '__main__':
    unittest.main()
