"""ML-005A: four frozen CSV-only models, chronological validation, no persistence."""
from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from threadpoolctl import threadpool_limits

from predictions.services import core_vs_stats as previous
from predictions.services import coverage_signal_audit as compact
from predictions.services import global_1x2_baseline as baseline
from predictions.services import stats_value_decomposition as audit
from predictions.services.high_confidence_policy_audit import BOUNDS, THRESHOLD

PROTOCOL_VERSION = 'ml005a_nonlinear_challenger_v1'
REFERENCE_PATH = Path(__file__).resolve().parents[2] / 'artifacts/ml/ml004c_coverage_signal_audit.json'
REFERENCE_TOLERANCE = 1e-10
HGB_PARAMETERS = dict(loss='log_loss', learning_rate=.05, max_iter=200,
    max_leaf_nodes=31, min_samples_leaf=100, l2_regularization=1.,
    early_stopping=False, random_state=0, categorical_features=None, class_weight=None)
LABELS = dict(logistic_core='Logistic CORE', logistic_compact='Logistic COMPACT',
              hgb_core='HGB CORE', hgb_compact='HGB COMPACT')


def make_hgb():
    unsupported = set(HGB_PARAMETERS) - set(inspect.signature(HistGradientBoostingClassifier).parameters)
    if unsupported:
        raise ValueError('HGB API compatibility blocker: ' + ', '.join(sorted(unsupported)))
    return HistGradientBoostingClassifier(**HGB_PARAMETERS)


def load_reference():
    return json.loads(REFERENCE_PATH.read_text())


def prepare_inputs(dataset, intervals):
    load_started = perf_counter()
    structure = compact.coverage_structure()
    core = baseline.feature_sets()[0]
    baseline.validate_csv_header(dataset, 'core_stats_v1', strict=True)
    previous.preflight_dates(dataset, intervals)
    # Only 130 CORE + 192 source counts, target and match ID/kickoff metadata.
    train, validation, ignored = baseline.load_splits(dataset, intervals, (*core, *structure),
                                                     profile='core_stats_v1', numeric_read=True)
    csv_load_seconds = perf_counter()-load_started
    transform_started = perf_counter()
    summaries = compact.compact_definitions(structure)
    features = dict(core=core, compact=(*core, *summaries))
    if len(summaries) != 18 or len(features['compact']) != 148:
        raise ValueError('ML-004C compact recipe contract changed')
    availability = audit.stats_available(validation)
    parts = []
    for frame in (train, validation):
        derived = compact.compact_features(frame[list(structure)], structure)
        # Drop source counts after deriving the unchanged row-local recipe.
        parts.append(pd.concat([frame[['match_id', 'start_timestamp', 'target_result', *core]], derived], axis=1))
    train, validation = parts
    if train[list(features['compact'])].isna().all().any():
        raise ValueError('All-null TRAIN feature; Logistic reference would drop a column')
    return train, validation, features, availability, ignored, dict(
        csv_load_seconds=csv_load_seconds, compact_preparation_seconds=perf_counter()-transform_started)


def validate_reference_inputs(reference, train, validation, features):
    if reference['compact_feature_definitions'] != compact.compact_definitions(compact.coverage_structure()):
        raise ValueError('Regression mismatch: ML-004C compact definitions changed')
    for name, frame in (('train', train), ('validation', validation)):
        expected = reference[name]
        actual = previous.identity(frame.match_id.tolist())
        if len(frame) != expected['rows'] or actual['match_ids_sha256'] != expected['match_ids_sha256']:
            raise ValueError(f'Regression mismatch: {name} rows differ from ML-004C reference')
    for name, columns in features.items():
        old = reference['models'][name]
        if (list(columns) != old['features'] or old['parameters'] != baseline.LOGISTIC_PARAMETERS
                or old['methodology_version'] != baseline.METHODOLOGY_VERSION):
            raise ValueError('Regression mismatch: Logistic methodology/features')


def check_logistic_reference(name, metrics, policy, reference):
    errors = {}
    expected = reference['models'][name]
    for key in ('accuracy', 'balanced_accuracy', 'log_loss', 'brier', 'ece',
                'mean_max_probability', 'median_max_probability'):
        delta = abs(metrics[key] - expected[key])
        if delta > REFERENCE_TOLERANCE:
            errors[key] = delta
    for key in ('confusion_matrix', 'support', 'predicted_class_distribution'):
        if metrics[key] != expected[key]:
            errors[key] = 'different'
    old_policy = reference['fixed_075'][name]
    for key in ('n', 'predicted', 'actual'):
        if policy[key] != old_policy[key]:
            errors['fixed_075_' + key] = 'different'
    for key in ('accuracy', 'coverage', 'mean_confidence'):
        a, b = policy[key], old_policy[key]
        if (a is None) != (b is None) or (a is not None and abs(a-b) > REFERENCE_TOLERANCE):
            errors['fixed_075_' + key] = 'different'
    if errors:
        raise ValueError('Regression mismatch: Logistic ' + name + '; ' + json.dumps(errors))
    return dict(passed=True, absolute_tolerance=REFERENCE_TOLERANCE)


