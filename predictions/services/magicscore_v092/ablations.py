"""Frozen, single-component research configurations and feature schemas."""

from dataclasses import asdict, dataclass

from predictions.services.magicscore_v091.features import (
    DIRECT_FEATURES as BASE_DIRECT_FEATURES,
    SOS_FEATURES as BASE_SOS_FEATURES,
)

from .features import DIRECT_FEATURES as COMBINED_DIRECT_FEATURES
from .features import SOS_FEATURES as COMBINED_SOS_FEATURES
from .features import ROLLING_FEATURES


@dataclass(frozen=True)
class CandidateConfig:
    name: str
    use_recency_features: bool = False
    use_decayed_form: bool = False
    use_decayed_elo: bool = False
    use_decayed_attack_defense: bool = False

    def manifest_value(self):
        return asdict(self)


CANDIDATES = {
    "recency": CandidateConfig("recency", use_recency_features=True),
    "recency_aligned": CandidateConfig("recency_aligned", use_recency_features=True),
    "form-decay": CandidateConfig("form-decay", use_decayed_form=True),
    "elo-decay": CandidateConfig("elo-decay", use_decayed_elo=True),
    "ad-decay": CandidateConfig("ad-decay", use_decayed_attack_defense=True),
    "combined": CandidateConfig("combined", True, True, True, True),
}
ABLATION_NAMES = ("recency", "form-decay", "elo-decay", "ad-decay")
ARTIFACT_NAMES = {
    "recency": "magicscore_v092_ablation_recency",
    "form-decay": "magicscore_v092_ablation_form_decay",
    "elo-decay": "magicscore_v092_ablation_elo_decay",
    "ad-decay": "magicscore_v092_ablation_ad_decay",
}

_DECAYED_ROLLING = tuple(f"{name}_decay" for name in ROLLING_FEATURES)
_RECENCY = tuple(name for name in COMBINED_DIRECT_FEATURES
                 if name not in BASE_DIRECT_FEATURES and name not in _DECAYED_ROLLING)
_BASE_SOS_EXTRA = tuple(name for name in BASE_SOS_FEATURES
                        if name not in BASE_DIRECT_FEATURES)


def config_for(name):
    try:
        config = CANDIDATES[name]
    except KeyError as exc:
        raise ValueError(f"Unknown research candidate: {name}") from exc
    enabled = sum((config.use_recency_features, config.use_decayed_form,
                   config.use_decayed_elo, config.use_decayed_attack_defense))
    if name in (*ABLATION_NAMES, "recency_aligned") and enabled != 1:
        raise ValueError(f"Ablation {name} must enable exactly one component")
    if name == "combined" and enabled != 4:
        raise ValueError("Combined candidate must enable all four components")
    return config


def feature_schemas(name):
    config = config_for(name)
    if name == "combined":
        return COMBINED_DIRECT_FEATURES, COMBINED_SOS_FEATURES
    direct = tuple(BASE_DIRECT_FEATURES)
    if config.use_decayed_form:
        direct += _DECAYED_ROLLING
    if config.use_recency_features:
        direct += _RECENCY
    return direct, direct + _BASE_SOS_EXTRA
