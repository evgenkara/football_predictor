"""P36.3 unit tests: no repo/db/network dependencies."""
import ast
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import p36_3_api_football_feature_lineage as p


class P363Tests(unittest.TestCase):
    def test_sources_and_sql_tables(self):
        tokens = {'ApiFootballOddsSnapshot', 'select * from football_rawmatchdata', 'foo'}
        self.assertEqual(p.detect_sources(tokens), ['ApiFootballOddsSnapshot', 'RawMatchData'])
    def test_ignores_comments(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / 'predictions' / 'a.py'
            f.parent.mkdir()
            f.write_text('def load():\n    # RawMatchData\n    return 1\n')
            sites, errors = p.scan_source(f, root)
            self.assertFalse(errors)
            self.assertEqual(sites, [])
    def test_detects_candidate_and_missing_cutoff(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / 'predictions' / 'features.py'
            f.parent.mkdir()
            f.write_text('def build():\n    return RawMatchData.objects.all()\n')
            sites, _ = p.scan_source(f, root)
            self.assertEqual(len(sites), 1)
            self.assertEqual(sites[0]['classification'], 'NO_EXPLICIT_CUTOFF_SIGNAL_IN_SCOPE')
    def test_cutoff_signal_not_certification(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / 'predictions' / 'features.py'
            f.parent.mkdir()
            f.write_text('def build(cutoff):\n    return ApiFootballOddsSnapshot.objects.filter(captured_at__lte=cutoff)\n')
            sites, _ = p.scan_source(f, root)
            self.assertEqual(sites[0]['classification'], 'CUTOFF_SIGNAL_REQUIRES_RUNTIME_VALIDATION')
            self.assertIn('captured_at__lte', sites[0]['cutoff_tokens'])
    def test_nested_scope_not_double_counted(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / 'predictions' / 'features.py'
            f.parent.mkdir()
            f.write_text('def outer():\n    def inner():\n        return RawMatchData.objects.all()\n    return inner()\n')
            sites, _ = p.scan_source(f, root)
            self.assertEqual(len(sites), 1)
            self.assertEqual(sites[0]['function'], 'outer.inner')
    def test_syntax_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / 'predictions' / 'features.py'
            f.parent.mkdir()
            f.write_text('def broken(:\n')
            _, errors = p.scan_source(f, root)
            self.assertEqual(len(errors), 1)
    def test_validates_root(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError): p.root_check(Path(d))
    def test_excludes_tests_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'football').mkdir()
            (root / 'data_collector').mkdir()
            (root / 'predictions').mkdir()
            (root / 'predictions' / 'test_a.py').write_text('def x():\n return RawMatchData\n')
            (root / 'predictions' / 'a.py').write_text('def x():\n return RawMatchData\n')
            self.assertEqual(len(list(p.files(root))), 1)
    def test_collect_static_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'football').mkdir()
            (root / 'data_collector').mkdir()
            (root / 'predictions').mkdir()
            (root / 'predictions' / 'a.py').write_text('def x():\n return RawMatchData\n')
            r = p.collect(root)
            self.assertEqual(r['safety']['db_connections'], 0)
            self.assertEqual(r['sites_total'], 1)
    def test_reject_large_top(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                p.main(['--top', '0'])


if __name__ == '__main__':
    unittest.main()
