"""ML-004C: unsupervised coverage audit followed by one frozen semantic ablation."""
from datetime import datetime, timezone
import hashlib
import resource
import sys
from time import perf_counter

import numpy as np
import pandas as pd
from scipy.stats import rankdata
from threadpoolctl import threadpool_limits

from football.services.point_in_time import STATS, WINDOWS
from predictions.services import core_vs_stats as previous
from predictions.services import global_1x2_baseline as baseline
from predictions.services import stats_value_decomposition as decomposition
from predictions.services.feature_registry import COLUMN_REGISTRY, STATISTICS
from predictions.services.high_confidence_policy_audit import BOUNDS, THRESHOLD

COMPACT_RECIPE_VERSION = 'core_compact_coverage_v1'


def coverage_structure():
    """Validate the Cartesian schema against both registry and rolling producer."""
    registered = tuple(n for n in decomposition.feature_sets()['coverage']
                       if COLUMN_REGISTRY[n].layer == 'statistics')
    expected = {f'{side}_{scope}_last_{window}_{stat}_count':
                dict(side=side, scope=scope, window=window, statistic=stat)
                for side in ('home', 'away') for scope in ('overall', 'venue')
                for window in WINDOWS for stat in STATISTICS}
    if STATS != STATISTICS or WINDOWS != (5, 10, 20) or len(registered) != 192 or set(registered) != set(expected):
        raise ValueError('Coverage schema/producer contract changed')
    for name in registered:
        spec = COLUMN_REGISTRY[name]
        if (spec.role, spec.group, spec.source) != ('feature', 'coverage', 'rolling_api_football_statistics'):
            raise ValueError('Unsafe coverage source: ' + name)
    return {name: expected[name] for name in registered}


def count_matrix(frame, structure):
    x = frame[list(structure)].to_numpy(dtype=float)
    limits = np.array([s['window'] for s in structure.values()])
    if not np.isfinite(x).all() or (x < 0).any() or (x > limits).any() or (x != np.floor(x)).any():
        raise ValueError('Invalid historical coverage counts')
    return x


def compact_definitions(structure):
    result = {}
    for side in ('home', 'away'):
        sources = [n for n, s in structure.items() if s['side'] == side]
        for label, operation, subset in (
            ('any_history', 'any_positive', sources),
            ('available_measurements_count', 'positive_count', sources),
            *((f'coverage_last{w}_mean', 'mean', [n for n in sources if structure[n]['window'] == w]) for w in WINDOWS),
            *((f'coverage_{s}_mean', 'mean', [n for n in sources if structure[n]['scope'] == s]) for s in ('overall', 'venue')),
            ('coverage_min', 'min', sources), ('coverage_max', 'max', sources),
        ):
            result[f'{side}_stats_{label}'] = dict(operation=operation, sources=subset,
                normalization='none' if operation in ('any_positive', 'positive_count') else 'each count / its window size')
    return result


def compact_features(counts, structure):
    x = count_matrix(counts, structure)
    positions = {n: i for i, n in enumerate(structure)}
    depth = x / np.array([s['window'] for s in structure.values()])
    result = {}
    for name, definition in compact_definitions(structure).items():
        indices = [positions[n] for n in definition['sources']]
        op = definition['operation']
        values = x[:, indices] if op in ('any_positive', 'positive_count') else depth[:, indices]
        result[name] = ((values > 0).any(axis=1).astype(float) if op == 'any_positive' else
                        (values > 0).sum(axis=1).astype(float) if op == 'positive_count' else
                        getattr(values, op)(axis=1))
    return pd.DataFrame(result, index=counts.index)


