"""Frozen estimator fitting and immutable artifact serialization."""

import hashlib
import json
import os
import platform
from pathlib import Path

import joblib
import numpy as np
import scipy
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

from .constants import (HGB_COMMON_PARAMETERS, MODEL_VERSION, FORM_HALF_LIFE_DAYS,
                        ELO_HALF_LIFE_DAYS, AD_HALF_LIFE_DAYS, frozen_constants)
from .features import DIRECT_FEATURES, SOS_FEATURES, build_training_samples


ARTIFACT_FILENAMES = ("sos_home.joblib", "sos_away.joblib", "direct_1x2.joblib")


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fit_and_save(cutoff, output_dir, *, form_half_life=FORM_HALF_LIFE_DAYS,
                 elo_half_life=ELO_HALF_LIFE_DAYS, ad_half_life=AD_HALF_LIFE_DAYS):
    if min(form_half_life, elo_half_life, ad_half_life) <= 0:
        raise ValueError("Half-lives must be positive")
    check_output_dir(output_dir)

    samples = build_training_samples(cutoff, form_half_life=form_half_life,
                                     elo_half_life=elo_half_life)
    return fit_samples_and_save(cutoff, output_dir, samples, DIRECT_FEATURES, SOS_FEATURES,
                                form_half_life=form_half_life, elo_half_life=elo_half_life,
                                ad_half_life=ad_half_life)


def check_output_dir(output_dir):
    output_dir = Path(output_dir).expanduser().resolve()
    final_paths = [output_dir / name for name in (*ARTIFACT_FILENAMES, "manifest.json")]
    existing = [str(path) for path in final_paths if path.exists()]
    if existing:
        raise FileExistsError("Refusing to overwrite immutable artifacts: " + ", ".join(existing))


def fit_samples_and_save(cutoff, output_dir, samples, direct_schema, sos_schema, *,
                         candidate_config=None, form_half_life=FORM_HALF_LIFE_DAYS,
                         elo_half_life=ELO_HALF_LIFE_DAYS, ad_half_life=AD_HALF_LIFE_DAYS,
                         model_version=MODEL_VERSION, training_universe=None):
    """Fit one frozen schema from already-built chronological samples."""
    check_output_dir(output_dir)
    output_dir = Path(output_dir).expanduser().resolve()
    if min(form_half_life, elo_half_life, ad_half_life) <= 0:
        raise ValueError("Half-lives must be positive")
    if not samples:
        raise ValueError("No eligible training samples before cutoff")

    direct_x = np.asarray([row.direct_features for row in samples], dtype=float)
    sos_x = np.asarray([row.sos_features for row in samples], dtype=float)
    home_y = np.asarray([row.home_goals for row in samples], dtype=float)
    away_y = np.asarray([row.away_goals for row in samples], dtype=float)
    outcome_y = np.asarray([row.outcome for row in samples], dtype=int)

    sos_home = HistGradientBoostingRegressor(loss="poisson", **HGB_COMMON_PARAMETERS)
    sos_away = HistGradientBoostingRegressor(loss="poisson", **HGB_COMMON_PARAMETERS)
    direct = HistGradientBoostingClassifier(loss="log_loss", **HGB_COMMON_PARAMETERS)
    sos_home.fit(sos_x, home_y)
    sos_away.fit(sos_x, away_y)
    direct.fit(direct_x, outcome_y)
    if list(direct.classes_) != [0, 1, 2]:
        raise ValueError(f"Unexpected direct class order: {direct.classes_.tolist()}")

    output_dir.mkdir(parents=True, exist_ok=True)

    models = dict(zip(ARTIFACT_FILENAMES, (sos_home, sos_away, direct)))
    temporary_paths = []
    try:
        for name, model in models.items():
            temporary = output_dir / f".{name}.tmp"
            if temporary.exists():
                raise FileExistsError(f"Refusing to overwrite temporary artifact: {temporary}")
            joblib.dump(model, temporary)
            temporary_paths.append(temporary)
        for temporary, name in zip(temporary_paths, ARTIFACT_FILENAMES):
            os.replace(temporary, output_dir / name)

        hashes = {name: _sha256(output_dir / name) for name in ARTIFACT_FILENAMES}
        manifest = {
            "model_version": model_version,
            "fit_cutoff": cutoff.isoformat(),
            "frozen_constants": frozen_constants(form_half_life=form_half_life,
                elo_half_life=elo_half_life, ad_half_life=ad_half_life),
            "features": {
                "direct": list(direct_schema),
                "sos_poisson": list(sos_schema),
            },
            "sklearn_version": sklearn.__version__,
            "scipy_version": scipy.__version__,
            "python_version": platform.python_version(),
            "training_sample_count": len(samples),
            "sha256": hashes,
        }
        if candidate_config is not None:
            manifest["candidate_config"] = candidate_config.manifest_value()
        if training_universe is not None:
            manifest["training_universe"] = training_universe
            manifest["training_target_count"] = len(samples)
        manifest_temp = output_dir / ".manifest.json.tmp"
        manifest_temp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        os.replace(manifest_temp, output_dir / "manifest.json")
    except Exception:
        for temporary in temporary_paths:
            if temporary.exists():
                temporary.unlink()
        raise
    return manifest
