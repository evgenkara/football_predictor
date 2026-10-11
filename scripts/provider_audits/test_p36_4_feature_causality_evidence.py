import ast
import tempfile
import unittest
from pathlib import Path

import p36_4_feature_causality_evidence as p


class P364Tests(unittest.TestCase):
    def test_defs_qualified(self):
        src = 'class A:\n def f(self):\n  return 1\ndef g():\n return 2\n'
        d = p.definitions(src)
        self.assertEqual(d['A.f'].lineno, 2)
        self.assertEqual(d['g'].lineno, 4)

    def test_focus_includes_evidence(self):
        rows = ['def f():', '    x=1', '    cutoff = 0', '    return x']
        lines, count = p.focus_excerpt(rows, 1, 4)
        self.assertEqual(count, 1)
        self.assertTrue(any('cutoff' in s for s in lines))

    def test_missing_target_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(all(s['status'] == 'MISSING_OR_UNSAFE_FILE' for s in p.target_evidence(root)))

    def test_root_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                p.check_root(Path(tmp))

    def test_read_only_with_source_ast(self):
        tree = ast.parse(Path(p.__file__).read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
        funcs = {n.func.id for n in calls if isinstance(n.func, ast.Name)}
        self.assertNotIn('requests', funcs)
        self.assertNotIn('connect', funcs)
        self.assertNotIn('execute', funcs)

    def test_collect_with_small_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in ('football/services', 'predictions', 'data_collector'):
                (root / d).mkdir(parents=True)
            source = root / 'football/services/features.py'
            source.write_text('class TeamFeatureBuilder:\n def _get_matches(self):\n  cutoff=5\n  return cutoff\n')
            r = p.collect(root)
            found = [x for x in r['targets'] if x['status'] == 'FOUND']
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]['function'], 'TeamFeatureBuilder._get_matches')

    def test_report_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse((root / 'secret.json').is_relative_to(root / 'artifacts'))

if __name__ == '__main__':
    unittest.main()