def fit_hgb(train, validation, features, name, progress=None):
    model = make_hgb()
    if progress:
        progress(f'Fitting {name}: {len(features)} features, 200 iterations, TRAIN only, native NaN')
    with threadpool_limits(limits=1):
        started = perf_counter()
        model.fit(train[list(features)], train.target_result.to_numpy())
        seconds = perf_counter()-started
        if model.do_early_stopping_ or model.n_iter_ != HGB_PARAMETERS['max_iter']:
            raise ValueError('HGB fixed iteration/no internal holdout contract violated')
        evaluation_start = perf_counter()
        p = baseline.ordered_probabilities(model.predict_proba(validation[list(features)]), model.classes_)
    return model, p, seconds, evaluation_start


def per_class(y, p):
    matrix = np.asarray(baseline.classification_metrics(y, np.asarray(baseline.CLASSES)[p.argmax(axis=1)])['confusion_matrix'])
    result = {}
    for i, label in enumerate(baseline.CLASSES):
        tp, support, predicted = int(matrix[i, i]), int(matrix[i].sum()), int(matrix[:, i].sum())
        result[label] = dict(precision=tp/predicted if predicted else None,
            recall=tp/support if support else None, f1=2*tp/(support+predicted) if support+predicted else None,
            support=support, predicted=predicted)
    return result


def draw_diagnostic(y, p):
    predicted = np.asarray(baseline.CLASSES)[p.argmax(axis=1)]
    selected, actual = predicted == 'D', np.asarray(y) == 'D'
    d = per_class(y, p)['D']
    dp = p[:, baseline.CLASSES.index('D')]
    return dict(predicted_D_count=int(selected.sum()), predicted_D_share=float(selected.mean()),
        precision_D=d['precision'], recall_D=d['recall'], f1_D=d['f1'],
        max_D_probability=float(dp.max()),
        max_D_probability_among_predicted_D=float(dp[selected].max()) if selected.any() else None,
        **{f'predicted_D_confidence_ge_{int(t*100):03d}': int(np.sum(selected & (p.max(axis=1) >= t))) for t in (.50, .60, .75)},
        mean_D_probability_actual_D=float(dp[actual].mean()) if actual.any() else None,
        mean_D_probability_actual_non_D=float(dp[~actual].mean()) if (~actual).any() else None)


def matched_coverage(frame, p, n):
    baseline.validate_probabilities(p)
    if not isinstance(n, int) or not 0 <= n <= len(frame) or len(p) != len(frame):
        raise ValueError('Invalid matched-coverage count/alignment')
    confidence = p.max(axis=1)
    # lexsort primary key last; UTC kickoff ascending then numeric match ID ascending.
    order = np.lexsort((frame.match_id.to_numpy(dtype=np.int64),
                       frame.start_timestamp.astype('int64').to_numpy(), -confidence))
    positions = order[:n]
    predicted = np.asarray(baseline.CLASSES)[p[positions].argmax(axis=1)]
    y = frame.target_result.to_numpy()[positions]
    identity_rows = frame.iloc[positions].sort_values(['start_timestamp', 'match_id'])
    return dict(label='MATCHED COVERAGE DIAGNOSTIC; not threshold policy', n=n,
        coverage=n/len(frame), accuracy=float(np.mean(predicted == y)) if n else None,
        mean_confidence=float(confidence[positions].mean()) if n else None,
        predicted=baseline.distribution(predicted), actual=baseline.distribution(y),
        identity=previous.identity(identity_rows.match_id.tolist()))


def paired(y, reference, challenger):
    result = audit.paired(y, reference, challenger)
    result['reference_correct_challenger_wrong'] = result.pop('core_correct_stats_wrong')
    result['reference_wrong_challenger_correct'] = result.pop('core_wrong_stats_correct')
    return result


