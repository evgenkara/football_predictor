"""Tests real-source semantics without HTTP or a database."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import magicscore_link_api_football_receipts as m

class Tests(unittest.TestCase):
    def test_bulk_fixture_identity(self):
        payload = {'response':[{'fixture':{'id':123},'lineups':[1]},
                               {'fixture':{'id':456}}]}
        self.assertEqual(set(m.identify_fixtures({'endpoint':'fixtures'},payload)),{'123','456'})

    def test_direct_fixture_identity(self):
        self.assertEqual(set(m.identify_fixtures({
            'endpoint':'fixtures/statistics','parameters':{'fixture':'123'}},{})),{'123'})

    def test_malformed_ids_refused(self):
        self.assertEqual(m.identify_fixtures({
            'endpoint':'fixtures/lineups','parameters':{'fixture':'xY'}},{}),{})

    def test_compare_raw_synthetic_fixture_only(self):
        original = {'fixture':{'id':123},'teams':{'home':'a'},'statistics':[1]}
        raw = {'response':[{'fixture':{'id':123},'teams':{'home':'a'}}]}
        self.assertTrue(m.compare_current_raw(raw, original))
        self.assertFalse(m.compare_current_raw({'response':[]}, original))

    def test_unique_canonical_link_even_without_raw(self):
        obs={'request':{'endpoint':'fixtures'},'observed_at_utc':'2026-10-11T07:00:00+00:00',
             'body_sha256':'a'*64,'http_status':200}
        rows={'123':[{'canonical_match_id':1, 'current_status':'finished',
                      'current_kickoff_utc':'2026-10-11T08:00:00+00:00',
                      'current_raw':None,'current_raw_fetched_at':None}]}
        with patch.object(m, 'ROOT', Path('/tmp')):
            result=m.build_manifest(Path('/tmp/receipt.json.gz'),obs,
                   {'response':[{'fixture':{'id':123}}]},rows)
        self.assertEqual(result['links'][0]['mapping'],'UNIQUE')
        self.assertFalse(result['links'][0]['current_raw_exists'])

    def test_collision_denied(self):
        obs={'request':{'endpoint':'fixtures'},'observed_at_utc':'2026-10-11T07:00:00+00:00',
             'body_sha256':'a'*64,'http_status':200}
        rows={'123':[{'canonical_match_id':1}, {'canonical_match_id':2}]}
        with patch.object(m,'ROOT',Path('/tmp')):
            result=m.build_manifest(Path('/tmp/receipt.json.gz'),obs,
                   {'response':[{'fixture':{'id':123}}]},rows)
        self.assertEqual(result['links'][0]['mapping'],'AMBIGUOUS')

    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'receipt.identity.json'
            m.write_once(p,{'a':1})
            with self.assertRaises(FileExistsError):
                m.write_once(p,{'a':2})
            self.assertIn('1',p.read_text())

if __name__=='__main__':
    unittest.main()