def redundancy(counts):
    """Counts only, no labels/metadata; all rows supplied must be TRAIN."""
    names = list(counts)
    x = counts.to_numpy(dtype=float)
    if not len(x) or not np.isfinite(x).all():
        raise ValueError('Redundancy requires nonempty finite counts')
    hashes, duplicates = {}, []
    for i, n in enumerate(names):
        key = hashlib.sha256(x[:, i].tobytes()).hexdigest()
        hashes.setdefault(key, []).append(n)
    duplicates = [v for v in hashes.values() if len(v) > 1]
    with threadpool_limits(limits=1):
        def correlation(a):
            a = a - a.mean(axis=0)
            norm = np.sqrt((a*a).sum(axis=0))
            a /= np.where(norm == 0, 1, norm)
            return a.T @ a
        pearson = correlation(x)
        spearman = correlation(rankdata(x, axis=0))
    constant = np.ptp(x, axis=0) == 0
    pairs, near, edges = [], [], []
    for i in range(len(names)):
        for j in range(i+1, len(names)):
            equal = float(np.mean(x[:, i] == x[:, j]))
            valid = not (constant[i] or constant[j])
            p, s = (float(np.clip(a[i, j], -1, 1)) if valid else None for a in (pearson, spearman))
            pairs.append(dict(a=names[i], b=names[j], pearson=p, spearman=s, equal_fraction=equal))
            if .99 <= equal < 1:
                near.append(dict(a=names[i], b=names[j], equal_fraction=equal))
            if valid and p >= .98 and s >= .98:
                edges.append((i, j))
    parent = list(range(len(names)))
    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i
    for i, j in edges:
        parent[root(j)] = root(i)
    groups = {}
    for i, n in enumerate(names):
        groups.setdefault(root(i), []).append(n)
    summaries = {n: dict(unique_values=int(len(np.unique(x[:, i]))), zero_fraction=float(np.mean(x[:, i] == 0)),
                        **dict(zip(('p25', 'median', 'p75'), map(float, np.percentile(x[:, i], [25, 50, 75])))))
                 for i, n in enumerate(names)}
    return dict(rows=len(x), scope='TRAIN only; no target', exact_duplicate_groups=duplicates,
                distinct_columns=len(hashes), near_identical_definition='99% <= equal-row fraction <100%',
                near_identical_pairs=near, columns=summaries, pairwise=pairs,
                co_movement_definition='Connected components of edges with Pearson AND Spearman >=0.98; transitive, not cliques',
                co_movement_groups=list(groups.values()), constant_columns=[n for i, n in enumerate(names) if constant[i]])


def distribution(values):
    return dict(mean=float(np.mean(values)), **dict(zip(('min', 'p25', 'median', 'p75', 'p95', 'max'),
                map(float, np.percentile(values, [0, 25, 50, 75, 95, 100])))))


def provider_patterns(frame, counts, structure):
    """Metadata/counts only; group definitions never receive a target."""
    x = count_matrix(counts, structure)
    available = (x > 0).any(axis=1)
    depth = (x / np.array([s['window'] for s in structure.values()])).mean(axis=1)
    audit = frame.copy()
    audit['available'], audit['depth'] = available, depth
    audit['year'] = audit.start_timestamp.dt.year.astype(str)
    audit['month'] = audit.start_timestamp.dt.strftime('%Y-%m')
    audit['history_maturity'] = np.where(baseline.history_masks(audit)['mature_history'], 'mature_history', 'cold_limited_history')
    def grouped(keys, data=audit):
        rows = []
        for key, group in data.groupby(keys, dropna=False, sort=True):
            key = key if isinstance(key, tuple) else (key,)
            rows.append(dict(group={n: str(v) for n, v in zip(keys, key)}, rows=len(group),
                stats_history_percent=100*float(group.available.mean()), mean_depth=float(group.depth.mean())))
        return sorted(rows, key=lambda r: (-r['rows'], str(r['group'])))
    team = pd.concat([audit[['available', 'depth', f'{s}_team_id']].rename(columns={f'{s}_team_id': 'team_id'}) for s in ('home', 'away')])
    # Team availability/depth describes that team's side, not its opponent.
    for i, side in enumerate(('home', 'away')):
        indices = [j for j, s in enumerate(structure.values()) if s['side'] == side]
        team.iloc[i*len(frame):(i+1)*len(frame), team.columns.get_loc('available')] = (x[:, indices] > 0).any(axis=1)
        team.iloc[i*len(frame):(i+1)*len(frame), team.columns.get_loc('depth')] = (x[:, indices] / np.array([structure[n]['window'] for n in structure if structure[n]['side'] == side])).mean(axis=1)
    return dict(scope='TRAIN only, unsupervised', year=grouped(['year']), month=grouped(['month']),
        tournaments=grouped(['tournament_id', 'tournament_name']), competition_seasons=grouped(['tournament_id', 'season_id']),
        teams=grouped(['team_id'], team), history_maturity=grouped(['history_maturity']),
        tournament_by_year=grouped(['tournament_id', 'year']),
        aggregate_depth=distribution(depth), aggregate_raw_count=distribution(x.mean(axis=1)),
        depth_definition='Mean of 192 count/window fractions; overlapping windows are not independent matches',
        competition_limitation='No separate competition/provider metadata; tournament+season is the available competition-season proxy')


