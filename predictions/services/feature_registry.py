"""Explicit ML-003A V1 column contracts; no data access or feature calculation."""
import csv
import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from predictions.services.global_dataset import (
    COLUMNS, METADATA_COLUMNS, SCHEMA_VERSION, TARGET_COLUMNS,
)

REGISTRY_VERSION = "global_api_football_feature_registry_v1"
DEFAULT_PROFILE = "core_v1"
GROUPS = (
    "core_form", "core_goals", "core_venue", "core_elo",
    "core_rest/history", "statistics", "xg", "coverage",
)
# These are versioned declarations, not inferred from substrings. Changes to the
# exporter must be reviewed explicitly before changing this registry/profile V1.
FORM = ("points_per_match", "win_rate", "draw_rate", "loss_rate")
GOALS = ("goals_for_avg", "goals_against_avg", "goal_difference_avg",
         "clean_sheet_rate", "failed_to_score_rate")
STATISTICS = (
    "shots", "shots_on_goal", "shots_off_goal", "blocked_shots",
    "shots_inside_box", "shots_outside_box", "possession", "corners",
    "offsides", "fouls", "yellow_cards", "red_cards", "goalkeeper_saves",
    "passes", "passes_accurate", "passes_pct",
)
SCHEMA_SHA256 = "1b7c2899c2e16ac1b807ead0271c4b716a4614ffc0a2fcd8b54496d00ad2f6d5"


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    name: str
    role: str
    group: str
    source: str
    optionality: str  # Value availability, NOT permission to omit schema columns.
    layer: str  # Separates stats/xG coverage from CORE coverage.


def _build_registry():
    entries = {}

    def add(name, role, group, source, optionality="always", layer="core"):
        if name in entries:
            raise ValueError(f"Duplicate registry column: {name}")
        entries[name] = ColumnSpec(name, role, group, source, optionality, layer)

    for name in METADATA_COLUMNS:
        add(name, "metadata", "metadata", "canonical_match", layer="metadata")
    # Fixture identity comes from the canonical ExternalMatchId mapping.
    for side in ("home", "away"):
        add(f"{side}_prior_matches", "feature", "coverage", "rolling_results")
        add(f"{side}_days_since_previous_match", "feature", "core_rest/history",
            "rolling_results", "nullable_without_history")
        for scope in ("overall", "venue"):
            for window in (5, 10, 20):
                prefix = f"{side}_{scope}_last_{window}_"
                add(prefix + "matches", "feature", "coverage", "rolling_results")
                for names, group in ((FORM, "core_form"), (GOALS, "core_goals")):
                    for name in names:
                        add(prefix + name, "feature",
                            "core_venue" if scope == "venue" else group,
                            "rolling_results", "nullable_without_history")
                for names, layer in ((STATISTICS, "statistics"), (("xg",), "xg")):
                    for name in names:
                        add(prefix + name + "_avg", "feature", layer,
                            "rolling_api_football_statistics", "nullable_without_observations", layer)
                        add(prefix + name + "_count", "feature", "coverage",
                            "rolling_api_football_statistics", layer=layer)
    for name in ("elo_home", "elo_away", "elo_diff", "elo_expected_home"):
        add(name, "feature", "core_elo", "elo")
    for name in ("elo_home_matches", "elo_away_matches"):
        add(name, "feature", "coverage", "elo")
    for name in TARGET_COLUMNS:
        add(name, "target", "target",
            "canonical_match" if name in ("target_home_goals", "target_away_goals") else "derived",
            layer="target")

    if len(COLUMNS) != len(set(COLUMNS)) or set(entries) != set(COLUMNS):
        raise ValueError("Registry does not cover the ML-002 schema exactly")
    if hashlib.sha256("\n".join(COLUMNS).encode()).hexdigest() != SCHEMA_SHA256:
        raise ValueError("ML-002 schema changed: explicitly version/review the registry")
    return MappingProxyType({name: entries[name] for name in COLUMNS})


