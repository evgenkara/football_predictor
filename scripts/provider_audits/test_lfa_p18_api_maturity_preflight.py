import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

mod_file = Path(__file__).with_name('lfa_p18_api_maturity_preflight.py')
spec = importlib.util.spec_from_file_location('lfa_p18_api_maturity_preflight', mod_file)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class P18ASafetyTests(unittest.TestCase):
    def test_hash_order_invariant_for_dictionary(self):
        self.assertEqual(mod.canonical_hash({'b': 2, 'a': [1]}),
                         mod.canonical_hash({'a': [1], 'b': 2}))

    def test_plan_is_immutable_and_replay_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'p18.json'
            obj = {'targets_sha256': 'aa', 'targets': [{'x': 1}]}
            self.assertTrue(mod.atomic_write_once(p, obj))
            self.assertFalse(mod.atomic_write_once(p, obj))
            self.assertEqual(json.loads(p.read_text())['targets'], [{'x': 1}])

    def test_plan_cannot_be_overwritten_with_changed_cohort(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'p18.json'
            mod.atomic_write_once(p, {'targets_sha256': 'aa'})
            with self.assertRaises(SystemExit):
                mod.atomic_write_once(p, {'targets_sha256': 'bb'})
            self.assertEqual(json.loads(p.read_text())['targets_sha256'], 'aa')

    def test_method_ast_extraction(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'client.py'
            p.write_text('class ApiFootballClient:\n    def get_fixture_statistics(self, id):\n        return id\n')
            txt = mod.source_for_method(p, 'ApiFootballClient', 'get_fixture_statistics')
            self.assertIn('def get_fixture_statistics', txt)
            self.assertIsNone(mod.source_for_method(p, 'Other', 'get_fixture_statistics'))

    def test_only_numeric_api_fixture_ids(self):
        self.assertTrue(mod.ID_RE.fullmatch('1506184'))
        for val in ('', '../secret', 'abc', '-1', '100 100'):
            self.assertIsNone(mod.ID_RE.fullmatch(val))

if __name__ == '__main__':
    unittest.main()
