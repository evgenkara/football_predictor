"""ML-005B: frozen ML-005A COMPACT recipes, expanding development folds only."""
from datetime import datetime, timezone
import json

import numpy as np
import pandas as pd

from predictions.services import nonlinear_challenger as frozen
from predictions.services import coverage_signal_audit as compact
from predictions.services import global_1x2_baseline as baseline
from predictions.services import stats_value_decomposition as audit
from predictions.services import core_vs_stats as previous
from predictions.services.high_confidence_policy_audit import BOUNDS, THRESHOLD

PROTOCOL_VERSION = 'ml005b_hgb_walk_forward_robustness_v1'
STATUS = 'CANDIDATE_MODEL_ROBUSTNESS_AUDIT'
YEARS = (2022, 2023, 2024)
LABELS = dict(logistic_compact='Logistic COMPACT', hgb_compact='HGB COMPACT')


def fold_intervals(year):
    if year not in YEARS:
        raise ValueError('Only the three frozen development folds are permitted')
    return baseline.date_intervals('2020-01-01', f'{year-1}-12-31',
                                   f'{year}-01-01', f'{year}-12-31')


def prepare(dataset):
    intervals = baseline.date_intervals(**BOUNDS)
    baseline.validate_csv_header(dataset, 'core_stats_v1', strict=True)
    previous.preflight_dates(dataset, intervals)  # Metadata only; reject 2025 before features.
    structure = compact.coverage_structure()
    core = baseline.feature_sets()[0]
    definitions = compact.compact_definitions(structure)
    features = (*core, *definitions)
    if len(features) != 148 or len(definitions) != 18 or THRESHOLD != .75:
        raise ValueError('Frozen compact/threshold contract changed')
    train, validation, ignored = baseline.load_splits(
        dataset, intervals, (*core, *structure), profile='core_stats_v1', numeric_read=True)
    frame = pd.concat([train, validation])
    available = audit.stats_available(frame)
    derived = compact.compact_features(frame[list(structure)], structure)
    frame = pd.concat([frame[['match_id', 'start_timestamp', 'target_result', *core]], derived], axis=1)
    meta = pd.read_csv(dataset, usecols=['match_id', 'tournament_id'], dtype='string').loc[frame.index]
    if meta.match_id.map(int).tolist() != frame.match_id.tolist():
        raise ValueError('CSV metadata alignment changed')
    ids = meta.tournament_id
    if ids.isna().any() or not ids.str.fullmatch(r'[0-9]+').all() or (ids.map(int) <= 0).any():
        raise ValueError('Invalid tournament_id')
    frame = pd.concat([frame, pd.DataFrame(dict(stats_history_available=available,
        tournament_id=ids.map(int)), index=frame.index)], axis=1)
    return frame, features, definitions, ignored


def policy(y, p):
    result = audit.policy(y, p)
    selected = p.max(axis=1) >= THRESHOLD
    correct = np.asarray(baseline.CLASSES)[p.argmax(axis=1)] == y
    return dict(result, correct=int(np.sum(selected & correct)))


def segment(y, p, mask):
    return dict(audit.metrics(y[mask], p[mask]), fixed_075=policy(y[mask], p[mask]))


def temporal_summary(metrics, policies):
    yearly = {year: dict(**{k: metrics[year]['hgb_compact'][k] for k in ('accuracy', 'log_loss', 'ece')},
        fixed_075={k: policies[year]['hgb_compact'][k] for k in ('n', 'coverage', 'accuracy', 'mean_confidence')})
        for year in metrics}
    rows = [p['hgb_compact'] for p in policies.values()]
    accuracies = [p['accuracy'] for p in rows if p['n']]
    total = sum(p['n'] for p in rows)
    return dict(yearly=yearly, fixed_075=dict(
        minimum_yearly_accuracy=min(accuracies) if accuracies else None,
        maximum_yearly_accuracy=max(accuracies) if accuracies else None,
        total_selected=total, weighted_pooled_accuracy=sum(p['correct'] for p in rows)/total if total else None,
        label='Descriptive pooled result: folds use different trained models; no trend model fitted'))


