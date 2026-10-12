"""One chronological database pass for the four isolated ablations."""

from itertools import groupby
from pathlib import Path

from .ablations import ABLATION_NAMES, ARTIFACT_NAMES, config_for, feature_schemas
from .constants import TRAINING_START_YEAR
from .features import FeatureState, TrainingSample, finished_statistics
from .training import check_output_dir, fit_samples_and_save


def build_ablation_samples(cutoff, names=ABLATION_NAMES, progress=None):
    """Score every simultaneous target before applying any result at its kickoff.

    A/B/D share the ordinary Elo state. C uses the decayed Elo state. All
    candidates see the same match IDs, kickoff order, targets, and RAW rows.
    """
    names = tuple(names)
    for name in names:
        if name not in ABLATION_NAMES:
            raise ValueError(f"Not an ablation candidate: {name}")
        config_for(name)
    legacy_names = tuple(name for name in names if name != "elo-decay")
    legacy = FeatureState(elo_decay=False) if legacy_names else None
    decayed = FeatureState(elo_decay=True) if "elo-decay" in names else None
    state = legacy or decayed
    schemas = {name: feature_schemas(name) for name in names}
    samples = {name: [] for name in names}
    seen = set()
    row_count = 0
    rows = finished_statistics(before=cutoff).iterator(chunk_size=3000)
    for _, simultaneous in groupby(rows, key=lambda row: row.match.start_timestamp):
        pending = []
        for statistics in simultaneous:
            if statistics.match_id in seen:
                continue
            seen.add(statistics.match_id)
            pending.append(statistics)
            match = statistics.match
            if (match.start_timestamp.year >= TRAINING_START_YEAR and
                    state.ready(match.home_team_id, match.away_team_id)):
                ordinary = (legacy.build(match.home_team_id, match.away_team_id,
                                         match.start_timestamp) if legacy else None)
                decayed_elo = (decayed.build(match.home_team_id, match.away_team_id,
                                             match.start_timestamp) if decayed else None)
                home_goals = int(match.home_score)
                away_goals = int(match.away_score)
                outcome = 0 if home_goals > away_goals else (1 if home_goals == away_goals else 2)
                for name in names:
                    features = decayed_elo if name == "elo-decay" else ordinary
                    direct_schema, sos_schema = schemas[name]
                    samples[name].append(TrainingSample(
                        match_id=match.id, kickoff=match.start_timestamp,
                        home_goals=home_goals, away_goals=away_goals, outcome=outcome,
                        direct_features=tuple(features[key] for key in direct_schema),
                        sos_features=tuple(features[key] for key in sos_schema),
                    ))
        for statistics in pending:
            if legacy:
                legacy.update(statistics)
            if decayed:
                decayed.update(statistics)
            row_count += 1
            if progress and row_count % 100000 == 0:
                progress(f"training history rows {row_count:,}")
    ids = {name: tuple(row.match_id for row in rows) for name, rows in samples.items()}
    if len(set(ids.values())) != 1:
        raise ValueError("Ablation training universes differ")
    return samples


def fit_ablation_candidates(cutoff, output_root, names=ABLATION_NAMES, progress=None):
    names = tuple(names)
    output_root = Path(output_root).expanduser().resolve()
    for name in names:
        config_for(name)
        check_output_dir(output_root / ARTIFACT_NAMES[name])
    samples = build_ablation_samples(cutoff, names, progress)
    manifests = {}
    for name in names:
        if progress:
            progress(f"fitting {name}: {len(samples[name]):,} samples")
        direct_schema, sos_schema = feature_schemas(name)
        manifests[name] = fit_samples_and_save(
            cutoff, output_root / ARTIFACT_NAMES[name], samples[name],
            direct_schema, sos_schema, candidate_config=config_for(name),
        )
        del samples[name]
        if progress:
            progress(f"created immutable {name} artifact")
    return manifests
