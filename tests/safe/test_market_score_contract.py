"""ML-007A1: synthetic unittest only; no Django initialization or live services."""
import ast
import builtins
import copy
import hashlib
import json
import socket
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import patch

from predictions.services import market_score_contract_audit as audit
from predictions.services import market_score_source as source_module
from predictions.services.market_score_source import (
    SCORE_CONTRACT_VERSION, STATUS_MAPPING, ScorePair, SemanticStatus,
    TerminalClass, classify_status, resolve_market_score,
)
from predictions.services.market_targets import (
    TARGET_SOURCE_COLUMNS, TARGET_SPECS, assert_feature_separation, market_targets, target_registry,
)


# SYNC-BV-002 explicitly reconciles the production quota guard into the
# collector while leaving the recorded research evidence unchanged.
RECONCILED_SOURCE_SHA256 = {
    'data_collector/api_football/global_collector.py':
        'aadea73f03178ba7fd8b530e1c244bc1a236f761ae3630d31285e31815868cee',
}


class MarketScoreContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = json.loads((audit.ROOT / audit.FIXTURES).read_text())
        assert data['synthetic'] is True
        cls.cases = {entry['case']: entry['payload'] for entry in data['cases']}

    def payload(self, name='normal_ft'):
        return copy.deepcopy(self.cases[name])

    def resolve(self, payload=None, **kwargs):
        return resolve_market_score(canonical_match_id=1, provider_external_id='101',
                                    kickoff=kwargs.pop('kickoff', '2024-06-01T15:00:00+00:00'),
                                    raw_source_id=1, payload=payload if payload is not None else self.payload(), **kwargs)

    def assert_unavailable(self, source):
        self.assertFalse(source.market_target_eligible)
        self.assertFalse(source.regulation_score_available)
        result = market_targets(source)
        self.assertFalse(result['available'])
        self.assertTrue(result['reason'])
        self.assertEqual(set(result['targets']), {s.target_id for s in TARGET_SPECS})
        self.assertTrue(all(v is None for v in result['targets'].values()))

    def test_ft_2_1_provenance(self):
        source = self.resolve()
        self.assertEqual(source.regulation, ScorePair(2, 1))
        self.assertEqual(source.semantic_status, SemanticStatus.VERIFIED_REGULATION)
        self.assertTrue(source.market_target_eligible)
        self.assertEqual(source.regulation_score_source, 'response[0].score.fulltime')
        self.assertEqual(source.score_contract_version, SCORE_CONTRACT_VERSION)
        self.assertEqual(source.raw_source_id, 1)
        self.assertEqual(len(source.source_payload_sha256), 64)
        reordered = dict(reversed(list(self.payload().items())))
        self.assertEqual(source.source_payload_sha256, self.resolve(reordered).source_payload_sha256)
        self.assertFalse(source.extra_time_present)
        self.assertFalse(source.penalties_present)

    def test_aet_preserves_1_1_but_does_not_claim_unproven_regulation(self):
        source = self.resolve(self.payload('aet_unverified'))
        self.assertEqual(source.terminal_class, TerminalClass.EXTRA_TIME_FINAL)
        self.assertEqual(source.fulltime, ScorePair(1, 1))
        self.assertEqual(source.extratime, ScorePair(2, 1))
        self.assertEqual(source.goals, ScorePair(2, 1))
        self.assertTrue(source.extra_time_present)
        self.assertEqual(source.semantic_status, SemanticStatus.AMBIGUOUS)
        self.assert_unavailable(source)

    def test_penalties_cannot_define_regulation(self):
        source = self.resolve(self.payload('pen_unverified'))
        self.assertEqual(source.fulltime, ScorePair(1, 1))
        self.assertEqual(source.extratime, ScorePair(1, 1))
        self.assertEqual(source.penalty, ScorePair(5, 4))
        self.assertEqual(source.regulation, ScorePair())
        self.assertTrue(source.penalties_present)
        self.assert_unavailable(source)

    def test_zero_zero_all_negative_classes(self):
        result = market_targets(self.resolve(self.payload('zero_zero')))
        self.assertTrue(result['available'])
        self.assertEqual(set(result['targets'].values()), {0})

    def test_awarded_and_abandoned_ineligible(self):
        for case in ('awarded', 'abandoned'):
            with self.subTest(case=case):
                source = self.resolve(self.payload(case))
                self.assertEqual(source.semantic_status, SemanticStatus.INELIGIBLE_STATUS)
                self.assert_unavailable(source)
        self.assertTrue(self.resolve(self.payload('awarded')).awarded_or_administrative)

    def test_explicit_status_mapping_and_unknowns(self):
        self.assertEqual(classify_status('FT'), TerminalClass.REGULATION_FINAL)
        self.assertEqual(classify_status('AET'), TerminalClass.EXTRA_TIME_FINAL)
        self.assertEqual(classify_status('PEN'), TerminalClass.PENALTY_FINAL)
        for code in ('AWD', 'WO', 'CANC'):
            self.assertEqual(classify_status(code), TerminalClass.AWARDED_OR_ADMINISTRATIVE)
        for code in ('ABD', 'INT', 'SUSP'):
            self.assertEqual(classify_status(code), TerminalClass.ABANDONED_OR_INTERRUPTED)
        for code in ('NS', 'HT', 'ET', 'P', 'PST', 'LIVE'):
            self.assertEqual(classify_status(code), TerminalClass.NON_FINAL)
        for code in ('NEW_CODE', 'ft', '', None, []):
            self.assertEqual(classify_status(code), TerminalClass.UNKNOWN)
        for code in (*STATUS_MAPPING, 'NEW_CODE'):
            if code == 'FT':
                continue
            payload = self.payload()
            payload['response'][0]['fixture']['status']['short'] = code
            self.assert_unavailable(self.resolve(payload))

    def test_missing_and_inconsistent_fulltime(self):
        for case in ('missing_fulltime', 'inconsistent'):
            with self.subTest(case=case):
                self.assert_unavailable(self.resolve(self.payload(case)))

    def test_no_fallback_to_goals_for_any_final_status(self):
        for case in ('normal_ft', 'aet_unverified', 'pen_unverified'):
            payload = self.payload(case)
            payload['response'][0]['score'].pop('fulltime')
            payload['response'][0]['goals'] = {'home': 99, 'away': 98}
            self.assert_unavailable(self.resolve(payload))

    def test_negative_boolean_float_string_and_partial_scores_rejected(self):
        for block in ('goals', 'halftime', 'fulltime', 'extratime', 'penalty'):
            for value in (-1, True, 1.0, '1', [], None):
                with self.subTest(block=block, value=value):
                    payload = self.payload()
                    row = payload['response'][0]
                    pair = row['goals'] if block == 'goals' else row['score'][block]
                    pair.update(home=value, away=1)
                    self.assert_unavailable(self.resolve(payload))
        for value in (-1, True, 1.0, '1'):
            with self.assertRaises(ValueError):
                ScorePair(value, 0)

    def test_ft_extra_penalty_duration_long_and_halftime_invariants(self):
        for block in ('extratime', 'penalty'):
            payload = self.payload()
            payload['response'][0]['score'][block] = {'home': 0, 'away': 0}
            self.assert_unavailable(self.resolve(payload))
        for elapsed in (None, 80, 120, '90', True):
            payload = self.payload()
            payload['response'][0]['fixture']['status']['elapsed'] = elapsed
            self.assert_unavailable(self.resolve(payload))
        payload = self.payload()
        payload['response'][0]['fixture']['status']['long'] = 'Match Awarded'
        self.assert_unavailable(self.resolve(payload))
        payload = self.payload()
        payload['response'][0]['score']['halftime']['home'] = 3
        self.assert_unavailable(self.resolve(payload))

    def test_btts_totals_team_totals_exact_boundaries_and_determinism(self):
        for home in range(5):
            for away in range(5):
                payload = self.payload('zero_zero')
                row = payload['response'][0]
                row['score']['fulltime'] = {'home': home, 'away': away}
                row['goals'] = {'home': home, 'away': away}
                source = self.resolve(payload)
                values = market_targets(source)['targets']
                self.assertEqual(values, market_targets(source)['targets'])
                self.assertEqual(values['BTTS'], int(home > 0 and away > 0))
                for n in (1, 2, 3):
                    self.assertEqual(values[f'OVER_{n}_5'], int(home + away >= n + 1))
                for side, score in (('HOME', home), ('AWAY', away)):
                    for n in (0, 1):
                        self.assertEqual(values[f'{side}_OVER_{n}_5'], int(score >= n + 1))
                self.assertLessEqual(set(values.values()), {0, 1})

    def test_only_resolved_source_accepted_no_canonical_goals_input(self):
        for value in ({'home_score': 2, 'away_score': 1}, ScorePair(2, 1), (2, 1)):
            with self.assertRaises(TypeError):
                market_targets(value)
        source = self.resolve()
        with self.assertRaises(FrozenInstanceError):
            source.regulation = ScorePair(9, 9)
        # Corrupting a resolved object cannot redirect labels to alternate scores.
        self.assertFalse(market_targets(replace(source, goals=ScorePair(9, 9)))['available'])
        self.assertFalse(market_targets(replace(source, regulation=ScorePair(9, 9)))['available'])
        self.assertFalse(market_targets(replace(source, source_payload_sha256=None))['available'])

    def test_2025_guard_before_score_access_canonical_and_raw(self):
        class ScoreTrap(dict):
            def get(self, key, *args):
                if key in ('score', 'goals'):
                    raise AssertionError('Outcome accessed before kickoff guard')
                return super().get(key, *args)

        for date in ('2025-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00',
                     '2024-12-31T23:30:00-01:00', '2019-12-31T23:59:59+00:00'):
            with self.subTest(date=date):
                with self.assertRaises(ValueError):
                    self.resolve(payload=ScoreTrap(), kickoff=date)
                payload = self.payload()
                payload['response'][0]['fixture']['date'] = date
                payload['response'][0] = ScoreTrap(payload['response'][0])
                with self.assertRaises(ValueError):
                    self.resolve(payload)

    def test_identity_kickoff_envelope_and_provider_errors_fail_closed(self):
        bad = []
        for key, value in (('errors', ['error']), ('results', 2), ('results', True),
                           ('response', []), ('response', [self.payload()['response'][0]] * 2),
                           ('parameters', {'id': '102'}), ('get', 'fixtures/statistics')):
            payload = self.payload()
            payload[key] = value
            bad.append(payload)
        for key, value in (('id', 102), ('date', '2024-06-01T16:00:00+00:00'), ('date', None)):
            payload = self.payload()
            payload['response'][0]['fixture'][key] = value
            bad.append(payload)
        for payload in bad:
            self.assert_unavailable(self.resolve(payload))
        self.assert_unavailable(self.resolve(provider='sofascore'))
        self.assert_unavailable(self.resolve(data_type='statistics'))

    def test_registry_deterministic_no_push_and_regulation_scope(self):
        self.assertEqual(target_registry(), target_registry())
        self.assertEqual(target_registry()['identity'], 'global_api_football_market_targets_v1')
        self.assertEqual(len(TARGET_SPECS), 8)
        for spec in TARGET_SPECS:
            self.assertEqual(spec.settlement_scope, 'regulation_time')
            self.assertEqual(spec.required_semantic_status, SemanticStatus.VERIFIED_REGULATION)
            self.assertFalse(spec.push_possible)
            self.assertIn(spec.threshold, (None, 0.5, 1.5, 2.5, 3.5))

    def test_actual_point_in_time_feature_columns_exclude_sources(self):
        tree = ast.parse((audit.ROOT / 'football/services/point_in_time.py').read_text())
        names = {'WINDOWS', 'STATS', 'ENRICHMENTS', 'CORE', 'WINDOW_FIELDS', 'FEATURE_COLUMNS'}
        nodes = [n for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)]
        namespace = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<feature declarations only>', 'exec'), namespace)
        self.assertEqual(len(namespace['FEATURE_COLUMNS']), 538)
        assert_feature_separation(namespace['FEATURE_COLUMNS'])
        for name in (*TARGET_SOURCE_COLUMNS, 'target_btts', 'BTTS'):
            with self.assertRaises(ValueError):
                assert_feature_separation([name])

    def test_frozen_manifest_and_protected_sources_unchanged(self):
        report = json.loads((audit.ROOT / audit.OUTPUT).read_text())
        for path, expected in report['protected_file_sha256'].items():
            expected = RECONCILED_SOURCE_SHA256.get(path, expected)
            self.assertEqual(hashlib.sha256((audit.ROOT / path).read_bytes()).hexdigest(), expected, path)
        manifest = json.loads((audit.ROOT / 'artifacts/ml/protocols/magicscore_1x2_hgb_compact_v1.freeze.json').read_text())
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':'),
                                          ensure_ascii=True, allow_nan=False).encode()).hexdigest()
        self.assertEqual(digest, 'a2ba0a379f50521d010d57970c7eabfda12069697c33f6e815a5db07738703be')

    def test_no_db_network_or_model_imports_and_valid_json(self):
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name.split('.')[0] in {'django', 'requests', 'psycopg', 'psycopg2', 'sklearn', 'xgboost', 'catboost'}:
                raise AssertionError('Forbidden dependency: ' + name)
            return original_import(name, *args, **kwargs)

        with patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')), \
                patch('builtins.__import__', side_effect=guarded_import), \
                patch.object(Path, 'write_text', side_effect=AssertionError('No audit writes')):
            report = audit.build_report()
            self.assertTrue(market_targets(self.resolve())['available'])
        serialized = json.dumps(report, allow_nan=False)
        saved = json.loads((audit.ROOT / audit.OUTPUT).read_text())
        # Only the explicitly reconciled operational source may differ.
        expected = copy.deepcopy(saved)
        expected['protected_file_sha256'].update(RECONCILED_SOURCE_SHA256)
        self.assertEqual(json.loads(serialized), expected)
        self.assertEqual(report['status'], 'MARKET_SCORE_CONTRACT_BLOCKED')
        self.assertTrue(report['v1_protocol_untouched'])


if __name__ == '__main__':
    unittest.main()
