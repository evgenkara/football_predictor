"""ML-006A read-only protocol verification. No dataset access or evaluation entry point."""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path

from predictions.services import coverage_signal_audit as compact
from predictions.services import feature_registry as registry
from predictions.services import global_1x2_baseline as baseline
from predictions.services import global_dataset
from predictions.services import high_confidence_policy_audit as confidence
from predictions.services import hgb_walk_forward_robustness as robustness
from predictions.services import nonlinear_challenger as challenger
from predictions.services import stats_value_decomposition as audit
from football.services import point_in_time, elo

PROTOCOL_ID = 'magicscore_1x2_hgb_compact_v1'
STATUS = 'FROZEN_FOR_FINAL_HOLDOUT'
ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / 'artifacts/ml/protocols/magicscore_1x2_hgb_compact_v1.freeze.json'
EVIDENCE_PATH = ROOT / 'artifacts/ml/ml005b_hgb_walk_forward_robustness.json'
# Canonical JSON anchor: never refresh V1 after methodology changes; create V2.
MANIFEST_SHA256 = 'a2ba0a379f50521d010d57970c7eabfda12069697c33f6e815a5db07738703be'


class FrozenProtocolError(ValueError):
    """Fail closed on missing evidence, incompatible code, or protocol drift."""


def identity(value):
    """UTF-8 canonical JSON; object keys sorted, ordered arrays preserved."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=True, allow_nan=False).encode('utf-8')).hexdigest()


def source_identity(obj):
    return hashlib.sha256(inspect.getsource(obj).encode('utf-8')).hexdigest()


def current_contract():
    """Inspect authoritative declarations/functions and an UNFITTED estimator only."""
    core = list(baseline.feature_sets()[0])
    structure = compact.coverage_structure()
    definitions = compact.compact_definitions(structure)
    features = [*core, *definitions]
    if (len(core), len(definitions), len(features)) != (130, 18, 148):
        raise FrozenProtocolError('Frozen feature counts changed')
    model = challenger.make_hgb()
    model_recipe = dict(
        **{'class': type(model).__module__ + '.' + type(model).__qualname__},
        public_class='sklearn.ensemble.HistGradientBoostingClassifier',
        parameters=model.get_params(deep=True), explicit_parameters=dict(challenger.HGB_PARAMETERS),
        preprocessing='native NaN; numeric features; no scaler/imputer/calibration',
        sample_weight=None, fit_threads=1)
    recipe = dict(version=compact.COMPACT_RECIPE_VERSION, source='ML-004C',
        ordered_sources=list(structure.items()), ordered_definitions=list(definitions.items()))
    recipe['recipe_identity_sha256'] = identity(recipe)
    methods = (compact.coverage_structure, compact.count_matrix, compact.compact_definitions,
        compact.compact_features, baseline.feature_sets, baseline.history_masks,
        baseline.ordered_probabilities, baseline.validate_probabilities,
        baseline.probability_metrics, baseline.classification_metrics,
        baseline.multiclass_brier, baseline.label_indices, baseline.distribution,
        baseline.calibration_diagnostics, baseline.confidence_table,
        audit.feature_sets, audit.stats_available, audit.metrics, audit.policy,
        confidence.wilson, challenger.make_hgb, challenger.fit_hgb,
        challenger.per_class, challenger.draw_diagnostic, compact.concentration,
        robustness.policy, robustness.segment)
    return dict(dataset_schema=baseline.SCHEMA_VERSION,
        feature_registry=registry.REGISTRY_VERSION,
        schema_identifiers=dict(exporter=global_dataset.SCHEMA_VERSION, registry=registry.SCHEMA_VERSION,
                                baseline_registry=baseline.REGISTRY_VERSION),
        core_features=core, core_identity_sha256=identity(core), compact_recipe=recipe,
        ordered_features=features, feature_count=len(features),
        feature_identity_sha256=identity(dict(ordered_features=features, compact_recipe=recipe)),
        registry_columns_sha256=identity([asdict(registry.COLUMN_REGISTRY[n]) for n in (*core, *structure)]),
        model=dict(model_recipe, recipe_identity_sha256=identity(model_recipe)),
        target=dict(name='1X2', column='target_result', class_order=list(baseline.CLASSES),
                    prediction='argmax probability; first maximum in H/D/A order', class_weight=None,
                    draw_specific_rule=None, exclude_draw=False),
        policy=dict(threshold=confidence.THRESHOLD, selection='max_probability >= 0.75', additional_filters=[]),
        threshold_bindings={name: module.THRESHOLD for name, module in (
            ('ML-004C', compact), ('ML-005A', challenger), ('ML-005B', robustness), ('policy', audit))},
        metric_constants=dict(confidence_thresholds=list(baseline.THRESHOLDS),
                              calibration_edges=list(baseline.CALIBRATION_EDGES)),
        implementation_references={f.__module__ + '.' + f.__qualname__: source_identity(f) for f in methods},
        # Conservative whole-module checks also detect underlying formula/producer drift.
        producer_sources={m.__name__: source_identity(m) for m in (point_in_time, elo, global_dataset, registry)},
        runtime_versions=dict(sklearn=baseline.sklearn.__version__, numpy=baseline.np.__version__,
                              pandas=baseline.pd.__version__))


def load_development_evidence():
    """Read only the fixed aggregate report, never its referenced dataset path."""
    raw = EVIDENCE_PATH.read_bytes()
    report = json.loads(raw)
    lock = report.get('final_test', {})
    if (lock.get('locked') is not True or lock.get('evaluated') is not False
            or lock.get('features_read') is not False):
        raise FrozenProtocolError('ML-005B final_test must be locked, unevaluated and unread')
    if report.get('protocol_version') != 'ml005b_hgb_walk_forward_robustness_v1':
        raise FrozenProtocolError('Unexpected development evidence protocol')
    years = ['2022', '2023', '2024']
    if [f['year'] for f in report['folds']] != [2022, 2023, 2024]:
        raise FrozenProtocolError('Evidence contains non-development folds')
    cutoff = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for fold in report['folds']:
        for part in ('train', 'validation'):
            period = fold[part]
            for field in ('from_inclusive', 'min_kickoff', 'max_kickoff', 'to_exclusive'):
                date = datetime.fromisoformat(period[field])
                if date.tzinfo is None or (date > cutoff if field == 'to_exclusive' else date >= cutoff):
                    raise FrozenProtocolError('Evidence period reaches locked final data')
    for key in ('fixed_075', 'per_fold_metrics', 'matched_coverage', 'draw', 'history_segments',
                'hgb_value', 'calibration', 'stats_coverage_segments', 'quarterly',
                'competition_concentration', 'paired_correctness', 'selection_churn'):
        if sorted(report[key]) != years:
            raise FrozenProtocolError('Evidence contains non-development years: ' + key)
    return dict(
        source=str(EVIDENCE_PATH.relative_to(ROOT)), source_sha256=hashlib.sha256(raw).hexdigest(),
        status='PROVISIONAL_RESEARCH_RESULTS', generated_at=report['generated_at'],
        development_dataset=report['dataset'], final_test=lock, folds=report['folds'],
        years={year: dict(fixed_075=report['fixed_075'][year]['hgb_compact'],
            model_quality={k: report['per_fold_metrics'][year]['hgb_compact'][k]
                           for k in ('log_loss', 'brier', 'accuracy', 'balanced_accuracy', 'ece')},
            hgb_value=report['hgb_value'][year],
            matched_coverage_accuracy_advantage=report['matched_coverage'][year]['delta'],
            draw=report['draw'][year]['hgb_compact'],
            cold_history_fixed_075=report['history_segments'][year]['cold_limited_history']['fixed_075'])
            for year in years},
        pooled=report['temporal_summary']['fixed_075'],
        audited_model_recipe=report['model_recipe'], audited_compact_recipe=report['compact_recipe'])


def verify_frozen_protocol():
    """No overrides, dataset arguments, regeneration or bypass flags."""
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))
        if identity(manifest) != MANIFEST_SHA256:
            raise FrozenProtocolError('Freeze manifest integrity mismatch; V1 must not be rewritten')
        if manifest['protocol_id'] != PROTOCOL_ID or manifest['status'] != STATUS:
            raise FrozenProtocolError('Protocol identity/status mismatch')
        current = current_contract()
        changed = [key for key, value in current.items() if identity(manifest[key]) != identity(value)]
        if changed:
            raise FrozenProtocolError('Frozen methodology drift: ' + ', '.join(changed))
        if identity(manifest['development_evidence']) != identity(load_development_evidence()):
            raise FrozenProtocolError('Development evidence changed')
        return manifest
    except FrozenProtocolError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise FrozenProtocolError(f'Frozen protocol verification failed: {exc}') from exc


def require_final_holdout_protocol(protocol_id):
    """Mandatory preflight for future ML-006B, before any dataset read or fit.

    This verifies methodology only. It does not authorize/unlock a final run;
    ML-006B must additionally enforce snapshot readiness and one-shot execution.
    """
    if protocol_id != PROTOCOL_ID:
        raise FrozenProtocolError('Final evaluator requires protocol_id=' + PROTOCOL_ID)
    return verify_frozen_protocol()
