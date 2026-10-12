import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODULE_PATH = Path(__file__).with_name('p36_api_football_full_audit.py')
spec = importlib.util.spec_from_file_location('p36_audit', MODULE_PATH)
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


class P36Tests(unittest.TestCase):
    def make_project(self, root):
        for sub in ('football', 'data_collector/api_football', 'scripts/provider_audits'):
            (root / sub).mkdir(parents=True, exist_ok=True)
        (root / 'data_collector/api_football/client.py').write_text('''
class Client:
    def get_fixture_lineups(self, fixture):
        return self.get("fixtures/lineups", {"fixture": fixture})
    def get_fixture_players(self, fixture):
        return self.get("fixtures/players", {"fixture": fixture})
''')
        (root / 'data_collector/api_football/global_collector.py').write_text('''
row = {"lineups": []}
payload = row.get("lineups") or []
response = self._subresource_envelope(endpoint="fixtures/lineups", response=payload)
RawMatchData.objects.update_or_create(match=match, defaults={"data":response})
''')
        (root / 'football/models.py').write_text('''
fetched_at = models.DateTimeField(auto_now=True)
''')

    def test_root_validates(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.make_project(root)
            script = root / 'scripts/provider_audits/p36_api_football_full_audit.py'
            self.assertEqual(p.root_from_script(script), root)

    def test_root_invalid(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(RuntimeError):
                p.root_from_script(Path(t) / 'scripts/provider_audits/a.py')

    def test_endpoint_static_scanning(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); self.make_project(root)
            r = p.scan_python(root)
            lineups = next(x for x in r['endpoint_static_evidence'] if x['endpoint']=='fixtures/lineups')
            self.assertEqual(lineups['literal_calls'], 1)
            wrapper = next(x for x in r['client_wrappers'] if x['method']=='get_fixture_lineups')
            self.assertEqual(wrapper['static_caller_count'], 0)
            self.assertIn('raw_update_or_create', r['risk_markers'])
            self.assertIn('raw_fetched_auto_now', r['risk_markers'])
            self.assertIn('synthetic_response_envelope', r['risk_markers'])
            self.assertIn('empty_lineups_fallback', r['risk_markers'])
            findings = p.classify(r, {'status':'OK'})
            self.assertTrue(any(x['id']=='P36-01' for x in findings))
            self.assertTrue(any(x['id']=='P36-02' for x in findings))
            self.assertTrue(any(x['id']=='P36-03' for x in findings))

    def test_bad_syntax_recorded(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); self.make_project(root)
            (root / 'football/bad.py').write_text('class a:\n  !!!')
            r = p.scan_python(root)
            self.assertEqual(len(r['parse_errors']),1)

    def test_quotas_read_only(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); self.make_project(root)
            (root/'scripts/api_football_quota_policy.sh').write_text('export API_FOOTBALL_QUOTA_BUDGETS=\'{"recent":400,"odds":600}\'')
            (root/'logs').mkdir()
            (root/'logs/api_football_quota.json').write_text(json.dumps({'day':'2026-10-10','remaining':1040,'used':{'recent':1}}))
            q = p.quotas(root)
            self.assertEqual(q['budget_sum'],1000)
            self.assertEqual(q['ledger_remaining'],1040)

    def test_quotas_missing(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); self.make_project(root)
            self.assertFalse(p.quotas(root)['ledger_present'])

    def test_identifier_prevents_sql_injection(self):
        self.assertEqual(p.ident('football_match'), '"football_match"')
        for value in ['football_match;DROP TABLE x', 'a.b', 'f oo', '']:
            with self.assertRaises(ValueError):
                p.ident(value)

    def test_db_skips_schema_mismatch(self):
        val = p.db_coverage({'football_match':['id']})
        self.assertEqual(val['status'], 'SCHEMA_MISMATCH')

    def test_db_gate_checks_readonly(self):
        class R:
            returncode=0
            stdout='{"__db":"football_predictor","__ro":"off"}\n'
            stderr=''
        with patch.object(p.subprocess, 'run', return_value=R()) as run:
            with self.assertRaisesRegex(RuntimeError, 'gate'):
                p.db_json('SELECT 1;')
            script = run.call_args.kwargs['input']
            self.assertIn('BEGIN READ ONLY;',script)
            self.assertIn('ROLLBACK;',script)
            self.assertIn('statement_timeout',script)

    def test_db_coverage_builds_recent_query(self):
        fields = {'football_match':['id','start_timestamp','tournament_id'],
                  'football_externalmatchid':['match_id','provider','external_id'],
                  'football_rawmatchdata':['match_id','provider','data_type','fetched_at','data','created_at']}
        rows = [ {'type':'cohort','finished_14d':100,'api_match_links_14d':97,'raw_rows_14d':300},
                 {'type':'raw_by_type','data_type':'lineups','rows':80,'response_nonempty':5,'response_empty':75, 'stored_timestamp_pre_kickoff':0} ]
        with patch.object(p, 'db_json', return_value=rows) as run:
            out=p.db_coverage(fields)
            self.assertEqual(out['status'],'OK')
            self.assertEqual(out['cohort']['api_match_links_14d'],97)
            self.assertIn('BEGIN', 'BEGIN')
            self.assertIn("interval '14 days'",run.call_args.args[0])

    def test_runtime_configs_no_credentials_output(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); self.make_project(root)
            (root/'scripts/foo.sh').write_text('export API_FOOTBALL_SECRET=very_sensitive\n')
            r=p.scan_runtime_configs(root)
            self.assertEqual(r, ['scripts/foo.sh'])
            self.assertNotIn('very_sensitive', str(r))


if __name__=='__main__':
    unittest.main()