def selection_churn(frame, logistic, hgb):
    raw = audit.selection_audit(frame, logistic, hgb)
    overlap = raw['selection_overlap']
    rename = {'core_selected': 'logistic_selected', 'stats_selected': 'hgb_selected',
              'core_only': 'logistic_only', 'stats_only': 'hgb_only',
              'intersection_core_share': 'intersection_logistic_share', 'intersection_stats_share': 'intersection_hgb_share'}
    groups = {}
    for name, row in raw['churn_quality'].items():
        groups[rename.get(name, name)] = {
            {'core_accuracy': 'logistic_accuracy', 'stats_accuracy': 'hgb_accuracy',
             'mean_core_confidence': 'mean_logistic_confidence', 'mean_stats_confidence': 'mean_hgb_confidence'}.get(k, k): v
            for k, v in row.items()}
    # The union is also reported with a deterministic identity and both accuracies.
    mask = (logistic.max(axis=1) >= THRESHOLD) | (hgb.max(axis=1) >= THRESHOLD)
    y = frame.target_result.to_numpy()
    groups['union'] = dict(n=int(mask.sum()), identity=previous.identity(frame.loc[mask, 'match_id'].tolist()),
        actual=baseline.distribution(y[mask]),
        **{f'{name}_accuracy': float(np.mean(np.asarray(baseline.CLASSES)[p[mask].argmax(axis=1)] == y[mask])) if mask.any() else None
           for name, p in (('logistic', logistic), ('hgb', hgb))},
        **{f'mean_{name}_confidence': float(p[mask].max(axis=1).mean()) if mask.any() else None
           for name, p in (('logistic', logistic), ('hgb', hgb))})
    return dict(overlap={rename.get(k, k): v for k, v in overlap.items()}, groups=groups,
        hard_prediction_agreement=raw['hard_prediction_agreement'],
        correctness_transition=paired(y, logistic, hgb))


def segment(y, p, mask):
    return dict(**audit.metrics(y[mask], p[mask]), fixed_075=audit.policy(y[mask], p[mask]))


