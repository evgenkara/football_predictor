"""ML-007C: fixed expanding-window binary research, CSV only, no tuning."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import subprocess
from time import perf_counter
import warnings

import numpy as np
import pandas as pd
from sklearn.exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits

from predictions.services import multi_market_baselines as b

YEARS = (2022, 2023, 2024)
MODELS = ('prior', 'logistic_compact', 'hgb_core', 'hgb_compact')
METRICS = ('accuracy', 'balanced_accuracy', 'log_loss', 'brier', 'roc_auc', 'pr_auc', 'ece')
LOWER_BETTER = ('log_loss', 'brier', 'ece')
MIN_BIN_COUNT = 100
TINY_N = 100
# Fixed descriptive flags, declared before the experiment; never select a threshold.
INSTABILITY_GAP = .10
OVERCONFIDENCE_GAP = .05


def fold_masks(frame, year):
    dates = b.guard_identity(frame, 'start_timestamp')  # before any target access
    if year not in YEARS:
        raise ValueError('Only fixed development folds 2022/2023/2024 allowed')
    split = pd.Timestamp(f'{year}-01-01', tz='UTC')
    end = pd.Timestamp(f'{year+1}-01-01', tz='UTC')
    return (dates >= b.START) & (dates < split), (dates >= split) & (dates < end)


def prepare(features_path, sidecar_path, audit_path, reference_path):
    reference = json.loads(Path(reference_path).read_text())
    audit = json.loads(Path(audit_path).read_text())
    hashes = dict(source_feature_csv_sha256=b.sha256(features_path), target_sidecar_sha256=b.sha256(sidecar_path),
                  audit_sha256=b.sha256(audit_path), ml007b_artifact_sha256=b.sha256(reference_path))
    if (reference['protocol'] != 'ml007b_multi_market_baselines_v1'
            or reference['safety']['holdout_2025'] != 'UNTOUCHED'
            or any(hashes[k] != reference['inputs'][k] for k in
                   ('source_feature_csv_sha256', 'target_sidecar_sha256', 'audit_sha256'))
            or hashes['source_feature_csv_sha256'] != audit['metadata']['development_source_csv_sha256']
            or hashes['target_sidecar_sha256'] != audit['metadata']['target_sidecar_sha256']
            or audit['metadata']['target_registry_version'] != b.REGISTRY
            or reference['target_registry'] != b.REGISTRY
            or audit['overall_verdict'] != 'READY_FOR_MULTI_MARKET_BASELINES'
            or audit['hard_provenance_blockers']):
        raise ValueError('ML-007A4/ML-007B input hash/registry/readiness mismatch')
    # Both identity-only scans MUST finish before requesting target columns.
    ids = pd.read_csv(features_path, usecols=['match_id', 'start_timestamp', 'api_football_fixture_id'],
                      dtype='string', keep_default_na=False)
    b.guard_identity(ids, 'start_timestamp')
    side_ids = pd.read_csv(sidecar_path, usecols=['match_id', 'kickoff'], dtype='string', keep_default_na=False)
    b.guard_identity(side_ids, 'kickoff')
    del side_ids
    columns = ['match_id', 'kickoff', 'provider', 'provider_external_id', 'target_registry_version',
               'market_target_eligible', 'unavailable_reason', 'btts_yes', 'over_2_5']
    side = pd.read_csv(sidecar_path, usecols=columns, dtype='string', keep_default_na=False)
    selected, population = b.strict_join(ids, side, audit['population']['feature_rows'])
    for key in ('feature_rows', 'sidecar_rows', 'feature_match_ids_sha256', 'sidecar_match_ids_sha256'):
        if any(population[key] != old['population'][key] for old in (audit, reference)):
            raise ValueError('Population identity mismatch: ' + key)
    if population['unavailable_reasons'] != audit['unavailable_reasons'] or population != reference['population']:
        raise ValueError('Unavailable population mismatch')
    core = b.baseline.feature_sets()[0]
    structure = b.compact.coverage_structure()
    definitions = b.compact.compact_definitions(structure)
    profiles = dict(core=core, compact=(*core, *definitions))
    recipe_hash = hashlib.sha256(json.dumps(definitions, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if (len(core) != 130 or len(profiles['compact']) != 148
            or reference['compact_recipe'] != dict(identity=b.compact.COMPACT_RECIPE_VERSION,
                                                  definitions=definitions, sha256=recipe_hash)):
        raise ValueError('Compact recipe identity mismatch')
    for name, features in profiles.items():
        expected = dict(identity='core_v1' if name == 'core' else b.compact.COMPACT_RECIPE_VERSION,
                        count=len(features), features=list(features))
        if reference['feature_profiles'][name] != expected:
            raise ValueError('Feature profile identity mismatch')
    for target in b.TARGETS:
        for name in MODELS[1:]:
            params = b.baseline.LOGISTIC_PARAMETERS if name.startswith('logistic') else b.make_hgb().get_params()
            if reference['results'][target]['models'][name]['parameters'] != params:
                raise ValueError('Frozen model parameters differ from ML-007B')
    b.baseline.validate_csv_header(features_path, 'core_stats_v1', strict=True)
    # Bounded chunk preparation: allocate only the eligible, sorted 148-column matrix.
    matrix = np.empty((len(selected), len(profiles['compact'])), dtype=float)
    destination = np.full(len(ids), -1, dtype=np.int64)
    destination[selected.index.to_numpy()] = np.arange(len(selected))
    with pd.read_csv(features_path, usecols=[*core, *structure], dtype=float, chunksize=10000) as reader:
        for chunk in reader:
            if np.isinf(chunk.to_numpy()).any():
                raise ValueError('Infinite feature value')
            dest = destination[chunk.index.to_numpy()]
            keep = dest >= 0
            derived = pd.concat([chunk[list(core)], b.compact.compact_features(chunk, structure)], axis=1)
            matrix[dest[keep]] = derived.to_numpy()[keep]
    frame = pd.DataFrame(matrix, columns=profiles['compact'])
    for column in ('match_id', 'start_timestamp', 'btts_yes', 'over_2_5'):
        frame[column] = selected[column].to_numpy()
    yearly = {}
    for year in range(2020, 2025):
        mask = pd.to_datetime(ids.start_timestamp, utc=True).dt.year.eq(year)
        safe = side.market_target_eligible.eq('1')
        yearly[str(year)] = dict(total=int(mask.sum()), eligible=int((mask & safe).sum()),
                                 unavailable=int((mask & ~safe).sum()))
    population = dict(population, yearly=yearly)
    return frame, profiles, population, hashes, reference


def fit_predict(name, train, validation, column, profiles):
    # Reject future/out-of-window frames before labels, features, fit or predict.
    td = b.guard_identity(train, 'start_timestamp')
    vd = b.guard_identity(validation, 'start_timestamp')
    year = int(vd.dt.year.iloc[0]) if len(vd) else None
    if year not in YEARS or train.empty or validation.empty:
        raise ValueError('Empty/invalid fold')
    split = pd.Timestamp(f'{year}-01-01', tz='UTC')
    end = pd.Timestamp(f'{year+1}-01-01', tz='UTC')
    if not (td < split).all() or not ((vd >= split) & (vd < end)).all():
        raise ValueError('Future rows in train or validation outside fixed fold')
    if name not in MODELS:
        raise ValueError('No other algorithms or tuning allowed')
    yt, yv = train[column].to_numpy(), validation[column].to_numpy()
    if set(yt) != {0, 1} or set(yv) != {0, 1}:
        raise ValueError('Both classes required in train and validation')
    if name == 'prior':
        return b.prior_probability(yt, len(yv)), dict(feature_count=0, parameters=dict(train_positive_rate=float(yt.mean())),
                                                     fit_seconds=0., predict_seconds=0.)
    family, profile = name.split('_')
    features = list(profiles[profile])
    x = train[features]
    if x.isna().all().any():
        raise ValueError('All-null TRAIN feature')
    model = b.baseline.make_pipeline() if family == 'logistic' else b.make_hgb()
    with threadpool_limits(limits=1), warnings.catch_warnings():
        warnings.simplefilter('error', ConvergenceWarning)
        started = perf_counter()
        model.fit(x, yt)
        fit_seconds = perf_counter() - started
        started = perf_counter()
        p = model.predict_proba(validation[features])[:, 1]
        predict_seconds = perf_counter() - started
    if list(model.classes_) != [0, 1] or model.n_features_in_ != len(features):
        raise ValueError('Estimator class/feature contract mismatch')
    if family == 'hgb' and (model.do_early_stopping_ or model.n_iter_ != 200):
        raise ValueError('Fixed HGB iteration contract violated')
    return p, dict(feature_count=len(features), profile=profile,
        parameters=dict(b.baseline.LOGISTIC_PARAMETERS if family == 'logistic' else model.get_params()),
        preprocessing='train median then train StandardScaler' if family == 'logistic' else 'native NaN',
        iterations=model.named_steps['classifier'].n_iter_.tolist() if family == 'logistic' else model.n_iter_,
        fit_seconds=fit_seconds, predict_seconds=predict_seconds)


def paired(y, logistic, hgb):
    a, z = logistic >= .5, hgb >= .5
    ac, zc = a == y, z == y
    return dict(same_predictions=int((a == z).sum()), changed_predictions=int((a != z).sum()),
        changed_share=float((a != z).mean()), both_correct=int((ac & zc).sum()),
        both_wrong=int((~ac & ~zc).sum()), logistic_correct_hgb_wrong=int((ac & ~zc).sum()),
        hgb_correct_logistic_wrong=int((~ac & zc).sum()))


def comparison(a, z):
    return dict(delta_b_minus_a={k: z[k]-a[k] for k in METRICS},
        matched_top_fractions=[dict(fraction=x['fraction'], n=x['n'], accuracy_a=x['accuracy'],
            accuracy_b=y['accuracy'], accuracy_delta=y['accuracy']-x['accuracy'],
            mean_confidence_delta=y['mean_confidence']-x['mean_confidence'])
            for x, y in zip(a['top_confidence'], z['top_confidence'])])


def summarize(folds, key):
    deltas = [folds[str(y)]['comparisons'][key]['delta_b_minus_a'] for y in YEARS]
    weights = [folds[str(y)]['validation_n'] for y in YEARS]
    wins, losses, ties = {}, {}, {}
    for metric in METRICS:
        sign = -1 if metric in LOWER_BETTER else 1
        wins[metric] = [y for y, d in zip(YEARS, deltas) if sign*d[metric] > 0]
        losses[metric] = [y for y, d in zip(YEARS, deltas) if sign*d[metric] < 0]
        ties[metric] = [y for y, d in zip(YEARS, deltas) if d[metric] == 0]
    ranking_wins = {str(f): sum(next(r for r in folds[str(y)]['comparisons'][key]['matched_top_fractions']
        if r['fraction'] == f)['accuracy_delta'] > 0 for y in YEARS) for f in b.FRACTIONS}
    return dict(folds=3, wins={k: len(v) for k, v in wins.items()}, winning_years=wins,
        losing_years=losses, tied_years=ties, top_fraction_accuracy_wins=ranking_wins,
        mean_deltas={k: float(np.mean([d[k] for d in deltas])) for k in METRICS},
        validation_n_weighted_deltas={k: float(np.average([d[k] for d in deltas], weights=weights)) for k in METRICS},
        aggregate_label='DESCRIPTIVE WALK-FORWARD AGGREGATE',
        aggregate_caveat='Weighted yearly metrics; not a single model, holdout, pooled AUC/ECE or final generalization estimate.')


def confidence_robustness(folds):
    result = {}
    for name in MODELS[1:]:
        tables = []
        for kind, values, field in [('confidence_thresholds', (.65, .70, .75, .80), 'threshold'),
                                     ('top_confidence', (.05, .10), 'fraction')]:
            for value in values:
                rows = []
                for year in YEARS:
                    row = next(r for r in folds[str(year)]['models'][name][kind] if r[field] == value)
                    rows.append(dict(year=year, **row, tiny_n=row['n'] < TINY_N,
                        confidence_minus_accuracy=(row['mean_confidence']-row['accuracy']) if row['n'] else None))
                accuracies = [r['accuracy'] for r in rows if r['n']]
                span = max(accuracies)-min(accuracies) if accuracies else None
                tables.append(dict(kind=kind, value=value, years=rows,
                    absent_years=[r['year'] for r in rows if not r['n']], accuracy_range=span,
                    large_accuracy_instability=span is not None and span >= INSTABILITY_GAP,
                    systematic_overconfidence=all(r['n'] >= TINY_N and
                        r['confidence_minus_accuracy'] >= OVERCONFIDENCE_GAP for r in rows)))
        result[name] = tables
    return result


def assessment(folds, hgl, cvc):
    """Conservative, predeclared research screen; no composite score or tuning."""
    hg = [folds[str(y)]['models']['hgb_compact'] for y in YEARS]
    proper = all(hgl['wins'][m] == 3 for m in ('log_loss', 'brier'))
    ranking = hgl['wins']['roc_auc'] == 3 and hgl['top_fraction_accuracy_wins']['0.05'] >= 2
    calibrated = all(m['ece'] <= .02 for m in hg)
    above_prior = all(all(folds[str(y)]['models']['hgb_compact'][m] <
        folds[str(y)]['models']['prior'][m] for m in ('log_loss', 'brier')) for y in YEARS)
    robust = proper and ranking and calibrated and above_prior
    failed = not above_prior or all(hgl['wins'][m] == 0 for m in ('log_loss', 'brier', 'roc_auc'))
    verdict = 'ROBUST_DEVELOPMENT_CHALLENGER' if robust else ('NOT_ROBUST' if failed else 'MIXED_TEMPORAL_EVIDENCE')
    if all(cvc['wins'][m] == 3 for m in ('log_loss', 'brier', 'roc_auc')) and cvc['mean_deltas']['ece'] <= 0:
        profile = 'HGB_COMPACT_PREFERRED'
    elif all(len(cvc['losing_years'][m]) == 3 for m in ('log_loss', 'brier', 'roc_auc')) and cvc['mean_deltas']['ece'] >= 0:
        profile = 'HGB_CORE_PREFERRED'
    else:
        profile = 'CORE_COMPACT_DIFFERENCE_INCONCLUSIVE'
    return dict(market_verdict=verdict, feature_profile_verdict=profile,
        value_layer_readiness='READY_FOR_VALUE_LAYER_RESEARCH' if robust else 'MORE_MODEL_RESEARCH_REQUIRED',
        evidence=dict(proper_scores_win_every_year=proper, auc_and_top5_ranking_support=ranking,
                      every_year_ece_at_most_002=calibrated, proper_scores_better_than_prior_every_year=above_prior),
        production_freeze=False, threshold_selected=False,
        limitations='Research screen only. Tail sample size, direction concentration and temporal accuracy instability remain descriptive caveats.')


def run(features_path, sidecar_path, audit_path, reference_path, progress=print):
    started = perf_counter()
    frame, profiles, population, hashes, reference = prepare(features_path, sidecar_path, audit_path, reference_path)
    load_seconds = perf_counter()-started
    results = {t: dict(folds={}) for t in b.TARGETS}
    definitions = []
    for year in YEARS:
        tm, vm = fold_masks(frame, year)
        train, validation = frame.loc[tm], frame.loc[vm]
        fold = dict(year=year, train_interval=[b.START.isoformat(), f'{year}-01-01T00:00:00+00:00'],
            validation_interval=[f'{year}-01-01T00:00:00+00:00', f'{year+1}-01-01T00:00:00+00:00'],
            train_n=len(train), validation_n=len(validation), train_match_ids_sha256=b.identity(train),
            validation_match_ids_sha256=b.identity(validation), train_max_kickoff=train.start_timestamp.max().isoformat(),
            validation_min_kickoff=validation.start_timestamp.min().isoformat(),
            validation_max_kickoff=validation.start_timestamp.max().isoformat())
        definitions.append(fold)
        progress(f'DATA {year}: train={len(train)} validation={len(validation)}; 2025 UNTOUCHED')
        for target, (column, _) in b.TARGETS.items():
            models, probabilities = {}, {}
            for name in MODELS:
                progress(f'{year} {target} {name}: fitting (one thread)')
                p, info = fit_predict(name, train, validation, column, profiles)
                y = validation[column].to_numpy()
                diagnostics = b.diagnostics(y, p, validation)
                for row in diagnostics['confidence_thresholds']:
                    row['selected_n'] = row['n']
                gaps = [r['absolute_calibration_gap'] for r in diagnostics['calibration'] if r['count'] >= MIN_BIN_COUNT]
                models[name] = dict(**info, **diagnostics, max_supported_calibration_gap=max(gaps) if gaps else None,
                    train_positive_rate=float(train[column].mean()), validation_positive_rate=float(y.mean()),
                    mean_predicted_positive_probability=float(p.mean()), mean_prediction_minus_observed=float(p.mean()-y.mean()))
                probabilities[name] = p
                progress(f'{year} {target} {name}: logloss={diagnostics["log_loss"]:.6f}; fit={info["fit_seconds"]:.1f}s')
            comparisons = dict(hgb_vs_logistic=comparison(models['logistic_compact'], models['hgb_compact']),
                               compact_vs_core=comparison(models['hgb_core'], models['hgb_compact']))
            results[target]['folds'][str(year)] = dict(train_n=len(train), validation_n=len(validation), models=models,
                comparisons=comparisons, paired_correctness=paired(y, probabilities['logistic_compact'], probabilities['hgb_compact']))
        del train, validation
    for target, result in results.items():
        folds = result['folds']
        hgl, cvc = (summarize(folds, key) for key in ('hgb_vs_logistic', 'compact_vs_core'))
        result.update(hgb_vs_logistic=hgl, compact_vs_core=cvc, confidence_robustness=confidence_robustness(folds),
                      assessment=assessment(folds, hgl, cvc))
        # Same 2024 population/configuration must reproduce the historical baseline.
        differences = {name: {k: folds['2024']['models'][name][k]-reference['results'][target]['models'][name][k]
                              for k in METRICS} for name in MODELS}
        if any(abs(v) > 1e-10 for row in differences.values() for v in row.values()):
            raise ValueError('2024 ML-007B metric reproduction mismatch')
        result['ml007b_2024_reproduction'] = dict(tolerance=1e-10, passed=True, metric_deltas=differences)
    return dict(protocol='ml007c_multi_market_walk_forward_v1', status='DEVELOPMENT_RESEARCH_ONLY',
        inputs=dict(features=str(features_path), sidecar=str(sidecar_path), audit=str(audit_path),
                    ml007b_artifact=str(reference_path), **hashes), population=population,
        feature_profiles=reference['feature_profiles'], compact_recipe=reference['compact_recipe'],
        target_registry=b.REGISTRY, target_encoding=reference['target_encoding'], fold_definitions=definitions,
        random_state=0, versions=dict(numpy=np.__version__, pandas=pd.__version__, sklearn=b.baseline.sklearn.__version__),
        git_commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        results=results, safety=dict(reference['safety'], raw_fixture_access=False, score_access=False,
            validation_fitting=False, future_fold_training=False, threads=1),
        conventions=dict(reference['conventions'], delta='B minus A: HGB COMPACT minus Logistic COMPACT or HGB CORE',
            lower_is_better=list(LOWER_BETTER), max_gap_min_bin_count=MIN_BIN_COUNT, tiny_selection_n_below=TINY_N,
            large_accuracy_instability_at_least=INSTABILITY_GAP, systematic_overconfidence_gap_at_least=OVERCONFIDENCE_GAP,
            systematic_overconfidence_requires='all three years with n >= 100',
            research_verdict_rule='All-year log loss/Brier/AUC wins vs Logistic COMPACT, top5 wins >=2, ECE <=.02 every year, both proper scores beat prior every year.',
            profile_rule='Prefer a profile only with all-year log loss/Brier/AUC wins and non-worse mean ECE; otherwise inconclusive.',
            timings='Operational measurements vary; deterministic scientific payload excludes performance and model fit/predict seconds.'),
        performance=dict(data_load_seconds=load_seconds, total_runtime_seconds=perf_counter()-started,
                         peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024),
        warnings=reference['warnings'] + ['2022/2023/2024 are development walk-forward validations; no independent final holdout.',
            'Later training reuses earlier validation rows by the prescribed expanding-window design.',
            'Readiness means future strictly point-in-time bookmaker audit only; no odds, ROI or EV evaluated.'])


def console_report(report):
    lines = ['MAGICSCORE MULTI-MARKET WALK-FORWARD', 'DATA', '2025 UNTOUCHED']
    for fold in report['fold_definitions']:
        lines.append(f"{fold['year']}: train={fold['train_n']} validation={fold['validation_n']}")
    for target, result in report['results'].items():
        lines += [target, 'YEAR MODEL                 ACC      LOGLOSS   BRIER    AUC      ECE']
        for year, fold in result['folds'].items():
            for name, m in fold['models'].items():
                lines.append(f'{year} {name:21} ' + ' '.join(f'{m[k]:.6f}' for k in ('accuracy', 'log_loss', 'brier', 'roc_auc', 'ece')))
        for key, title in [('hgb_vs_logistic', 'HGB vs LOGISTIC'), ('compact_vs_core', 'CORE vs COMPACT (COMPACT wins)')]:
            lines.append(title + ': ' + ', '.join(f'{k}={v}/3' for k, v in result[key]['wins'].items()))
        lines.append('Confidence robustness: HGB COMPACT (all years; descriptive)')
        for table in result['confidence_robustness']['hgb_compact']:
            lines.append(f"{table['kind']} {table['value']}: instability={table['large_accuracy_instability']}, systematic_overconfidence={table['systematic_overconfidence']}")
            for r in table['years']:
                lines.append(f"  {r['year']} n={r['n']} acc={r['accuracy']} confidence={r['mean_confidence']} positive_share={r['positive_prediction_share']} tiny={r['tiny_n']}")
        lines.append(target + ' VERDICT: ' + result['assessment']['market_verdict'])
        lines.append('FEATURE PROFILE: ' + result['assessment']['feature_profile_verdict'])
    lines.append('VALUE-LAYER READINESS')
    for target, result in report['results'].items():
        lines.append(target + ': ' + result['assessment']['value_layer_readiness'])
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--features', default='datasets/ml003b_core_train2020_2023_validation2024.csv')
    parser.add_argument('--sidecar', default='datasets/ml007a4_market_targets_2020_2024.csv')
    parser.add_argument('--audit', default='artifacts/ml/ml007a4_market_target_population.json')
    parser.add_argument('--reference', default='artifacts/ml/ml007b_multi_market_baselines.json')
    parser.add_argument('--output', default='artifacts/ml/ml007c_multi_market_walk_forward.json')
    args = parser.parse_args()
    if Path(args.output).exists() or Path(args.output).suffix != '.json':
        parser.error('Output must be a new .json file')
    report = run(args.features, args.sidecar, args.audit, args.reference, progress=lambda s: print(s, flush=True))
    b.baseline.write_report(report, args.output)
    print(console_report(report))


if __name__ == '__main__':
    main()