def compare(dataset, *, progress=None):
    frozen.make_hgb()  # API compatibility check, no fit or tuning.
    frame, features, definitions, ignored = prepare(dataset)
    keys = ('per_fold_metrics', 'hgb_value', 'fixed_075', 'matched_coverage', 'calibration',
            'draw', 'history_segments', 'stats_coverage_segments', 'quarterly',
            'competition_concentration', 'paired_correctness', 'selection_churn')
    result = dict(protocol_version=PROTOCOL_VERSION, status=STATUS,
        generated_at=datetime.now(timezone.utc).isoformat(), dataset=str(dataset),
        model_recipe=dict(source='ML-005A', hgb_class='sklearn.ensemble.HistGradientBoostingClassifier',
            hgb_parameters=frozen.make_hgb().get_params(), native_nan=True,
            logistic_parameters=dict(baseline.LOGISTIC_PARAMETERS),
            logistic_methodology=baseline.METHODOLOGY_VERSION, class_order=list(baseline.CLASSES),
            features=list(features), feature_count=len(features), tuning=False),
        compact_recipe=dict(version=compact.COMPACT_RECIPE_VERSION, definitions=definitions),
        threshold=THRESHOLD, folds=[], ignored_rows=ignored,
        final_test=dict(locked=True, evaluated=False, features_read=False),
        runtime_versions=dict(numpy=np.__version__, pandas=pd.__version__, sklearn=baseline.sklearn.__version__),
        warnings=[baseline.ARCHIVE_WARNING,
            '2022/2023 are retrospective development robustness folds, not untouched final holdouts.',
            '2024 is development validation; 2025 remains the only final holdout and is locked.',
            'HGB parameters and compact recipe fixed before audit; threshold 0.75 fixed before HGB.',
            'No tuning, calibration fitting, exclusions, feature changes or policy freeze based on outcomes.',
            'Wilson intervals and exact paired p-values are research diagnostics; matches may be dependent.',
            'Pooled accuracy is descriptive across different trained models. Empty selections have null metrics.',
            'No DB, network, model persistence, statistics values, xG, odds or injuries.'],
        **{k: {} for k in keys})
    for year in YEARS:
        key = str(year)
        intervals = fold_intervals(year)
        train, validation = [frame.loc[(frame.start_timestamp >= start) & (frame.start_timestamp < end)].copy()
                             for start, end in intervals]
        for name, part in (('train', train), ('validation', validation)):
            if part.empty or set(part.target_result) != set(baseline.CLASSES):
                raise ValueError(f'{year} {name}: nonempty H/D/A support required')
        if train.start_timestamp.max() >= validation.start_timestamp.min() or set(train.match_id) & set(validation.match_id):
            raise ValueError('Fold overlap or same-timestamp boundary violation')
        if train[list(features)].isna().all().any():
            raise ValueError(f'{year}: all-null TRAIN feature; frozen Logistic cannot drop columns')
        identities = {n: previous.identity(f.match_id.tolist()) for n, f in (('train', train), ('validation', validation))}
        result['folds'].append(dict(year=year, **{n: dict(baseline.period_report(f, interval), **identities[n])
            for n, f, interval in zip(('train', 'validation'), (train, validation), intervals)}))
        y = validation.target_result.to_numpy()
        metrics, policies, probabilities = {}, {}, {}
        for name, fitter in (('logistic_compact', baseline.fit_probabilities), ('hgb_compact', frozen.fit_hgb)):
            if progress:
                progress(f'{year}: {LABELS[name]}, train={len(train)}, validation={len(validation)}')
            estimator, p, seconds, _ = fitter(train, validation, features, name, progress)
            if estimator.n_features_in_ != 148:
                raise ValueError('Frozen model input changed')
            metrics[name] = dict(audit.metrics(y, p), per_class=frozen.per_class(y, p),
                train_rows=len(train), validation_rows=len(validation), train_support=baseline.distribution(train.target_result),
                train_identity=identities['train'], validation_identity=identities['validation'], fit_seconds=seconds)
            policies[name] = policy(y, p)
            probabilities[name] = p
            del estimator
        lc, hc = probabilities['logistic_compact'], probabilities['hgb_compact']
        result['per_fold_metrics'][key], result['fixed_075'][key] = metrics, policies
        result['hgb_value'][key] = audit.deltas(metrics['hgb_compact'], metrics['logistic_compact'])
        matched = frozen.matched_coverage(validation, hc, policies['logistic_compact']['n'])
        reference_accuracy = policies['logistic_compact']['accuracy']
        result['matched_coverage'][key] = dict(reference='same-fold Logistic COMPACT fixed >=0.75',
            logistic_fixed_075_accuracy=reference_accuracy, hgb_top_same_n=matched,
            delta=matched['accuracy']-reference_accuracy if matched['n'] else None,
            tie_break='max probability descending, kickoff ascending, numeric match_id ascending')
        result['calibration'][key] = dict(logistic_ece=metrics['logistic_compact']['ece'],
            hgb=baseline.calibration_diagnostics(y, hc))
        result['draw'][key] = {n: dict(frozen.draw_diagnostic(y, p), actual_D_support=int(np.sum(y == 'D')))
                               for n, p in probabilities.items()}
        result['history_segments'][key] = {n: segment(y, hc, mask) for n, mask in baseline.history_masks(validation).items() if n != 'all_rows'}
        available = validation.stats_history_available.to_numpy(dtype=bool)
        result['stats_coverage_segments'][key] = {n: segment(y, hc, mask) for n, mask in (
            ('available', available), ('unavailable', ~available))}
        result['quarterly'][key] = {f'Q{q}': segment(y, hc, (validation.start_timestamp.dt.quarter == q).to_numpy()) for q in range(1, 5)}
        result['competition_concentration'][key] = compact.concentration(validation, y, hc)
        result['paired_correctness'][key] = frozen.paired(y, lc, hc)
        churn = frozen.selection_churn(validation, lc, hc)
        for name, p in (('logistic_selected', lc), ('hgb_selected', hc)):
            mask = p.max(axis=1) >= THRESHOLD
            churn['groups'][name] = dict(n=int(mask.sum()), **{
                f'{label}_accuracy': float(np.mean(np.asarray(baseline.CLASSES)[prob[mask].argmax(axis=1)] == y[mask])) if mask.any() else None
                for label, prob in (('logistic', lc), ('hgb', hc))}, **{
                f'mean_{label}_confidence': float(prob[mask].max(axis=1).mean()) if mask.any() else None
                for label, prob in (('logistic', lc), ('hgb', hc))})
        result['selection_churn'][key] = churn
    result['temporal_summary'] = temporal_summary(result['per_fold_metrics'], result['fixed_075'])
    return result