def concentration(frame, y, p):
    selected = p.max(axis=1) >= THRESHOLD
    predicted = np.asarray(baseline.CLASSES)[p.argmax(axis=1)]
    rows = []
    for key, positions in frame.groupby('tournament_id', dropna=False).indices.items():
        positions = np.asarray(positions)
        mask = selected[positions]
        n = int(mask.sum())
        if n:
            rows.append(dict(tournament_id=str(key), selected=n,
                correct=int(np.sum(predicted[positions][mask] == y[positions][mask]))))
    rows.sort(key=lambda r: (-r['selected'], r['tournament_id']))
    n = int(selected.sum())
    return dict(tournaments_represented=len(rows), selected=n,
        **{f'top{k}_share': sum(r['selected'] for r in rows[:k])/n if n else None for k in (1, 5, 10)},
        by_tournament=rows)


def evaluation(frame, p):
    y = frame.target_result.to_numpy()
    masks = baseline.history_masks(frame)
    available = decomposition.stats_available(frame)
    masks.update(stats_history_available=available, stats_history_unavailable=~available)
    def segment(mask):
        return dict(**decomposition.metrics(y[mask], p[mask]), fixed_075=decomposition.policy(y[mask], p[mask]))
    return dict(history_segments={n: segment(m) for n, m in masks.items() if n != 'all_rows'},
        monthly={f'2024-{m:02d}': segment((frame.start_timestamp.dt.month == m).to_numpy()) for m in range(1, 13)},
        quarterly={f'2024-Q{q}': segment((frame.start_timestamp.dt.quarter == q).to_numpy()) for q in range(1, 5)},
        tournament_concentration=concentration(frame, y, p))


def peak_rss():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == 'darwin' else 1024)