COLUMN_REGISTRY = _build_registry()


def validate_feature_columns(columns):
    """Hard guard for any proposed model matrix, including custom selections."""
    columns = tuple(columns)
    duplicates = [name for name, count in Counter(columns).items() if count > 1]
    unknown = [name for name in columns if name not in COLUMN_REGISTRY]
    targets = [name for name in columns if name in TARGET_COLUMNS]
    metadata = [name for name in columns if name in METADATA_COLUMNS]
    errors = [("duplicate features", duplicates), ("unknown features", unknown),
              ("target leakage", targets), ("metadata in features", metadata)]
    messages = [f"{label}: {', '.join(names)}" for label, names in errors if names]
    if messages:
        raise ValueError("; ".join(messages))
    return columns


def _profile(layers):
    return validate_feature_columns(
        spec.name for spec in COLUMN_REGISTRY.values()
        if spec.role == "feature" and spec.layer in layers
    )


FEATURE_PROFILES = MappingProxyType({
    "core_v1": _profile(("core",)),
    "core_stats_v1": _profile(("core", "statistics")),
    "core_stats_xg_v1": _profile(("core", "statistics", "xg")),
    "full_research_v1": _profile(("core", "statistics", "xg")),
})


def get_feature_profile(name=DEFAULT_PROFILE):
    """Return an immutable tuple in ML-002 schema order."""
    try:
        columns = FEATURE_PROFILES[name]
    except KeyError:
        raise ValueError(f"Unknown feature profile: {name}") from None
    return validate_feature_columns(columns)


def get_metadata_columns():
    return METADATA_COLUMNS


def get_target_columns():
    return TARGET_COLUMNS


def describe_profile(name=DEFAULT_PROFILE):
    columns = get_feature_profile(name)
    specs = [COLUMN_REGISTRY[column] for column in columns]
    return {
        "dataset_schema": SCHEMA_VERSION, "registry_version": REGISTRY_VERSION,
        "profile": name, "feature_count": len(columns),
        "groups": {group: sum(s.group == group for s in specs) for group in GROUPS},
        # Layer totals include their coverage/count indicators.
        "statistics_features": sum(s.layer == "statistics" for s in specs),
        "xg_features": sum(s.layer == "xg" for s in specs),
        "targets_included": sum(s.role == "target" for s in specs),
        "features": columns,
    }


def validate_dataset_schema(columns, profile=DEFAULT_PROFILE, *, strict=False):
    """Reject unknowns in all modes; strict requires the exact ordered ML-002 header.

    Non-strict accepts known-column subsets/reordering but requires all metadata,
    all targets and every selected feature. This validates names only, not values.
    """
    columns = tuple(columns)
    features = get_feature_profile(profile)
    present = set(columns)
    errors = []
    checks = (
        ("duplicate columns", [n for n, c in Counter(columns).items() if c > 1]),
        ("unknown columns", [n for n in columns if n not in COLUMN_REGISTRY]),
        ("missing required metadata", [n for n in METADATA_COLUMNS if n not in present]),
        ("missing targets", [n for n in TARGET_COLUMNS if n not in present]),
        ("missing selected profile features", [n for n in features if n not in present]),
    )
    for label, names in checks:
        if names:
            errors.append(f"{label}: {', '.join(names)}")
    if strict and columns != COLUMNS:
        errors.append("strict schema mismatch: expected all ML-002 columns in schema order")
    if errors:
        raise ValueError("; ".join(errors))
    return {"valid": True, "column_count": len(columns), "strict": strict,
            "dataset_schema": SCHEMA_VERSION, "profile": profile}


def validate_csv_header(path, profile=DEFAULT_PROFILE, *, strict=False):
    """Read only the first CSV record; never materialize dataset rows."""
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        columns = next(csv.reader(stream, strict=True), ())
    return validate_dataset_schema(columns, profile, strict=strict)
