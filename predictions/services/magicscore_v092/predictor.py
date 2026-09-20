"""Artifact loading, state reconstruction, and final v0.9.2 inference."""

import hashlib
import json
from pathlib import Path

import joblib
import numpy as np

from .ablations import config_for, feature_schemas
from .attack_defense import AttackDefenseState
from .constants import (
    FORM_HALF_LIFE_DAYS,
    ELO_HALF_LIFE_DAYS,
    AD_HALF_LIFE_DAYS,
    ATTACK_DEFENSE_WEIGHT,
    DIRECT_1X2_WEIGHT,
    HIGH_CONFIDENCE_THRESHOLD,
    HGB_COMMON_PARAMETERS,
    LAMBDA_MAX,
    LAMBDA_MIN,
    MODEL_VERSION,
    SOS_POISSON_WEIGHT,
    frozen_constants,
)
from .features import DIRECT_FEATURES, SOS_FEATURES, FeatureState, feature_vector, finished_statistics
from .markets import poisson_1x2
from .training import ARTIFACT_FILENAMES

RECENCY_SHADOW_VERSION = "magicscore_1x2_v0.9.2_recency_shadow"


def combine_probabilities(attack_defense, sos_poisson, direct):
    values = np.asarray(
        [
            ATTACK_DEFENSE_WEIGHT * attack_defense[f"p_{outcome}"]
            + SOS_POISSON_WEIGHT * sos_poisson[f"p_{outcome}"]
            + DIRECT_1X2_WEIGHT * direct[f"p_{outcome}"]
            for outcome in ("home", "draw", "away")
        ],
        dtype=float,
    )
    values /= values.sum()
    confidence = float(values.max())
    labels = ("H", "D", "A")
    return {
        "p_home": float(values[0]),
        "p_draw": float(values[1]),
        "p_away": float(values[2]),
        "predicted_outcome": labels[int(values.argmax())],
        "confidence": confidence,
        "high_confidence": confidence >= HIGH_CONFIDENCE_THRESHOLD,
    }


class MagicscoreV092Predictor:
    def __init__(self, artifact_dir, *, form_half_life=FORM_HALF_LIFE_DAYS,
                 elo_half_life=ELO_HALF_LIFE_DAYS, ad_half_life=AD_HALF_LIFE_DAYS,
                 candidate="combined"):
        self.artifact_dir = Path(artifact_dir).expanduser().resolve()
        self.candidate = config_for(candidate)
        self.direct_features, self.sos_features = feature_schemas(candidate)
        self.expected_constants = frozen_constants(form_half_life=form_half_life,
            elo_half_life=elo_half_life, ad_half_life=ad_half_life)
        self.manifest = self._load_manifest()
        self._validate_artifacts()
        self.sos_home = joblib.load(self.artifact_dir / "sos_home.joblib")
        self.sos_away = joblib.load(self.artifact_dir / "sos_away.joblib")
        self.direct_model = joblib.load(self.artifact_dir / "direct_1x2.joblib")
        self._validate_models()

    def _validate_models(self):
        for model, loss, feature_count in (
            (self.sos_home, "poisson", len(self.sos_features)),
            (self.sos_away, "poisson", len(self.sos_features)),
            (self.direct_model, "log_loss", len(self.direct_features)),
        ):
            parameters = model.get_params()
            if parameters.get("loss") != loss or any(
                parameters.get(name) != value
                for name, value in HGB_COMMON_PARAMETERS.items()
            ):
                raise ValueError("Artifact estimator parameters do not match v0.9.2")
            if model.n_features_in_ != feature_count:
                raise ValueError("Artifact estimator feature count does not match v0.9.2")
        if list(self.direct_model.classes_) != [0, 1, 2]:
            raise ValueError("Direct artifact class order is not [0, 1, 2]")

    def _load_manifest(self):
        with (self.artifact_dir / "manifest.json").open() as stream:
            manifest = json.load(stream)
        expected_version = (RECENCY_SHADOW_VERSION if self.candidate.name == "recency_aligned"
                            else MODEL_VERSION)
        if manifest.get("model_version") != expected_version:
            raise ValueError("Artifact model version does not match v0.9.2")
        if self.candidate.name == "recency_aligned":
            universe = manifest.get("training_universe", {})
            if (universe.get("name") != "v091_aligned" or
                    universe.get("target_count") != manifest.get("training_sample_count") or
                    universe.get("target_ids_sha256") is None):
                raise ValueError("Aligned artifact training universe metadata is invalid")
        if manifest.get("frozen_constants") != self.expected_constants:
            raise ValueError("Artifact frozen constants do not match v0.9.2")
        expected_config = self.candidate.manifest_value()
        actual_config = manifest.get("candidate_config")
        if actual_config != expected_config:
            if not (self.candidate.name == "combined" and actual_config is None):
                raise ValueError("Artifact candidate configuration does not match requested ablation")
        features = manifest.get("features", {})
        if features.get("direct") != list(self.direct_features):
            raise ValueError("Direct artifact feature schema does not match v0.9.2")
        if features.get("sos_poisson") != list(self.sos_features):
            raise ValueError("SOS artifact feature schema does not match v0.9.2")
        return manifest

    def _validate_artifacts(self):
        expected_hashes = self.manifest.get("sha256", {})
        for name in ARTIFACT_FILENAMES:
            digest = hashlib.sha256((self.artifact_dir / name).read_bytes()).hexdigest()
            if digest != expected_hashes.get(name):
                raise ValueError(f"Artifact SHA256 mismatch: {name}")

    def prepare_batch(self, as_of):
        """Replay eligible history once for leakage-safe predictions at ``as_of``."""
        constants = self.manifest["frozen_constants"]
        candidate = getattr(self, "candidate", config_for("combined"))
        feature_state = FeatureState(constants["form_half_life_days"],
            constants["elo_half_life_days"], elo_decay=candidate.use_decayed_elo)
        attack_defense_state = AttackDefenseState(constants["ad_half_life_days"],
            decay_enabled=candidate.use_decayed_attack_defense)
        seen = set()
        for statistics in finished_statistics(
            before=as_of, available_before=as_of
        ).iterator(chunk_size=3000):
            if statistics.match_id in seen:
                continue
            seen.add(statistics.match_id)
            historical = statistics.match
            feature_state.update(statistics)
            attack_defense_state.update(
                historical.home_team_id,
                historical.away_team_id,
                historical.tournament_id,
                int(historical.home_score),
                int(historical.away_score),
                historical.start_timestamp,
            )

        return MagicscoreV092BatchContext(
            predictor=self,
            as_of=as_of,
            feature_state=feature_state,
            attack_defense_state=attack_defense_state,
        )

    def predict(self, match, as_of):
        """Legacy single-match inference, retained as the parity reference path."""
        if as_of >= match.start_timestamp:
            raise ValueError("as_of must be strictly before target kickoff")
        return self.prepare_batch(as_of).predict(match)


