"""Offline safety tests for P28. No Django, HTTP, or DB connections."""
import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).with_name('lfa_p28_isolated_raw_import.py')
spec = importlib.util.spec_from_file_location('p28_import_gate_under_test', SRC)
p28 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p28)


class P28Tests(unittest.TestCase):
    def sample(self, index=0):
        id_ = f"some_lfa_match_{index:03}"
        payload = {'success': True, 'data': {'match_id': id_, 'header': {
            'home': {'id': 'H'}, 'away': {'id': 'A'}},
            'match_date': '2026-10-10 13:00:00', 'stats': []}}
        hash_ = p28.sha_bytes(p28.json_bytes(payload))
        return {
            'storage_target': 'provider_data.ProviderRawSnapshot',
            'provider_slug': 'live_football_api',
            'capability': 'team_match_stats', 'phase': 'postmatch',
            'endpoint': '/api/v1/live_match_details',
            'request_key': f'lfa:p19:{id_}:{hash_[:16]}',
            'request_params': {'match_id': id_, 'lang': 'en'},
            'external_match_id': id_,
            'fetched_at_utc': '2026-10-10T12:30:00+00:00',
            'content_sha256': hash_, 'payload': payload,
            'semantic_status': 'success',
            'collector_version': 'test', 'schema_version': 'live_football_api_stats_shadow_v1',
            'metadata': {
                'purpose': 'RESEARCH_ONLY_FROZEN_RAW',
                'identity_gate': 'VALID_RESEARCH_PAIR_NOT_SAFE',
                'production_safe': False, 'product_use': False, 'model_use': False,
                'cohort_sha256': p28.EXPECTED_COHORT_SHA,
                'normalizer_version': 'live_football_api_stats_shadow_v1',
                'receipt_sha256': hash_, 'kickoff_timezone_assumption': 'UTC_PROVISIONAL',
                'wave': 'P20',
            }
        }

    def fixtures(self, root):
        rows = [self.sample(i) for i in range(20)]
        blob = b''.join(p28.json_bytes(r) + b'\n' for r in rows)
        digest = p28.sha_bytes(blob)
        manifest = {
            'format': 'LFA_P27_VERIFIED_RESEARCH_RAW_V1',
            'pack_sha256': digest,
            'cohort_sha256': p28.EXPECTED_COHORT_SHA,
            'normalizer_sha256': p28.EXPECTED_NORMALIZER_SHA,
            'research_only': True, 'production_safe': False, 'django_writes': False,
            'packet_count': 20, 'external_ids': [r['external_match_id'] for r in rows],
            'payload_hashes': [r['content_sha256'] for r in rows],
            'counts': {'pairs_normalized': 20, 'core_four': 18, 'xg_usable': 8,
                       'xg_zero_pair_quarantine': 1, 'value_mismatches_vs_P25': 0},
        }
        stage = root / p28.RESEARCH_STAGE
        stage.mkdir(parents=True)
        (stage / 'lfa_verified_raw.jsonl').write_bytes(blob)
        (stage / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        return digest, rows, stage

    def fake_provider(self, root):
        (root / 'provider_data/normalizers').mkdir(parents=True)
        (root / 'config').mkdir()
        (root / 'provider_data/models.py').write_text(
            'class Provider:\n    pass\nclass ProviderRawSnapshot:\n    pass\n')
        (root / 'provider_data/normalizers/live_football_api.py').write_text('CONTENT')
        (root / 'provider_data/normalizers/registry.py').write_text(
            '"("live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS)"\n')
        (root / 'config/settings.py').write_text(
            'import os\nSECRET_KEY = os.environ["DJANGO_SECRET_KEY"]\n'
            'DATABASE = os.environ["DB_NAME"]\n')
        return p28.sha_bytes(b'CONTENT')

    def test_valid_record(self):
        self.assertEqual(p28.check_record(self.sample()), 'some_lfa_match_000')

    def test_mutated_payload_refused(self):
        row = self.sample()
        row['payload']['data']['match_id'] = 'other'
        with self.assertRaises(SystemExit):
            p28.check_record(row)

    def test_unsafe_metadata_refused(self):
        for field in ('production_safe', 'product_use', 'model_use'):
            row = self.sample()
            row['metadata'][field] = True
            with self.subTest(field=field), self.assertRaises(SystemExit):
                p28.check_record(row)

    def test_bad_time_refused(self):
        row = self.sample()
        row['fetched_at_utc'] = '2026-10-10 12:30:00'
        with self.assertRaises(SystemExit):
            p28.check_record(row)

    def test_duplicate_ids_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            digest, rows, stage = self.fixtures(root)
            rows[1] = copy.deepcopy(rows[0])
            blob = b''.join(p28.json_bytes(r) + b'\n' for r in rows)
            manifest = json.loads((stage / 'manifest.json').read_text())
            manifest['external_ids'][1] = rows[1]['external_match_id']
            manifest['payload_hashes'][1] = rows[1]['content_sha256']
            manifest['pack_sha256'] = p28.sha_bytes(blob)
            (stage / 'lfa_verified_raw.jsonl').write_bytes(blob)
            (stage / 'manifest.json').write_text(json.dumps(manifest))
            with patch.object(p28, 'EXPECTED_PACK_SHA', manifest['pack_sha256']):
                with self.assertRaises(SystemExit):
                    p28.read_pack(root)

    def test_valid_pack_and_tamper(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            digest, rows, stage = self.fixtures(root)
            with patch.object(p28, 'EXPECTED_PACK_SHA', digest):
                loaded, manifest = p28.read_pack(root)
                self.assertEqual(len(loaded), 20)
                self.assertEqual(manifest['pack_sha256'], digest)
                with open(stage / 'lfa_verified_raw.jsonl', 'ab') as stream:
                    stream.write(b'garbage')
                with self.assertRaises(SystemExit):
                    p28.read_pack(root)

    def test_database_name_gate(self):
        for bad in ('magicscore', 'magicscore_prod', 'magicscore_lfa_shadow_prod',
                    'football_predictor', 'test_lfa', ''):
            with self.subTest(name=bad):
                self.assertFalse(p28.is_isolated_db_name(bad))
        self.assertTrue(p28.is_isolated_db_name('magicscore_lfa_shadow'))

    def test_db_name_must_be_explicitly_equal(self):
        with self.assertRaises(SystemExit):
            p28.database_gate({'P28_TARGET_DB_NAME': 'other_lfa_shadow'},
                              'magicscore_lfa_shadow')
        p28.database_gate({'P28_TARGET_DB_NAME': 'magicscore_lfa_shadow'},
                          'magicscore_lfa_shadow')

    def test_dependency_inspection_no_execution(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            h = self.fake_provider(root)
            with patch.object(p28, 'EXPECTED_NORMALIZER_SHA', h):
                _, keys = p28.validate_provider_code(root)
                self.assertEqual(keys, ['DB_NAME', 'DJANGO_SECRET_KEY'])

    def test_default_preflight_does_not_call_django(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            digest, *_ = self.fixtures(root)
            provider = root / 'provider'
            h = self.fake_provider(provider)
            manifest_path = root / p28.RESEARCH_STAGE / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["normalizer_sha256"] = h
            manifest_path.write_text(json.dumps(manifest))
            with (patch.object(p28, 'EXPECTED_PACK_SHA', digest),
                  patch.object(p28, 'EXPECTED_NORMALIZER_SHA', h),
                  patch.dict('os.environ', {'P28_RESEARCH_ROOT': str(root),
                                          'P28_PROVIDER_WORKTREE': str(provider)}, clear=True),
                  patch.object(p28, 'setup_django', side_effect=AssertionError('DB touched'))):
                self.assertEqual(p28.main(['--preflight']), 0)

    def test_apply_requires_sha_and_attestation_before_django(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            digest, *_ = self.fixtures(root)
            provider = root / 'provider'
            h = self.fake_provider(provider)
            manifest_path = root / p28.RESEARCH_STAGE / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["normalizer_sha256"] = h
            manifest_path.write_text(json.dumps(manifest))
            with (patch.object(p28, 'EXPECTED_PACK_SHA', digest),
                  patch.object(p28, 'EXPECTED_NORMALIZER_SHA', h),
                  patch.dict('os.environ', {'P28_RESEARCH_ROOT': str(root),
                                          'P28_PROVIDER_WORKTREE': str(provider)}, clear=True),
                  patch.object(p28, 'setup_django', side_effect=AssertionError('DB touched'))):
                with self.assertRaises(SystemExit):
                    p28.main(['--apply'])
                with self.assertRaises(SystemExit):
                    p28.main(['--apply', '--ack-pack-sha', digest])

    def test_missing_provider_code_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(SystemExit):
                p28.validate_provider_code(Path(td))


if __name__ == '__main__':
    unittest.main()
