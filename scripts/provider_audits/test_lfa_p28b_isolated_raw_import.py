"""P28B additional tests: immutable P27, PostgreSQL VARCHAR checks, safe mappings."""
import copy
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock

SRC = Path(__file__).with_name('lfa_p28b_isolated_raw_import.py')
spec = importlib.util.spec_from_file_location('lfa_p28b_under_test', SRC)
p28 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p28)


class Field:
    def __init__(self, max_length=None):
        self.max_length = max_length


class Meta:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}

    def get_field(self, name):
        return Field(self.overrides.get(name))


class P28BTests(unittest.TestCase):
    def setUp(self):
        self.payload = {'success': True, 'data': {'match_id': 'abc123'}}
        self.row = {
            'capability': 'team_match_stats', 'phase': 'postmatch',
            'endpoint': '/api/v1/live_match_details',
            'request_key': 'lfa:p19:abc123:4567890123456789',
            'request_params': {'match_id': 'abc123', 'lang': 'en'},
            'external_match_id': 'abc123',
            'fetched_at_utc': '2026-10-10T12:00:00+00:00',
            'content_sha256': 'a' * 64, 'payload': self.payload,
            'collector_version': 'lfa_p20_p21_paired_research_v1',
            'schema_version': 'live_football_api_stats_shadow_v1',
            'semantic_status': 'success',
            'metadata': {'normalizer_version': 'live_football_api_stats_shadow_v1',
                         'identity_gate': 'VALID_RESEARCH_PAIR_NOT_SAFE',
                         'production_safe': False, 'model_use': False, 'product_use': False},
        }
        self.provider = Mock(_meta=Meta({'slug': 128}))
        self.snapshot = Mock(_meta=Meta({
            'schema_version': 32, 'collector_version': 32,
            'request_key': 255, 'external_match_id': 128,
            'semantic_status': 16, 'capability': 40,
            'phase': 16, 'endpoint': 500, 'content_sha256': 64,
        }))

    def test_offending_string_is_exactly_33(self):
        self.assertEqual(len(self.row['schema_version']), 33)
        self.assertLessEqual(len(p28.DB_RAW_SCHEMA_VERSION), 32)

    def test_storage_mapping_does_not_mutate_immutable_raw(self):
        original = copy.deepcopy(self.row)
        result = p28.storage_fields(self.row)
        self.assertEqual(self.row, original)
        self.assertEqual(result['schema_version'], 'lfa_match_details_raw_v1')
        self.assertEqual(result['metadata']['frozen_schema_version'], original['schema_version'])
        self.assertEqual(result['content_sha256'], 'a' * 64)
        self.assertIs(result['payload'], self.row['payload'])
        self.assertNotIn('frozen_schema_version', self.row['metadata'])

    def test_prevalidate_correct_batch(self):
        self.assertTrue(p28.validate_db_field_lengths([self.row], self.provider, self.snapshot))

    def test_prevalidate_catches_other_overlong_field(self):
        bad = copy.deepcopy(self.row)
        bad['collector_version'] = 'x' * 33
        with self.assertRaises(SystemExit) as ctx:
            p28.validate_db_field_lengths([bad], self.provider, self.snapshot)
        self.assertIn('collector_version length 33 exceeds max 32', str(ctx.exception))

    def test_prevalidate_catches_actual_db_schema_restriction(self):
        snapshot = Mock(_meta=Meta({'schema_version': 15}))
        with self.assertRaises(SystemExit):
            p28.validate_db_field_lengths([self.row], self.provider, snapshot)

    def test_requires_isolated_role_and_db(self):
        self.assertEqual(p28.EXPECTED_ISOLATED_DB, 'magicscore_lfa_shadow')
        self.assertEqual(p28.EXPECTED_ISOLATED_ROLE, 'magicscore_lfa_research')


if __name__ == '__main__':
    unittest.main()