class MagicscoreV092BatchContext:
    """Immutable-at-inference historical context shared by one prospective batch."""

    def __init__(self, *, predictor, as_of, feature_state, attack_defense_state):
        self.predictor = predictor
        self.as_of = as_of
        self.feature_state = feature_state
        self.attack_defense_state = attack_defense_state

    def predict(self, match):
        if self.as_of >= match.start_timestamp:
            raise ValueError("as_of must be strictly before target kickoff")

        if not self.feature_state.ready(match.home_team_id, match.away_team_id):
            raise ValueError("Both target teams require at least 5 prior matches")
        features = self.feature_state.build(match.home_team_id, match.away_team_id, self.as_of)
        direct_schema = getattr(self.predictor, "direct_features", DIRECT_FEATURES)
        sos_schema = getattr(self.predictor, "sos_features", SOS_FEATURES)
        direct_probabilities = self.predictor.direct_model.predict_proba(
            feature_vector(features, direct_schema)
        )[0]
        direct = {
            "p_home": float(direct_probabilities[0]),
            "p_draw": float(direct_probabilities[1]),
            "p_away": float(direct_probabilities[2]),
        }

        sos_x = feature_vector(features, sos_schema)
        lambda_home = float(
            np.clip(self.predictor.sos_home.predict(sos_x)[0], LAMBDA_MIN, LAMBDA_MAX)
        )
        lambda_away = float(
            np.clip(self.predictor.sos_away.predict(sos_x)[0], LAMBDA_MIN, LAMBDA_MAX)
        )
        sos_poisson = {
            "lambda_home": lambda_home,
            "lambda_away": lambda_away,
            **poisson_1x2(lambda_home, lambda_away),
        }
        attack_defense = self.attack_defense_state.predict(
            match.home_team_id, match.away_team_id, match.tournament_id, self.as_of
        )
        final = combine_probabilities(attack_defense, sos_poisson, direct)
        return {
            "model_version": self.predictor.manifest.get("model_version", MODEL_VERSION),
            **final,
            "attack_defense": attack_defense,
            "sos_poisson": sos_poisson,
            "direct": direct,
            "metadata": {
                "fit_cutoff": self.predictor.manifest["fit_cutoff"],
                "as_of": self.as_of.isoformat(),
                "data_cutoff": self.as_of.isoformat(),
                "history_start": self.predictor.manifest["frozen_constants"].get(
                    "history_start", "2022-01-01T00:00:00+00:00"
                ),
                "historical_match_count": self.feature_state.processed_matches,
                "latest_historical_kickoff": (
                    self.feature_state.last_kickoff.isoformat()
                    if self.feature_state.last_kickoff is not None
                    else None
                ),
                "target_match_id": match.id,
                "target_kickoff": match.start_timestamp.isoformat(),
                "reliability_inputs": {name: (float(features[name]) if np.isfinite(features[name]) else None) for name in (
                    "home_days_since_last_match", "away_days_since_last_match",
                    "home_matches_last_30d", "away_matches_last_30d",
                    "home_raw_value_coverage", "away_raw_value_coverage",
                    "home_elo_matches", "away_elo_matches",
                )},
                "feature_cutoff_rule": (
                    "historical kickoff < as_of and statistics created < as_of; "
                    "target excluded"
                ),
            },
        }
