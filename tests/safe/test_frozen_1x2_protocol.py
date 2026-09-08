"""ML-006A: aggregate JSON/code only; no dataset, fit, persistence, DB or network."""
from copy import deepcopy
import io
import json
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from predictions.services import frozen_1x2_protocol as service
from predictions.management.commands.verify_frozen_1x2_protocol import Command


class FrozenProtocolTests(SimpleTestCase):
    def setUp(self):
        for target in ('socket.socket.connect', 'socket.getaddrinfo', 'joblib.dump',
                       'pickle.dump', 'pickle.dumps', 'pandas.read_csv',
                       'sklearn.ensemble.HistGradientBoostingClassifier.fit',
                       'sklearn.ensemble.HistGradientBoostingClassifier.predict_proba',
                       'sklearn.linear_model.LogisticRegression.fit',
                       'django.db.backends.base.base.BaseDatabaseWrapper.ensure_connection'):
            blocker = patch(target, side_effect=AssertionError('Forbidden: ' + target))
            blocker.start()
            self.addCleanup(blocker.stop)

    def test_manifest_exact_contract_and_authoritative_recipes(self):
        m = service.verify_frozen_protocol()
        self.assertEqual(service.identity(m), service.MANIFEST_SHA256)
        self.assertEqual(m['protocol_id'], 'magicscore_1x2_hgb_compact_v1')
        self.assertEqual(m['status'], 'FROZEN_FOR_FINAL_HOLDOUT')
        self.assertEqual(m['dataset_schema'], 'global_api_football_v1')
        self.assertEqual(m['feature_registry'], 'global_api_football_feature_registry_v1')
        self.assertEqual((len(m['core_features']), len(m['compact_recipe']['ordered_definitions']),
                          m['feature_count']), (130, 18, 148))
        self.assertEqual(m['compact_recipe']['version'], 'core_compact_coverage_v1')
        self.assertEqual(dict(m['compact_recipe']['ordered_definitions']),
            service.compact.compact_definitions(service.compact.coverage_structure()))
        self.assertEqual(m['model']['parameters'], service.challenger.make_hgb().get_params())
        self.assertEqual(m['model']['explicit_parameters'], service.challenger.HGB_PARAMETERS)
        self.assertFalse(m['model']['parameters']['early_stopping'])
        self.assertIsNone(m['model']['parameters']['class_weight'])
        self.assertEqual(m['target']['class_order'], ['H', 'D', 'A'])
        self.assertFalse(m['target']['exclude_draw'])
        self.assertEqual(m['policy'], dict(threshold=.75, selection='max_probability >= 0.75', additional_filters=[]))
        self.assertEqual(m['final_train'], dict(from_inclusive='2020-01-01T00:00:00Z', to_exclusive='2025-01-01T00:00:00Z'))
        self.assertEqual(m['final_holdout'], dict(from_inclusive='2025-01-01T00:00:00Z', to_exclusive='2026-01-01T00:00:00Z'))
        self.assertEqual(m['final_test'], dict(locked=True, evaluated=False, features_read=False))
        self.assertTrue(m['final_snapshot']['required_before_final_holdout'])
        self.assertFalse(m['final_snapshot']['created'])
        self.assertTrue(m['descriptive_goal']['report_result_unconditionally'])
        self.assertFalse(m['descriptive_goal']['behavioral_filter'])
        self.assertEqual(json.loads(json.dumps(m, allow_nan=False)), m)
        e = m['development_evidence']
        self.assertEqual(e['pooled']['total_selected'], 33157)
        self.assertEqual(e['pooled']['weighted_pooled_accuracy'], .8149711976354918)
        self.assertEqual(m['model']['parameters'], e['audited_model_recipe']['hgb_parameters'])
        self.assertEqual(m['ordered_features'], e['audited_model_recipe']['features'])

    def test_identity_deterministic_and_order_sensitive(self):
        a, b = service.current_contract(), service.current_contract()
        self.assertEqual(service.identity(a), service.identity(b))
        core = a['core_features']
        self.assertNotEqual(service.identity(core), service.identity(core[::-1]))
        self.assertEqual(service.identity({'b': 2, 'a': 1}), service.identity({'a': 1, 'b': 2}))

    def test_changed_manifest_fields_fail_integrity(self):
        original = json.loads(service.MANIFEST_PATH.read_text())
        changes = [('policy', 'threshold', .8), ('policy', 'additional_filters', ['mature_only']),
            ('model', 'parameters', {}), ('target', 'class_order', ['A', 'D', 'H']),
            ('final_test', 'evaluated', True), ('final_holdout', 'to_exclusive', '2027-01-01T00:00:00Z')]
        for section, key, value in changes:
            with self.subTest(section=section, key=key):
                m = deepcopy(original)
                m[section][key] = value
                with patch.object(Path, 'read_text', return_value=json.dumps(m)):
                    with self.assertRaisesMessage(service.FrozenProtocolError, 'integrity'):
                        service.verify_frozen_protocol()
        for key, value in [('protocol_id', 'v2'), ('status', 'PRODUCTION_READY'),
                           ('feature_identity_sha256', '0'*64), ('feature_count', 149)]:
            with self.subTest(key=key):
                m = dict(original, **{key: value})
                with patch.object(Path, 'read_text', return_value=json.dumps(m)):
                    with self.assertRaises(service.FrozenProtocolError):
                        service.verify_frozen_protocol()

    def test_current_threshold_model_registry_class_and_recipe_drift_fail(self):
        changes = [(service.confidence, 'THRESHOLD', .8), (service.audit, 'THRESHOLD', .8),
            (service.robustness, 'THRESHOLD', .8),
            (service.challenger, 'HGB_PARAMETERS', dict(service.challenger.HGB_PARAMETERS, max_iter=201)),
            (service.baseline, 'SCHEMA_VERSION', 'v2'), (service.registry, 'REGISTRY_VERSION', 'v2'),
            (service.baseline, 'CLASSES', ('A', 'D', 'H')),
            (service.compact, 'COMPACT_RECIPE_VERSION', 'v2'),
            (service.baseline, 'CALIBRATION_EDGES', (0, 1))]
        for module, key, value in changes:
            with self.subTest(key=key, module=module.__name__), patch.object(module, key, value):
                with self.assertRaisesMessage(service.FrozenProtocolError, 'drift'):
                    service.verify_frozen_protocol()

    def test_changed_order_and_history_implementation_fail(self):
        original = service.baseline.feature_sets()
        with patch.object(service.baseline, 'get_feature_profile', return_value=original[0][::-1]):
            with self.assertRaisesMessage(service.FrozenProtocolError, 'core_identity_sha256'):
                service.verify_frozen_protocol()
        def changed_history(frame):
            return {}
        with patch.object(service.baseline, 'history_masks', changed_history):
            with self.assertRaisesMessage(service.FrozenProtocolError, 'implementation_references'):
                service.verify_frozen_protocol()

    def test_evidence_lock_checked_before_metrics_and_rejects_final_periods(self):
        for lock in ({}, dict(locked=False, evaluated=False, features_read=False),
                     dict(locked=True, evaluated=True, features_read=False),
                     dict(locked=True, evaluated=False, features_read=True)):
            with patch.object(Path, 'read_bytes', return_value=json.dumps(dict(final_test=lock)).encode()):
                with self.assertRaisesMessage(service.FrozenProtocolError, 'final_test'):
                    service.load_development_evidence()
        original = json.loads(service.EVIDENCE_PATH.read_bytes())
        for field in ('year', 'max_kickoff'):
            report = deepcopy(original)
            if field == 'year':
                report['folds'][-1]['year'] = 2025
            else:
                report['folds'][-1]['validation']['max_kickoff'] = '2025-01-01T00:00:00Z'
            with patch.object(Path, 'read_bytes', return_value=json.dumps(report).encode()):
                with self.assertRaises(service.FrozenProtocolError):
                    service.load_development_evidence()

    def test_only_code_and_two_fixed_json_files_read_never_dataset_or_write(self):
        original = io.open
        opened = []
        def guarded(file, mode='r', *args, **kwargs):
            path = Path(file).resolve()
            self.assertFalse(set(mode) & set('wax+'))
            self.assertIn(path, (service.MANIFEST_PATH, service.EVIDENCE_PATH))
            opened.append(path)
            return original(file, mode, *args, **kwargs)
        with patch('io.open', side_effect=guarded):
            service.require_final_holdout_protocol(service.PROTOCOL_ID)
        self.assertEqual(opened, [service.MANIFEST_PATH, service.EVIDENCE_PATH])

    def test_guard_command_fail_closed_no_bypass_and_no_evaluator(self):
        with patch.object(service, 'verify_frozen_protocol') as verify:
            with self.assertRaises(service.FrozenProtocolError):
                service.require_final_holdout_protocol('v2')
            verify.assert_not_called()
        with patch.object(service, 'verify_frozen_protocol', side_effect=service.FrozenProtocolError('drift')):
            with self.assertRaises(service.FrozenProtocolError):
                service.require_final_holdout_protocol(service.PROTOCOL_ID)
        stdout = io.StringIO()
        call_command('verify_frozen_1x2_protocol', stdout=stdout)
        self.assertIn('2025 LOCKED', stdout.getvalue())
        with patch.object(service.confidence, 'THRESHOLD', .8):
            with self.assertRaises(CommandError):
                call_command('verify_frozen_1x2_protocol', stdout=stdout)
        options = {o for a in Command().create_parser('manage.py', 'verify_frozen_1x2_protocol')._actions for o in a.option_strings}
        self.assertFalse(options & {'--dataset', '--threshold', '--manifest', '--force', '--bypass', '--unlock'})
        self.assertEqual(Command.requires_system_checks, [])
        self.assertFalse(Command.requires_migrations_checks)

    def test_missing_malformed_or_modified_evidence_fail_closed(self):
        with patch.object(Path, 'read_text', return_value='{'):
            with self.assertRaises(service.FrozenProtocolError):
                service.verify_frozen_protocol()
        with patch.object(Path, 'read_bytes', side_effect=FileNotFoundError('missing evidence')):
            with self.assertRaises(service.FrozenProtocolError):
                service.verify_frozen_protocol()
        report = json.loads(service.EVIDENCE_PATH.read_bytes())
        report['fixed_075']['2022']['hgb_compact']['accuracy'] = 1.0
        with patch.object(Path, 'read_bytes', return_value=json.dumps(report).encode()):
            with self.assertRaisesMessage(service.FrozenProtocolError, 'evidence changed'):
                service.verify_frozen_protocol()
