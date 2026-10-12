"""Frozen configuration for Magicscore Model Arena v1."""

from datetime import datetime, timezone


ARENA_VERSION = "v1"
PROVIDER = "api_football"

# 2022 is warm-up history for rolling state.
HISTORY_START = datetime(2022, 1, 1, tzinfo=timezone.utc)

# Train model parameters only on 2023-2024 targets.
TRAIN_START = datetime(2023, 1, 1, tzinfo=timezone.utc)
TRAIN_END = datetime(2025, 1, 1, tzinfo=timezone.utc)

# Model-selection period.
DEVELOPMENT_START = TRAIN_END
DEVELOPMENT_END = datetime(2026, 1, 1, tzinfo=timezone.utc)

# Historical archive validation.
# It is NOT treated as pristine prospective validation.
ARCHIVE_HOLDOUT_START = DEVELOPMENT_END
ARCHIVE_HOLDOUT_END = datetime(2026, 9, 1, tzinfo=timezone.utc)


def frozen_config():
    return {
        "arena_version": ARENA_VERSION,
        "provider": PROVIDER,
        "history_start": HISTORY_START.isoformat(),
        "train": {
            "start": TRAIN_START.isoformat(),
            "end_exclusive": TRAIN_END.isoformat(),
        },
        "development": {
            "start": DEVELOPMENT_START.isoformat(),
            "end_exclusive": DEVELOPMENT_END.isoformat(),
        },
        "archive_holdout": {
            "start": ARCHIVE_HOLDOUT_START.isoformat(),
            "end_exclusive": ARCHIVE_HOLDOUT_END.isoformat(),
            "label": (
                "ARCHIVE HOLDOUT — "
                "NOT FINAL PROSPECTIVE VALIDATION"
            ),
        },
        "same_kickoff_rule": (
            "Build/predict every match at one kickoff before "
            "applying any result from that kickoff."
        ),
    }
