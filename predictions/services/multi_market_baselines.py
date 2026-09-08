"""ML-007B fixed binary development experiment. Standalone CSV-only entry point."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import warnings

import numpy as np
import pandas as pd
from sklearn.exceptions import ConvergenceWarning
from sklearn.metrics import (accuracy_score, average_precision_score, balanced_accuracy_score,
                             brier_score_loss, log_loss, roc_auc_score)
from threadpoolctl import threadpool_limits

from predictions.services import global_1x2_baseline as baseline
from predictions.services import coverage_signal_audit as compact
from predictions.services.nonlinear_challenger import make_hgb

REGISTRY = 'global_api_football_market_targets_v1'
THRESHOLDS = (.55, .60, .65, .70, .75, .80, .85, .90)
FRACTIONS = (.01, .02, .05, .10, .20)
TARGETS = {'BTTS': ('btts_yes', 'btts'), 'OVER_2_5': ('over_2_5', 'over25')}
MODELS = ('prior', 'logistic_core', 'logistic_compact', 'hgb_core', 'hgb_compact')
START, SPLIT, END = (pd.Timestamp(s, tz='UTC') for s in ('2020-01-01', '2024-01-01', '2025-01-01'))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def identity(frame):
    return hashlib.sha256(''.join(f'{v}\n' for v in frame.match_id).encode()).hexdigest()


def guard_identity(frame, stamp):
    ids = frame.match_id.astype('string')
    if not ids.str.fullmatch(r'[1-9][0-9]*').all() or ids.duplicated().any():
        raise ValueError('Invalid or duplicate canonical match identity')
    text = frame[stamp].astype('string')
    if not text.str.contains(r'(?:Z|[+-]\d{2}:\d{2})$').all():
        raise ValueError('Timezone-aware kickoff required')
    dates = pd.to_datetime(text, format='ISO8601', utc=True, errors='raise')
    if dates.isna().any() or not ((dates >= START) & (dates < END)).all():
        raise ValueError('Outside development interval; 2025 forbidden')
    return dates


def strict_join(features, sidecar, expected_rows):
    fd = guard_identity(features, 'start_timestamp')
    sd = guard_identity(sidecar, 'kickoff')
    if len(features) != expected_rows or len(sidecar) != expected_rows:
        raise ValueError('Population row count mismatch')
    if (identity(features) != identity(sidecar) or not fd.equals(sd)
            or not features.api_football_fixture_id.equals(sidecar.provider_external_id)
            or not sidecar.provider.eq('api_football').all()):
        raise ValueError('Strict ordered feature/target identity mismatch')
    if not sidecar.target_registry_version.eq(REGISTRY).all():
        raise ValueError('Target registry mismatch')
    eligible = sidecar.market_target_eligible
    if not eligible.isin(['0', '1']).all():
        raise ValueError('Invalid eligibility encoding')
    mask = eligible.eq('1')
    if not sidecar.unavailable_reason.eq('').equals(mask):
        raise ValueError('Unavailable reason accounting mismatch')
    for column, _ in TARGETS.values():
        if not sidecar.loc[mask, column].isin(['0', '1']).all() or not sidecar.loc[~mask, column].eq('').all():
            raise ValueError('Invalid target encoding or unavailable target emitted')
    # Explicit whitelist: no sidecar field can become an input feature.
    joined = features.loc[mask].copy()
    joined['start_timestamp'] = fd[mask]
    joined['match_id'] = joined.match_id.astype('int64')
    for column, _ in TARGETS.values():
        joined[column] = sidecar.loc[mask, column].astype('int8')
    joined.sort_values(['start_timestamp', 'match_id'], inplace=True)
    reasons = sidecar.loc[~mask, 'unavailable_reason'].str.split('|').explode().value_counts().to_dict()
    counts = {}
    for name, selection in [('train', fd < SPLIT), ('validation', fd >= SPLIT)]:
        counts[name] = dict(total=int(selection.sum()), eligible=int((selection & mask).sum()),
                            unavailable=int((selection & ~mask).sum()))
    return joined, dict(feature_rows=len(features), sidecar_rows=len(sidecar),
        feature_match_ids_sha256=identity(features), sidecar_match_ids_sha256=identity(sidecar),
        duplicate_match_ids=0, identity_equal=True, unavailable=int((~mask).sum()),
        unavailable_reasons=reasons, periods=counts)


def prepare(features_path, sidecar_path, audit_path, expected_rows=708312):
    audit = json.loads(Path(audit_path).read_text())
    hashes = dict(source_feature_csv_sha256=sha256(features_path), target_sidecar_sha256=sha256(sidecar_path))
    meta = audit['metadata']
    if (hashes['source_feature_csv_sha256'] != meta['development_source_csv_sha256']
            or hashes['target_sidecar_sha256'] != meta['target_sidecar_sha256']
            or meta['target_registry_version'] != REGISTRY
            or audit['overall_verdict'] != 'READY_FOR_MULTI_MARKET_BASELINES'
            or audit['hard_provenance_blockers']):
        raise ValueError('Input audit/hash/readiness mismatch')
    # Preflight identity/dates before materializing any feature values.
    id_columns = ['match_id', 'start_timestamp', 'api_football_fixture_id']
    ids = pd.read_csv(features_path, usecols=id_columns, dtype='string', keep_default_na=False)
    columns = ['match_id', 'kickoff', 'provider', 'provider_external_id', 'target_registry_version',
               'market_target_eligible', 'unavailable_reason', 'btts_yes', 'over_2_5']
    side = pd.read_csv(sidecar_path, usecols=columns, dtype='string', keep_default_na=False)
    selected, population = strict_join(ids, side, expected_rows)
    for key in ('feature_match_ids_sha256', 'sidecar_match_ids_sha256', 'feature_rows', 'sidecar_rows'):
        if population[key] != audit['population'][key]:
            raise ValueError('Audit population mismatch: ' + key)
    if population['unavailable_reasons'] != audit['unavailable_reasons']:
        raise ValueError('Audit unavailable accounting mismatch')
    core = baseline.feature_sets()[0]
    structure = compact.coverage_structure()
    definitions = compact.compact_definitions(structure)
    profiles = dict(core=core, compact=(*core, *definitions))
    if len(profiles['core']) != 130 or len(profiles['compact']) != 148:
        raise ValueError('Feature profile contract changed')
    baseline.validate_csv_header(features_path, 'core_stats_v1', strict=True)
    parts = []
    with pd.read_csv(features_path, usecols=[*core, *structure], dtype=float, chunksize=10000) as reader:
        for chunk in reader:
            if np.isinf(chunk.to_numpy()).any():
                raise ValueError('Infinite feature value')
            parts.append(pd.concat([chunk[list(core)], compact.compact_features(chunk, structure)], axis=1))
    matrix = pd.concat(parts)
    frame = pd.concat([selected, matrix.loc[selected.index]], axis=1)
    train = frame.loc[frame.start_timestamp < SPLIT].copy()
    validation = frame.loc[frame.start_timestamp >= SPLIT].copy()
    if train.empty or validation.empty or train[list(profiles['compact'])].isna().all().any():
        raise ValueError('Empty split or all-null TRAIN feature')
    for column, _ in TARGETS.values():
        if set(train[column]) != {0, 1} or set(validation[column]) != {0, 1}:
            raise ValueError('Both target classes required in each split')
    return train, validation, profiles, population, hashes, definitions


def wilson(correct, n):
    if not n:
        return [None, None]
    z = 1.959963984540054
    rate = correct / n
    denominator = 1 + z*z/n
    center = (rate + z*z/(2*n))/denominator
    margin = z*np.sqrt(rate*(1-rate)/n + z*z/(4*n*n))/denominator
    return [max(0., float(center-margin)), min(1., float(center+margin))]


def selection(y, p, mask):
    n = int(mask.sum())
    predicted = p[mask] >= .5
    confidence = np.maximum(p[mask], 1-p[mask])
    correct = int(np.sum(predicted == y[mask]))
    return dict(n=n, coverage=n/len(y), accuracy=correct/n if n else None,
        wilson_95=wilson(correct, n), mean_confidence=float(confidence.mean()) if n else None,
        positive_prediction_share=float(predicted.mean()) if n else None,
        negative_prediction_share=float((~predicted).mean()) if n else None)


def diagnostics(y, p, frame):
    y, p = np.asarray(y), np.asarray(p, dtype=float)
    if (y.ndim != 1 or p.shape != y.shape or not len(y) or not np.isin(y, [0, 1]).all()
            or not np.isfinite(p).all() or ((p < 0) | (p > 1)).any()):
        raise ValueError('Invalid binary labels/probabilities')
    bins = []
    edges = np.arange(11, dtype=float) / 10
    for i in range(10):
        mask = (p >= edges[i]) & ((p < edges[i+1]) if i < 9 else (p <= 1))
        n = int(mask.sum())
        mean = float(p[mask].mean()) if n else None
        observed = float(y[mask].mean()) if n else None
        bins.append(dict(lower=float(edges[i]), upper=float(edges[i+1]), count=n,
            mean_predicted_probability=mean, observed_positive_rate=observed,
            absolute_calibration_gap=abs(mean-observed) if n else None))
    confidence = np.maximum(p, 1-p)
    order = np.lexsort((frame.match_id.to_numpy(dtype=np.int64),
        frame.start_timestamp.astype('int64').to_numpy(), -confidence))
    ranking = []
    for fraction in FRACTIONS:
        mask = np.zeros(len(y), dtype=bool)
        mask[order[:int(np.ceil(len(y)*fraction))]] = True
        ranking.append(dict(fraction=fraction, **selection(y, p, mask)))
    direction = {}
    for name, mask in [('positive', p >= .5), ('negative', p < .5)]:
        row = selection(y, p, mask)
        direction[name] = dict(n=row['n'], precision=row['accuracy'], mean_confidence=row['mean_confidence'],
            mean_probability=float(p[mask].mean()) if mask.any() else None)
    return dict(n=len(y), positive_rate=float(y.mean()), accuracy=float(accuracy_score(y, p >= .5)),
        balanced_accuracy=float(balanced_accuracy_score(y, p >= .5)), log_loss=float(log_loss(y, p, labels=[0, 1])),
        brier=float(brier_score_loss(y, p)), roc_auc=float(roc_auc_score(y, p)),
        pr_auc=float(average_precision_score(y, p)),
        ece=sum(b['count']*(b['absolute_calibration_gap'] or 0) for b in bins)/len(y),
        calibration=bins, confidence_thresholds=[dict(threshold=t, **selection(y, p, confidence >= t)) for t in THRESHOLDS],
        directional=direction, top_confidence=ranking)


def paired(y, logistic, hgb):
    a, b = logistic >= .5, hgb >= .5
    changed = a != b
    return dict(same=int((~changed).sum()), changed=int(changed.sum()), changed_percentage=float(changed.mean()*100),
        logistic_correct_hgb_wrong=int(np.sum(changed & (a == y) & (b != y))),
        hgb_correct_logistic_wrong=int(np.sum(changed & (b == y) & (a != y))),
        both_wrong=int(np.sum(changed & (a != y) & (b != y))))


def prior_probability(y, n):
    return np.full(n, np.asarray(y).mean(), dtype=float)


def run(features_path, sidecar_path, audit_path, progress=print):
    train, validation, profiles, population, hashes, definitions = prepare(features_path, sidecar_path, audit_path)
    progress(f'DATA train={len(train)} validation={len(validation)} excluded={population["unavailable"]}; 2025 UNTOUCHED')
    results = {}
    for target, (column, prefix) in TARGETS.items():
        y = validation[column].to_numpy()
        models, probabilities = {}, {}
        for name in MODELS:
            progress(f'{target}: {name}')
            info = dict(model_id=f'{prefix}_{name}_v1', random_state=0)
            if name == 'prior':
                p = prior_probability(train[column], len(y))
                info.update(feature_count=0, parameters=dict(train_positive_rate=float(p[0])))
            else:
                family, profile = name.split('_')
                features = list(profiles[profile])
                model = baseline.make_pipeline() if family == 'logistic' else make_hgb()
                with threadpool_limits(limits=1), warnings.catch_warnings():
                    warnings.simplefilter('error', ConvergenceWarning)
                    model.fit(train[features], train[column].to_numpy())
                    p = model.predict_proba(validation[features])[:, 1]
                if list(model.classes_) != [0, 1] or model.n_features_in_ != len(features):
                    raise ValueError('Estimator class/feature contract mismatch')
                if family == 'hgb' and (model.do_early_stopping_ or model.n_iter_ != 200):
                    raise ValueError('Fixed HGB iteration contract violated')
                info.update(feature_count=len(features), features=features,
                    parameters=dict(baseline.LOGISTIC_PARAMETERS if family == 'logistic' else model.get_params()),
                    preprocessing='train median then train StandardScaler' if family == 'logistic' else 'native NaN',
                    iterations=model.named_steps['classifier'].n_iter_.tolist() if family == 'logistic' else model.n_iter_)
            models[name] = dict(**info, **diagnostics(y, p, validation))
            probabilities[name] = p
        comparisons = {}
        for a, b in [('logistic_core', 'logistic_compact'), ('hgb_core', 'hgb_compact'), ('logistic_compact', 'hgb_compact')]:
            comparisons[f'{a}_vs_{b}'] = dict(delta_b_minus_a={k: models[b][k]-models[a][k]
                for k in ('accuracy', 'log_loss', 'brier', 'roc_auc', 'ece')},
                matched_coverage=[dict(fraction=x['fraction'], n=x['n'], accuracy_a=x['accuracy'],
                    accuracy_b=z['accuracy'], accuracy_delta=z['accuracy']-x['accuracy'])
                    for x, z in zip(models[a]['top_confidence'], models[b]['top_confidence'])])
        results[target] = dict(train_positive_rate=float(train[column].mean()), models=models, comparisons=comparisons,
            hard_prediction_churn=paired(y, probabilities['logistic_compact'], probabilities['hgb_compact']),
            status='DEVELOPMENT_RESEARCH_ONLY', assessment=assess(models))
    return dict(protocol='ml007b_multi_market_baselines_v1', status='DEVELOPMENT_RESEARCH_ONLY',
        inputs=dict(features=str(features_path), sidecar=str(sidecar_path), audit=str(audit_path),
                    audit_sha256=sha256(audit_path), **hashes), population=population,
        target_registry=REGISTRY, target_encoding={'BTTS': '0=NO;1=YES', 'OVER_2_5': '0=UNDER;1=OVER'},
        feature_profiles={k: dict(identity='core_v1' if k == 'core' else compact.COMPACT_RECIPE_VERSION,
                                 count=len(v), features=list(v)) for k, v in profiles.items()},
        compact_recipe=dict(identity=compact.COMPACT_RECIPE_VERSION, definitions=definitions,
            sha256=hashlib.sha256(json.dumps(definitions, sort_keys=True, separators=(',', ':')).encode()).hexdigest()),
        train_interval=[START.isoformat(), SPLIT.isoformat()], validation_interval=[SPLIT.isoformat(), END.isoformat()],
        git_commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        versions=dict(sklearn=baseline.sklearn.__version__, numpy=np.__version__, pandas=pd.__version__),
        random_state=0, results=results, safety=dict(holdout_2025='UNTOUCHED', db_requests=0, external_api_requests=0,
            model_persistence=False, production_changes=False, calibration_fitting=False, tuning=False),
        conventions=dict(brier='mean((p-y)^2)', pr_auc='average precision (non-interpolated)',
            ece='count-weighted absolute observed-positive-rate minus mean p, fixed 10 equal-width bins',
            bins='[lower, upper), final bin includes 1', top_fraction='ceil(n*fraction)',
            ranking_ties='confidence descending; UTC kickoff ascending; numeric match_id ascending'),
        warnings=['2024 is development validation only; no threshold selected or frozen.',
            'Correlated targets: no independence, joint probabilities, odds, EV or profitability inferred.',
            'Wilson intervals are descriptive; match dependence is not accounted for.', baseline.ARCHIVE_WARNING])


def assess(models):
    """Descriptive candidate screen by proper scores; never a production decision."""
    candidate = min(MODELS, key=lambda name: (models[name]['log_loss'], models[name]['brier']))
    m = models[candidate]
    reference = models['logistic_compact']
    primary = candidate != 'prior' and all(m[k] <= min(row[k] for row in models.values())
                                          for k in ('log_loss', 'brier'))
    discrimination = m['roc_auc'] >= reference['roc_auc']
    calibration = m['ece'] <= reference['ece']
    ranking = [dict(fraction=a['fraction'], accuracy_delta=a['accuracy']-r['accuracy'])
               for a, r in zip(m['top_confidence'], reference['top_confidence'])]
    ranking_support = all(row['accuracy_delta'] >= 0 for row in ranking)
    promising = primary and discrimination and calibration and ranking_support
    return dict(candidate=candidate, model_id=m['model_id'],
        label='DEVELOPMENT_CHALLENGER' if promising else 'MIXED_DEVELOPMENT_EVIDENCE',
        best_both_proper_scores=primary, auc_not_worse_than_logistic_compact=discrimination,
        ece_not_worse_than_logistic_compact=calibration, matched_ranking_vs_logistic_compact=ranking,
        production_frozen=False, threshold_selected=False,
        next_step='ML-007C walk-forward robustness' if promising else 'Review mixed evidence before ML-007C')


def console_report(report):
    lines = ['MAGICSCORE MULTI-MARKET BASELINES', 'DATA',
        *[f'{k} rows: {v["eligible"]}' for k, v in report['population']['periods'].items()], '2025 UNTOUCHED']
    for target, result in report['results'].items():
        lines += [target, 'MODEL                 ACC      LOGLOSS    BRIER     AUC      ECE']
        for name, m in result['models'].items():
            lines.append(f'{name:21} ' + ' '.join(f'{m[k]:.6f}' for k in ('accuracy', 'log_loss', 'brier', 'roc_auc', 'ece')))
        lines.append('Confidence buckets: HGB COMPACT fixed ladder (descriptive; no threshold selected)')
        for row in result['models']['hgb_compact']['confidence_thresholds']:
            acc = 'null' if row['accuracy'] is None else f"{row['accuracy']:.4f}"
            lines.append(f" >= {row['threshold']:.2f}: n={row['n']} coverage={row['coverage']:.4f} accuracy={acc}")
    lines.append('MODEL COMPARISON')
    for target, result in report['results'].items():
        a = result.get('assessment', assess(result['models']))
        lines.append(f"{target}: {a['model_id']} — {a['label']}; {a['next_step']}")
    lines.append('NEXT VERDICT: development only; 2025 sealed; no production freeze or threshold selection')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--features', default='datasets/ml003b_core_train2020_2023_validation2024.csv')
    parser.add_argument('--sidecar', default='datasets/ml007a4_market_targets_2020_2024.csv')
    parser.add_argument('--audit', default='artifacts/ml/ml007a4_market_target_population.json')
    parser.add_argument('--output', default='artifacts/ml/ml007b_multi_market_baselines.json')
    args = parser.parse_args()
    if Path(args.output).exists() or Path(args.output).suffix != '.json':
        parser.error('Output must be a new .json file')
    report = run(args.features, args.sidecar, args.audit, progress=lambda s: print(s, flush=True))
    baseline.write_report(report, args.output)
    print(console_report(report))


if __name__ == '__main__':
    main()