def compare(dataset, *, progress=None):
    started = perf_counter()
    structure = coverage_structure()
    features = decomposition.feature_sets()
    intervals = baseline.date_intervals(**BOUNDS)
    baseline.validate_csv_header(dataset, 'core_stats_v1', strict=True)
    previous.preflight_dates(dataset, intervals)
    train, validation, ignored = baseline.load_splits(dataset, intervals, features['coverage'], profile='core_stats_v1', numeric_read=True)
    metadata_columns = ['tournament_id', 'tournament_name', 'season_id', 'home_team_id', 'away_team_id']
    meta = pd.read_csv(dataset, usecols=['match_id', *metadata_columns], dtype='string').set_index('match_id')
    if meta.index.duplicated().any():
        raise ValueError('Duplicate metadata match ID')
    for frame in (train, validation):
        aligned = meta.reindex(frame.match_id.astype(str))
        for n in metadata_columns:
            frame[n] = aligned[n].fillna('UNKNOWN').to_numpy()
        count_matrix(frame, structure)
    del meta
    runtime = dict(load_seconds=perf_counter()-started)
    if progress:
        progress('Auditing TRAIN counts and metadata only; no target-based selection')
    audit_start = perf_counter()
    redundant = redundancy(train[list(structure)])
    patterns = provider_patterns(train[['start_timestamp', 'home_prior_matches', 'away_prior_matches', *metadata_columns]], train[list(structure)], structure)
    runtime['audit_seconds'] = perf_counter()-audit_start
    # Frozen schema-derived definitions; no metric is computed before this point.
    definitions = compact_definitions(structure)
    if progress:
        progress(f'Audit complete: {redundant["distinct_columns"]} distinct count columns; deriving {len(definitions)} frozen summaries')
    transform_start = perf_counter()
    train = pd.concat([train, compact_features(train[list(structure)], structure)], axis=1)
    validation = pd.concat([validation, compact_features(validation[list(structure)], structure)], axis=1)
    runtime['compact_transform_seconds'] = perf_counter()-transform_start
    sets = dict(core=features['core'], compact=(*features['core'], *definitions), coverage=features['coverage'])
    models, policies = {}, {}
    diagnostics = {k: {} for k in ('history_segments', 'monthly', 'quarterly', 'tournament_concentration')}
    for name, columns in sets.items():
        if train[list(columns)].isna().all().any():
            raise ValueError('All-null train features; no columns dropped')
        pipeline, p, seconds, evaluation_start = baseline.fit_probabilities(train, validation, columns, name, progress)
        if pipeline.named_steps['scaler'].n_features_in_ != len(columns):
            raise ValueError('Preprocessing dropped features')
        y = validation.target_result.to_numpy()
        models[name] = dict(feature_count=len(columns), features=list(columns), parameters=dict(baseline.LOGISTIC_PARAMETERS),
            methodology_version=baseline.METHODOLOGY_VERSION, iterations=pipeline.named_steps['classifier'].n_iter_.tolist(), **decomposition.metrics(y, p))
        policies[name] = decomposition.policy(y, p)
        for key, value in evaluation(validation, p).items():
            diagnostics[key][name] = value
        runtime[name] = dict(feature_count=len(columns), fit_seconds=seconds, evaluation_seconds=perf_counter()-evaluation_start,
                             process_peak_rss_mib=peak_rss())
        del pipeline
    comparisons = {f'{a}_vs_{b}': dict(global_metrics=decomposition.deltas(models[a], models[b]),
        fixed_075={k+'_delta': policies[a][k]-policies[b][k] if policies[a][k] is not None and policies[b][k] is not None else None
                   for k in ('n', 'coverage', 'accuracy', 'mean_confidence')})
        for a, b in (('compact', 'core'), ('coverage', 'core'), ('compact', 'coverage'))}
    runtime.update(total_seconds=perf_counter()-started, process_peak_rss_mib=peak_rss())
    return dict(protocol_version='ml004c_coverage_signal_audit_v1', status='PROVISIONAL_RESEARCH_RESULT',
        generated_at=datetime.now(timezone.utc).isoformat(), dataset=str(dataset), threshold=THRESHOLD,
        train=baseline.period_report(train, intervals[0]) | previous.identity(train.match_id.tolist()),
        validation=baseline.period_report(validation, intervals[1]) | previous.identity(validation.match_id.tolist()),
        ignored_rows=ignored, final_test=dict(locked=True, evaluated=False, features_read=False),
        coverage_structure=structure, redundancy=redundant, temporal_provider_patterns=patterns,
        compact_feature_definitions=definitions, models=models, fixed_075=policies, comparisons=comparisons,
        runtime=runtime, **diagnostics,
        runtime_versions=dict(numpy=np.__version__, pandas=pd.__version__, sklearn=baseline.sklearn.__version__),
        history_criterion='ML-003B: cold iff either prior-match count <5; mature is complement. ML-004B: stats available iff any registered statistics count >0.',
        warnings=[baseline.ARCHIVE_WARNING, '2025 remains locked. No values, xG, PCA, tuning or supervised selection.',
            'Counts describe historical normalized-statistics availability/depth; may encode football history and provider coverage patterns. Not classified as leakage absent future/target evidence.',
            'No provider identity/ingestion timestamps in CSV; observational associations cannot establish provider causality or historical availability at ingestion time.',
            'available_measurements_count counts 96 statistic/scope/window cells per side, not 16 distinct statistic types.',
            'RSS per model is cumulative process lifetime high-water mark, not isolated model memory. Evaluation time includes prediction and diagnostics.',
            'Wilson intervals are nominal; matches may be dependent. Validation comparisons are descriptive, not model selection.'])