def compare(dataset, *, progress=None):
    started = perf_counter()
    make_hgb()  # Compatibility guard before CSV materialization.
    reference = load_reference()
    intervals = baseline.date_intervals(**BOUNDS)
    train, validation, features, available, ignored, runtime = prepare_inputs(dataset, intervals)
    validate_reference_inputs(reference, train, validation, features)
    identity = {name: previous.identity(frame.match_id.tolist()) for name, frame in (('train', train), ('validation', validation))}
    y = validation.target_result.to_numpy()
    models, probabilities, policies, checks = {}, {}, {}, {}
    # Both Logistic checks must pass before either nonlinear model can run.
    for name in LABELS:
        family, profile = name.split('_', 1)
        columns = features[profile]
        fitter = baseline.fit_probabilities if family == 'logistic' else fit_hgb
        estimator, p, fit_seconds, evaluation_start = fitter(train, validation, columns, name, progress)
        if estimator.n_features_in_ != len(columns):
            raise ValueError('Model input feature count changed')
        models[name] = dict(feature_count=len(columns), features=list(columns),
            parameters=dict(baseline.LOGISTIC_PARAMETERS) if family == 'logistic' else estimator.get_params(),
            methodology_version=baseline.METHODOLOGY_VERSION if family == 'logistic' else 'hist_gradient_boosting_native_nan_v1',
            iterations=estimator.named_steps['classifier'].n_iter_.tolist() if family == 'logistic' else estimator.n_iter_,
            train_identity=identity['train'], validation_identity=identity['validation'],
            **audit.metrics(y, p), per_class=per_class(y, p))
        policies[name] = audit.policy(y, p)
        if family == 'logistic':
            checks[name] = check_logistic_reference(profile, models[name], policies[name], reference)
            if progress:
                progress(f'{name}: ML-004C reference reproduced within {REFERENCE_TOLERANCE}')
        runtime[name] = dict(feature_count=len(columns), fit_seconds=fit_seconds,
                             prediction_evaluation_seconds=perf_counter()-evaluation_start)
        p.setflags(write=False)
        probabilities[name] = p
        del estimator
    diagnostic_start = perf_counter()
    n = policies['logistic_compact']['n']
    comparisons = {f'{a}_vs_{b}': audit.deltas(models[a], models[b]) for a, b in (
        ('hgb_core', 'logistic_core'), ('hgb_compact', 'logistic_compact'), ('hgb_compact', 'hgb_core'))}
    history_masks = baseline.history_masks(validation)
    histories = {name: {('all' if k == 'all_rows' else k): segment(y, probabilities[name], m)
                       for k, m in history_masks.items()} for name in ('hgb_core', 'hgb_compact')}
    hc = probabilities['hgb_compact']
    churn = selection_churn(validation, probabilities['logistic_compact'], hc)
    result = dict(protocol_version=PROTOCOL_VERSION, status='PROVISIONAL_RESEARCH_RESULT',
        generated_at=datetime.now(timezone.utc).isoformat(), dataset=str(dataset),
        dataset_schema=baseline.SCHEMA_VERSION, registry=baseline.REGISTRY_VERSION,
        compact_recipe=compact.COMPACT_RECIPE_VERSION,
        compact_feature_definitions=compact.compact_definitions(compact.coverage_structure()),
        class_order=list(baseline.CLASSES), threshold=THRESHOLD,
        train=baseline.period_report(train, intervals[0]) | identity['train'],
        validation=baseline.period_report(validation, intervals[1]) | identity['validation'], ignored_rows=ignored,
        final_test=dict(locked=True, evaluated=False, features_read=False), models=models,
        logistic_regression_checks=dict(reference=str(REFERENCE_PATH), checks=checks), comparisons=comparisons,
        confidence_tables={name: baseline.confidence_table(y, p) for name, p in probabilities.items()},
        fixed_075=policies,
        matched_coverage=dict(label='MATCHED COVERAGE DIAGNOSTIC', reference='logistic_compact fixed >=0.75',
            n=n, tie_break='max probability descending, UTC kickoff ascending, numeric match_id ascending',
            models={name: matched_coverage(validation, p, n) for name, p in probabilities.items()}),
        calibration_hgb_compact=baseline.calibration_diagnostics(y, hc),
        draw_diagnostics={name: draw_diagnostic(y, p) for name, p in probabilities.items()},
        monthly_hgb_compact={f'2024-{m:02d}': segment(y, hc, (validation.start_timestamp.dt.month == m).to_numpy()) for m in range(1, 13)},
        quarterly_hgb_compact={f'2024-Q{q}': segment(y, hc, (validation.start_timestamp.dt.quarter == q).to_numpy()) for q in range(1, 5)},
        history_segments=histories,
        coverage_segments_hgb_compact={k: segment(y, hc, m) for k, m in (
            ('stats_history_available', available), ('stats_history_unavailable', ~available))},
        selection_churn=churn,
        paired_correctness={f'hgb_{profile}_vs_logistic_{profile}': paired(y, probabilities[f'logistic_{profile}'], probabilities[f'hgb_{profile}'])
                            for profile in ('core', 'compact')},
        runtime_versions=dict(numpy=np.__version__, pandas=pd.__version__, sklearn=baseline.sklearn.__version__),
        warnings=[baseline.ARCHIVE_WARNING, '2024 is development validation; 2025 remains locked.',
            '0.75 originates from Logistic validation. HGB >=0.75 is descriptive, not an automatically transferred production policy.',
            'Matched coverage is ranking diagnostic, not a threshold policy. No N search, calibration fitting, hyperparameter search or feature selection.',
            'No external dependency, DB/network requests, model persistence, statistics values or xG.',
            'HGB uses native NaN handling, numeric features, no scaler/imputer, no class weighting and early_stopping=False.',
            'Wilson and exact paired binomial tests are research diagnostics; match dependence limits inference.',
            'ECE uses the existing fixed bins and accuracy-minus-confidence gap. Undefined precision/recall is null; F1 is zero when support exists but no true positives.',
            'Peak RSS is process lifetime high-water mark. Fit uses one thread for reproducibility.',
            'History: cold iff either prior-match count <5. Stats available iff any registered statistics coverage count >0.'])
    runtime.update(diagnostics_seconds=perf_counter()-diagnostic_start,
                   process_peak_rss_mib=compact.peak_rss(), total_seconds=perf_counter()-started)
    result['runtime'] = runtime
    return result


def console_report(report):
    def fmt(x):
        return 'N/A' if x is None else f'{x:.6f}'
    lines = ['MAGICSCORE NONLINEAR 1X2 CHALLENGER', report['status'],
             'MODEL                  FEATURES   ACC   BAL ACC   LOGLOSS   BRIER   ECE']
    for name, label in LABELS.items():
        m = report['models'][name]
        lines.append(f'{label:23} {m["feature_count"]:4} ' + ' '.join(fmt(m[k]) for k in ('accuracy', 'balanced_accuracy', 'log_loss', 'brier', 'ece')))
    for title, key in (('NONLINEAR VALUE', 'comparisons'), ('FIXED CONF >=0.75', 'fixed_075'),
                       ('MATCHED COVERAGE', 'matched_coverage'), ('DRAW DIAGNOSTIC', 'draw_diagnostics'),
                       ('MONTHLY HGB COMPACT', 'monthly_hgb_compact'), ('HISTORY SEGMENTS', 'history_segments'),
                       ('SELECTION CHURN', 'selection_churn'), ('PAIRED CORRECTNESS', 'paired_correctness'), ('COMPUTE COST', 'runtime')):
        lines.extend([title, json.dumps(report[key], allow_nan=False)])
    lines.extend(report['warnings'])
    return '\n'.join(lines)