def console_report(report):
    def fmt(value):
        return 'N/A' if value is None else f'{value:.6f}'
    lines = ['MAGICSCORE HGB WALK-FORWARD ROBUSTNESS', report['status'],
             'FOLD SUMMARY', 'YEAR   MODEL       ACC    LOGLOSS    BRIER    ECE']
    for year, models in report['per_fold_metrics'].items():
        for name, row in models.items():
            lines.append(f'{year} {LABELS[name]} ' + ' '.join(fmt(row[k]) for k in ('accuracy', 'log_loss', 'brier', 'ece')))
    lines.extend(['HGB VALUE', json.dumps(report['hgb_value'], allow_nan=False),
                  'FIXED >=0.75', 'YEAR   MODEL       N    COVERAGE    ACC    CI'])
    for year, models in report['fixed_075'].items():
        for name, row in models.items():
            lines.append(f'{year} {LABELS[name]} {row["n"]} {fmt(row["coverage"])} {fmt(row["accuracy"])} {row["wilson_95"]}')
    for title, key in (('MATCHED COVERAGE', 'matched_coverage'), ('CALIBRATION', 'calibration'), ('DRAW', 'draw'),
        ('QUARTERS', 'quarterly'), ('HISTORY', 'history_segments'), ('STATS COVERAGE', 'stats_coverage_segments'),
        ('COMPETITION CONCENTRATION', 'competition_concentration'), ('SELECTION CHURN', 'selection_churn'),
        ('PAIRED CORRECTNESS', 'paired_correctness'), ('TEMPORAL SUMMARY', 'temporal_summary')):
        lines.extend([title, json.dumps(report[key], allow_nan=False)])
    lines.extend(report['warnings'])
    lines.append('2025: LOCKED')
    return '\n'.join(lines)
