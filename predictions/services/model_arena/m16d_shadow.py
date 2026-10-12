"""Prospective-only M16D coherent goal-distribution shadow.

Scientific contract
-------------------
BASELINE
    JOINT market latent Poisson lambda.

CHALLENGER
    Frozen M16D residual estimator.

Markets
    O/U 1.5
    O/U 2.5
    O/U 3.5

One immutable candidate row is stored per match before kickoff.

No Official Picks.
No product output.
No automatic promotion.
No retrospective backfill.
No model/threshold tuning after freeze.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import subprocess

import joblib
import numpy as np
from django.core.management.base import CommandError

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot

from .goal_distribution_m16d import (
    L2_LAMBDA,
    M16D_FEATURES,
    TARGET_LINES,
    GoalDistributionM16D,
    build_distribution_features,
    fit_goal_distribution_m16d,
    joint_market_lambda,
    poisson_over,
)

from .interfaces import ArenaTarget
from .market_universe_audit import (
    normalize_snapshot,
    snapshot_valid,
)
from .models.context_features import ContextFeatureState
from .models.poisson_context import predict_lambdas
from .post_holdout import build_post_holdout_targets
from .totals_m14 import no_vig


EXPERIMENT = "m16d_goal_distribution_shadow_v1"

ROOT = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_shadow_v1"
)

FREEZE_FILE = "prospective_freeze.json"
FREEZE_SHA_FILE = "prospective_freeze.sha256"
MODEL_FILE = "m16d_model.joblib"
MANIFEST_FILE = "manifest.json"

CANDIDATES_FILE = "prospective_candidates.jsonl"
SETTLEMENTS_FILE = "prospective_settlements.jsonl"

REPORT_JSON_FILE = "prospective_report.json"
REPORT_TXT_FILE = "prospective_report.txt"

TRAINING_CUTOFF = (
    "2026-09-15T00:00:00+00:00"
)

CHECKPOINTS = (
    100,
    250,
    500,
)

M2B_MODEL_PATH = Path(
    "artifacts/model_arena/v1/"
    "models/m2b_poisson_context/models.joblib"
)

MARKET_INVENTORY_PATH = Path(
    "artifacts/model_arena/"
    "market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

PINNED_SOURCE_PATHS = {
    "m16d_shadow_source": Path(
        "predictions/services/model_arena/"
        "m16d_shadow.py"
    ),
    "m16d_source": Path(
        "predictions/services/model_arena/"
        "goal_distribution_m16d.py"
    ),
    "arena_interfaces_source": Path(
        "predictions/services/model_arena/"
        "interfaces.py"
    ),
    "totals_m14_source": Path(
        "predictions/services/model_arena/"
        "totals_m14.py"
    ),
    "market_normalizer_source": Path(
        "predictions/services/model_arena/"
        "market_universe_audit.py"
    ),
    "context_features_source": Path(
        "predictions/services/model_arena/"
        "models/context_features.py"
    ),
    "poisson_context_source": Path(
        "predictions/services/model_arena/"
        "models/poisson_context.py"
    ),
    "post_holdout_source": Path(
        "predictions/services/model_arena/"
        "post_holdout.py"
    ),
}


def sha256(
    path: Path,
) -> str:
    path = Path(path)

    h = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(
                1024 * 1024
            ),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def aware(
    value,
) -> datetime:
    if isinstance(
        value,
        str,
    ):
        value = datetime.fromisoformat(
            value
        )

    if value.tzinfo is None:
        raise ValueError(
            "Naive timestamp"
        )

    return value


def read_json(
    path,
):
    return json.loads(
        Path(path).read_text(
            encoding="utf-8"
        )
    )


def read_jsonl(
    path,
):
    path = Path(path)

    if not path.exists():
        return []

    return [
        json.loads(line)
        for line
        in path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]


def append_jsonl(
    path,
    rows,
):
    rows = list(rows)

    if not rows:
        return

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open(
        "a",
        encoding="utf-8",
    ) as stream:
        for row in rows:
            stream.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    separators=(
                        ",",
                        ":",
                    ),
                    allow_nan=False,
                )
                + "\n"
            )


def atomic_json(
    path,
    payload,
):
    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = path.with_suffix(
        path.suffix + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    tmp.replace(path)


def asset_record(
    path,
):
    path = Path(path)

    if not path.is_file():
        raise CommandError(
            f"Missing pinned asset: {path}"
        )

    return {
        "path": str(path),
        "sha256": sha256(path),
    }


def current_git_commit():
    return subprocess.check_output(
        [
            "git",
            "rev-parse",
            "HEAD",
        ],
        text=True,
    ).strip()


def create_freeze(
    root=ROOT,
    *,
    now,
):
    """Create exactly one immutable M16D prospective freeze."""

    root = Path(root)

    targets = (
        FREEZE_FILE,
        FREEZE_SHA_FILE,
        MODEL_FILE,
        MANIFEST_FILE,
    )

    existing = [
        name
        for name in targets
        if (
            root / name
        ).exists()
    ]

    if existing:
        raise CommandError(
            "M16D prospective freeze already "
            f"exists: {existing}"
        )

    if aware(now) <= aware(
        TRAINING_CUTOFF
    ):
        raise CommandError(
            "Freeze time must be after "
            "training cutoff"
        )

    for path in (
        M2B_MODEL_PATH,
        MARKET_INVENTORY_PATH,
        *PINNED_SOURCE_PATHS.values(),
    ):
        if not path.is_file():
            raise CommandError(
                f"Missing freeze dependency: {path}"
            )

    # Reuse the exact development-universe builder,
    # which is explicitly pre-cutoff.
    from predictions.management.commands.run_magicscore_goal_distribution_m16d import (
        build_rows,
    )

    rows, _, _ = build_rows()

    if not rows:
        raise CommandError(
            "No M16D development rows"
        )

    if any(
        aware(row["kickoff"])
        >= aware(TRAINING_CUTOFF)
        for row in rows
    ):
        raise CommandError(
            "Post-cutoff row entered "
            "M16D freeze training"
        )

    model = (
        fit_goal_distribution_m16d(
            rows
        )
    )

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    model_path = (
        root / MODEL_FILE
    )

    joblib.dump(
        model,
        model_path,
    )

    assets = {
        "m16d_model": (
            asset_record(
                model_path
            )
        ),
        "m2b_model": (
            asset_record(
                M2B_MODEL_PATH
            )
        ),
        "market_inventory": (
            asset_record(
                MARKET_INVENTORY_PATH
            )
        ),
    }

    for (
        name,
        path,
    ) in PINNED_SOURCE_PATHS.items():
        assets[name] = (
            asset_record(path)
        )

    manifest = {
        "schema_version": 1,
        "experiment": EXPERIMENT,
        "created_at": (
            aware(now).isoformat()
        ),
        "source_commit": (
            current_git_commit()
        ),
        "training_cutoff_exclusive": (
            TRAINING_CUTOFF
        ),
        "training_matches": len(rows),
        "target_lines": list(
            TARGET_LINES
        ),
        "feature_names": list(
            M16D_FEATURES
        ),
        "l2_lambda": float(
            L2_LAMBDA
        ),
        "model_sha256": (
            assets[
                "m16d_model"
            ][
                "sha256"
            ]
        ),
    }

    manifest_path = (
        root / MANIFEST_FILE
    )

    atomic_json(
        manifest_path,
        manifest,
    )

    assets[
        "manifest"
    ] = asset_record(
        manifest_path
    )

    freeze = {
        "schema_version": 1,
        "experiment": EXPERIMENT,
        "frozen_at": (
            aware(now).isoformat()
        ),
        "source_commit": (
            current_git_commit()
        ),

        "training_cutoff_exclusive": (
            TRAINING_CUTOFF
        ),
        "training_matches": len(rows),

        "target_lines": list(
            TARGET_LINES
        ),
        "feature_names": list(
            M16D_FEATURES
        ),
        "l2_lambda": float(
            L2_LAMBDA
        ),

        "scorer_checkpoints": list(
            CHECKPOINTS
        ),

        "baseline": (
            "JOINT_MARKET_LATENT_POISSON"
        ),
        "challenger": (
            "FROZEN_M16D_RESIDUAL_V1"
        ),

        "no_model_changes": True,
        "no_threshold_changes": True,
        "no_historical_backfill": True,
        "product_use": False,
        "official_picks_unchanged": True,
        "auto_promotion": False,

        "assets": assets,

        "estimator": {
            "intercept": float(
                model.intercept
            ),
            "coefficients": [
                float(value)
                for value
                in model.coefficients
            ],
            "scaler_mean": [
                float(value)
                for value
                in model.scaler.mean_
            ],
            "scaler_scale": [
                float(value)
                for value
                in model.scaler.scale_
            ],
        },
    }

    freeze_path = (
        root / FREEZE_FILE
    )

    atomic_json(
        freeze_path,
        freeze,
    )

    digest = sha256(
        freeze_path
    )

    (
        root / FREEZE_SHA_FILE
    ).write_text(
        f"{digest}  {FREEZE_FILE}\n",
        encoding="utf-8",
    )

    return (
        freeze,
        digest,
    )


def load_freeze(
    root=ROOT,
):
    root = Path(root)

    freeze_path = (
        root / FREEZE_FILE
    )

    sidecar = (
        root / FREEZE_SHA_FILE
    )

    if (
        not freeze_path.is_file()
        or not sidecar.is_file()
    ):
        raise CommandError(
            "M16D prospective freeze missing"
        )

    digest = sha256(
        freeze_path
    )

    expected = (
        sidecar
        .read_text(
            encoding="utf-8"
        )
        .split()[0]
    )

    if digest != expected:
        raise CommandError(
            "M16D prospective freeze "
            "hash mismatch"
        )

    freeze = read_json(
        freeze_path
    )

    required = {
        "experiment": EXPERIMENT,
        "training_cutoff_exclusive": (
            TRAINING_CUTOFF
        ),
        "target_lines": list(
            TARGET_LINES
        ),
        "feature_names": list(
            M16D_FEATURES
        ),
        "l2_lambda": float(
            L2_LAMBDA
        ),
        "scorer_checkpoints": list(
            CHECKPOINTS
        ),
        "baseline": (
            "JOINT_MARKET_LATENT_POISSON"
        ),
        "challenger": (
            "FROZEN_M16D_RESIDUAL_V1"
        ),
        "no_model_changes": True,
        "no_threshold_changes": True,
        "no_historical_backfill": True,
        "product_use": False,
        "official_picks_unchanged": True,
        "auto_promotion": False,
    }

    for key, value in (
        required.items()
    ):
        if freeze.get(
            key
        ) != value:
            raise CommandError(
                "M16D frozen contract "
                f"mismatch: {key}"
            )

    aware(
        freeze["frozen_at"]
    )

    for (
        name,
        record,
    ) in freeze[
        "assets"
    ].items():
        path = Path(
            record["path"]
        )

        if (
            not path.is_file()
            or sha256(path)
            != record["sha256"]
        ):
            raise CommandError(
                "M16D pinned asset "
                f"mismatch: {name}"
            )

    return (
        freeze,
        digest,
    )


def load_models(
    root=ROOT,
):
    freeze, digest = (
        load_freeze(root)
    )

    model_record = freeze[
        "assets"
    ][
        "m16d_model"
    ]

    model = joblib.load(
        model_record["path"]
    )

    if not isinstance(
        model,
        GoalDistributionM16D,
    ):
        raise CommandError(
            "Unexpected frozen M16D "
            "model type"
        )

    if (
        tuple(
            model.feature_names
        )
        != tuple(
            M16D_FEATURES
        )
        or float(
            model.l2_lambda
        )
        != float(
            L2_LAMBDA
        )
    ):
        raise CommandError(
            "Frozen M16D estimator "
            "schema mismatch"
        )

    estimator = freeze[
        "estimator"
    ]

    checks = (
        (
            np.asarray(
                model.coefficients,
                dtype=float,
            ),
            np.asarray(
                estimator[
                    "coefficients"
                ],
                dtype=float,
            ),
        ),
        (
            np.asarray(
                model.scaler.mean_,
                dtype=float,
            ),
            np.asarray(
                estimator[
                    "scaler_mean"
                ],
                dtype=float,
            ),
        ),
        (
            np.asarray(
                model.scaler.scale_,
                dtype=float,
            ),
            np.asarray(
                estimator[
                    "scaler_scale"
                ],
                dtype=float,
            ),
        ),
    )

    if (
        float(model.intercept)
        != float(
            estimator["intercept"]
        )
        or any(
            not np.array_equal(
                left,
                right,
            )
            for left, right
            in checks
        )
    ):
        raise CommandError(
            "Frozen M16D estimator "
            "parameters mismatch"
        )

    m2b = joblib.load(
        freeze[
            "assets"
        ][
            "m2b_model"
        ][
            "path"
        ]
    )

    return (
        freeze,
        digest,
        model,
        m2b,
    )


def _market_probability_keys(
    line,
):
    suffix = str(
        line
    ).replace(
        ".",
        ""
    )

    return {
        "market_over": (
            f"market_over_{suffix}"
        ),
        "market_under": (
            f"market_under_{suffix}"
        ),
        "joint_over": (
            f"joint_over_{suffix}"
        ),
        "joint_under": (
            f"joint_under_{suffix}"
        ),
        "m2b_over": (
            f"m2b_over_{suffix}"
        ),
        "m2b_under": (
            f"m2b_under_{suffix}"
        ),
        "m16d_over": (
            f"m16d_over_{suffix}"
        ),
        "m16d_under": (
            f"m16d_under_{suffix}"
        ),
        "odds_over": (
            f"odds_over_{suffix}"
        ),
        "odds_under": (
            f"odds_under_{suffix}"
        ),
        "bookmakers": (
            f"bookmaker_count_{suffix}"
        ),
    }


def extract_future_markets(
    snapshots,
    now,
):
    """Normalize current T24 snapshots using the frozen audit parser."""

    now = aware(now)

    reasons = Counter()

    by_match = {}

    for snapshot in snapshots:
        reasons[
            "snapshots_scanned"
        ] += 1

        if (
            snapshot.match.start_timestamp
            != snapshot.kickoff
            or snapshot.kickoff <= now
            or snapshot.match.status
            == "finished"
        ):
            reasons[
                "started_or_kickoff_mismatch"
            ] += 1
            continue

        source = {
            "match_id": (
                snapshot.match_id
            ),
            "kickoff": (
                snapshot.kickoff
            ),
            "captured_at": (
                snapshot.captured_at
            ),
            "source_updated_at": (
                snapshot.source_updated_at
            ),
            "available": (
                snapshot.available
            ),
            "raw_data": (
                snapshot.raw_data
            ),
            "as_of": now,
        }

        issue = snapshot_valid(
            source,
            now,
        )

        if issue:
            reasons[issue] += 1
            continue

        quality = defaultdict(
            Counter
        )

        normalized = [
            row
            for row
            in normalize_snapshot(
                source,
                quality,
            )
            if (
                row[
                    "market_family"
                ]
                == "TOTAL_GOALS"
                and row["line"]
                in TARGET_LINES
                and row["outcome"]
                in (
                    "OVER",
                    "UNDER",
                )
            )
        ]

        for key, value in (
            quality[
                "TOTAL_GOALS"
            ].items()
        ):
            reasons[
                f"normalization_{key}"
            ] += value

        grouped = defaultdict(
            list
        )

        for row in normalized:
            grouped[
                (
                    float(
                        row["line"]
                    ),
                    row["outcome"],
                )
            ].append(row)

        complete = {}

        for line in TARGET_LINES:
            over_rows = grouped.get(
                (
                    line,
                    "OVER",
                ),
                [],
            )

            under_rows = grouped.get(
                (
                    line,
                    "UNDER",
                ),
                [],
            )

            if (
                not over_rows
                or not under_rows
            ):
                continue

            # Normalizer normally returns one canonical row.
            # If aliases survive, choose the broadest
            # bookmaker aggregation deterministically.
            over = max(
                over_rows,
                key=lambda row: (
                    int(
                        row[
                            "bookmaker_count"
                        ]
                    ),
                    float(
                        row[
                            "median_odds"
                        ]
                    ),
                ),
            )

            under = max(
                under_rows,
                key=lambda row: (
                    int(
                        row[
                            "bookmaker_count"
                        ]
                    ),
                    float(
                        row[
                            "median_odds"
                        ]
                    ),
                ),
            )

            p_over, p_under = no_vig(
                float(
                    over[
                        "median_odds"
                    ]
                ),
                float(
                    under[
                        "median_odds"
                    ]
                ),
            )

            complete[line] = {
                "over": over,
                "under": under,
                "p_over": float(
                    p_over
                ),
                "p_under": float(
                    p_under
                ),
            }

        if set(
            complete
        ) != set(
            TARGET_LINES
        ):
            reasons[
                "incomplete_three_line_market"
            ] += 1
            continue

        previous = by_match.get(
            snapshot.match_id
        )

        if (
            previous is None
            or snapshot.captured_at
            > previous[0].captured_at
            or (
                snapshot.captured_at
                == previous[0].captured_at
                and snapshot.id
                > previous[0].id
            )
        ):
            by_match[
                snapshot.match_id
            ] = (
                snapshot,
                complete,
            )

    markets = sorted(
        by_match.values(),
        key=lambda item: (
            item[0].kickoff,
            item[0].match_id,
            item[0].id,
        ),
    )

    reasons[
        "complete_matches"
    ] = len(
        markets
    )

    return (
        markets,
        dict(reasons),
    )


def rebuild_m2b_features(
    matches,
    now,
):
    """Build current features from finished history only."""

    now = aware(now)

    state = ContextFeatureState()

    history = (
        build_post_holdout_targets(
            now
        )
    )

    for target in history:
        state.update(
            target
        )

    matches = sorted(
        matches,
        key=lambda match: (
            match.start_timestamp,
            match.id,
        ),
    )

    targets = [
        ArenaTarget(
            match_id=match.id,
            kickoff=(
                match.start_timestamp
            ),
            home_team_id=(
                match.home_team_id
            ),
            away_team_id=(
                match.away_team_id
            ),
            tournament_id=(
                match.tournament_id
            ),
            season_id=(
                match.season_id
            ),
            home_score=0,
            away_score=0,
        )
        for match in matches
    ]

    features = np.asarray(
        [
            state.build(
                target
            )
            for target in targets
        ],
        dtype=float,
    )

    return (
        len(history),
        features,
        targets,
    )


def candidate_key(
    row,
):
    return int(
        row["match_id"]
    )


def prospective_rows(
    markets,
    existing,
    freeze,
    digest,
    model,
    m2b,
    now,
):
    now = aware(now)

    pending = [
        item
        for item in markets
        if item[0].match_id
        not in existing
    ]

    if not pending:
        return (
            [],
            0,
            0,
        )

    pending.sort(
        key=lambda item: (
            item[0].kickoff,
            item[0].match_id,
        )
    )

    history_n, features, targets = (
        rebuild_m2b_features(
            [
                item[0].match
                for item in pending
            ],
            now,
        )
    )

    if not np.all(
        np.isfinite(
            features
        )
    ):
        raise CommandError(
            "Nonfinite prospective M2B features"
        )

    lambda_home, lambda_away = (
        predict_lambdas(
            m2b,
            features,
        )
    )

    target_ids = [
        target.match_id
        for target in targets
    ]

    expected_ids = [
        item[0].match_id
        for item in pending
    ]

    if (
        target_ids
        != expected_ids
    ):
        raise CommandError(
            "M16D prospective target "
            "ordering mismatch"
        )

    rows = []

    for index, (
        snapshot,
        market,
    ) in enumerate(
        pending
    ):
        probabilities = {
            line: float(
                market[line][
                    "p_over"
                ]
            )
            for line in TARGET_LINES
        }

        market_lambda = (
            joint_market_lambda(
                probabilities
            )
        )

        lh = float(
            lambda_home[index]
        )

        la = float(
            lambda_away[index]
        )

        distribution_features = (
            build_distribution_features(
                market_probabilities=(
                    probabilities
                ),
                market_lambda=(
                    market_lambda
                ),
                m2b_lambda_home=lh,
                m2b_lambda_away=la,
            )
        )

        scoring_row = {
            "market_lambda": (
                float(
                    market_lambda
                )
            ),
            **distribution_features,
        }

        m16d_lambda = float(
            model.predict_lambda(
                [
                    scoring_row
                ]
            )[0]
        )

        m2b_lambda = (
            lh + la
        )

        row = {
            "schema_version": 1,
            "experiment": (
                EXPERIMENT
            ),
            "m16d_freeze_sha256": (
                digest
            ),
            "frozen_at": (
                freeze[
                    "frozen_at"
                ]
            ),
            "candidate_created_at": (
                now.isoformat()
            ),
            "scoring_time": (
                now.isoformat()
            ),

            "match_id": (
                snapshot.match_id
            ),
            "kickoff": (
                snapshot.kickoff
                .isoformat()
            ),
            "snapshot_id": (
                snapshot.id
            ),
            "captured_at": (
                snapshot.captured_at
                .isoformat()
            ),
            "source_updated_at": (
                snapshot.source_updated_at
                .isoformat()
            ),
            "hours_to_kickoff": (
                (
                    snapshot.kickoff
                    - now
                ).total_seconds()
                / 3600.0
            ),

            "market_lambda": (
                float(
                    market_lambda
                )
            ),
            "m2b_lambda_home": lh,
            "m2b_lambda_away": la,
            "m16d_lambda": (
                m16d_lambda
            ),

            **{
                name: float(
                    distribution_features[
                        name
                    ]
                )
                for name
                in M16D_FEATURES
            },
        }

        for line in TARGET_LINES:
            keys = (
                _market_probability_keys(
                    line
                )
            )

            market_over = float(
                market[line][
                    "p_over"
                ]
            )

            market_under = float(
                market[line][
                    "p_under"
                ]
            )

            joint_over = float(
                poisson_over(
                    market_lambda,
                    line,
                )
            )

            m2b_over = float(
                poisson_over(
                    m2b_lambda,
                    line,
                )
            )

            m16d_over = float(
                poisson_over(
                    m16d_lambda,
                    line,
                )
            )

            row[
                keys[
                    "market_over"
                ]
            ] = market_over

            row[
                keys[
                    "market_under"
                ]
            ] = market_under

            row[
                keys[
                    "joint_over"
                ]
            ] = joint_over

            row[
                keys[
                    "joint_under"
                ]
            ] = (
                1.0
                - joint_over
            )

            row[
                keys[
                    "m2b_over"
                ]
            ] = m2b_over

            row[
                keys[
                    "m2b_under"
                ]
            ] = (
                1.0
                - m2b_over
            )

            row[
                keys[
                    "m16d_over"
                ]
            ] = m16d_over

            row[
                keys[
                    "m16d_under"
                ]
            ] = (
                1.0
                - m16d_over
            )

            row[
                keys[
                    "odds_over"
                ]
            ] = float(
                market[line][
                    "over"
                ][
                    "median_odds"
                ]
            )

            row[
                keys[
                    "odds_under"
                ]
            ] = float(
                market[line][
                    "under"
                ][
                    "median_odds"
                ]
            )

            row[
                keys[
                    "bookmakers"
                ]
            ] = min(
                int(
                    market[line][
                        "over"
                    ][
                        "bookmaker_count"
                    ]
                ),
                int(
                    market[line][
                        "under"
                    ][
                        "bookmaker_count"
                    ]
                ),
            )

        rows.append(
            row
        )

    rows.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
        )
    )

    return (
        rows,
        history_n,
        len(targets),
    )


def checked_candidates(
    rows,
    digest,
    freeze_time=None,
):
    seen = set()

    for row in rows:
        key = candidate_key(
            row
        )

        if key in seen:
            raise CommandError(
                "Duplicate M16D candidate"
            )

        seen.add(key)

        if (
            row.get(
                "m16d_freeze_sha256"
            )
            != digest
        ):
            raise CommandError(
                "Wrong-freeze M16D candidate"
            )

        if freeze_time is not None:
            if aware(
                row["frozen_at"]
            ) != aware(
                freeze_time
            ):
                raise CommandError(
                    "M16D candidate "
                    "freeze time mismatch"
                )

        scoring = aware(
            row["scoring_time"]
        )

        kickoff = aware(
            row["kickoff"]
        )

        created = aware(
            row[
                "candidate_created_at"
            ]
        )

        captured = aware(
            row["captured_at"]
        )

        updated = aware(
            row[
                "source_updated_at"
            ]
        )

        frozen = aware(
            row["frozen_at"]
        )

        if not (
            scoring > frozen
            and scoring < kickoff
            and created == scoring
            and captured <= scoring
            and updated <= scoring
        ):
            raise CommandError(
                "M16D candidate temporal "
                "guard failed"
            )

        expected_hours = (
            (
                kickoff
                - scoring
            ).total_seconds()
            / 3600.0
        )

        if abs(
            float(
                row[
                    "hours_to_kickoff"
                ]
            )
            - expected_hours
        ) > 1e-9:
            raise CommandError(
                "M16D hours-to-kickoff "
                "mismatch"
            )

        for name in (
            "market_lambda",
            "m2b_lambda_home",
            "m2b_lambda_away",
            "m16d_lambda",
            *M16D_FEATURES,
        ):
            if not math.isfinite(
                float(
                    row[name]
                )
            ):
                raise CommandError(
                    "Nonfinite frozen M16D "
                    f"value: {name}"
                )

        market_probs = {}

        for line in TARGET_LINES:
            keys = (
                _market_probability_keys(
                    line
                )
            )

            over_odds = float(
                row[
                    keys[
                        "odds_over"
                    ]
                ]
            )

            under_odds = float(
                row[
                    keys[
                        "odds_under"
                    ]
                ]
            )

            if min(
                over_odds,
                under_odds,
            ) <= 1.0:
                raise CommandError(
                    "Invalid frozen totals odds"
                )

            expected_over, expected_under = (
                no_vig(
                    over_odds,
                    under_odds,
                )
            )

            if (
                abs(
                    float(
                        row[
                            keys[
                                "market_over"
                            ]
                        ]
                    )
                    - expected_over
                )
                > 1e-10
                or abs(
                    float(
                        row[
                            keys[
                                "market_under"
                            ]
                        ]
                    )
                    - expected_under
                )
                > 1e-10
            ):
                raise CommandError(
                    "M16D frozen market "
                    "no-vig mismatch"
                )

            market_probs[
                line
            ] = float(
                row[
                    keys[
                        "market_over"
                    ]
                ]
            )

            for prefix in (
                "market",
                "joint",
                "m2b",
                "m16d",
            ):
                over = float(
                    row[
                        keys[
                            f"{prefix}_over"
                        ]
                    ]
                )

                under = float(
                    row[
                        keys[
                            f"{prefix}_under"
                        ]
                    ]
                )

                if not (
                    0.0 <= over <= 1.0
                    and 0.0 <= under <= 1.0
                    and abs(
                        over
                        + under
                        - 1.0
                    ) <= 1e-12
                ):
                    raise CommandError(
                        "M16D side coherence "
                        f"failed: {prefix} {line}"
                    )

        expected_market_lambda = (
            joint_market_lambda(
                market_probs
            )
        )

        if abs(
            float(
                row["market_lambda"]
            )
            - expected_market_lambda
        ) > 1e-7:
            raise CommandError(
                "M16D joint market lambda "
                "mismatch"
            )

        m2b_lambda = (
            float(
                row[
                    "m2b_lambda_home"
                ]
            )
            + float(
                row[
                    "m2b_lambda_away"
                ]
            )
        )

        for (
            prefix,
            lam,
        ) in (
            (
                "joint",
                float(
                    row[
                        "market_lambda"
                    ]
                ),
            ),
            (
                "m2b",
                m2b_lambda,
            ),
            (
                "m16d",
                float(
                    row[
                        "m16d_lambda"
                    ]
                ),
            ),
        ):
            overs = []

            for line in TARGET_LINES:
                keys = (
                    _market_probability_keys(
                        line
                    )
                )

                expected = (
                    poisson_over(
                        lam,
                        line,
                    )
                )

                observed = float(
                    row[
                        keys[
                            f"{prefix}_over"
                        ]
                    ]
                )

                if abs(
                    observed
                    - expected
                ) > 1e-12:
                    raise CommandError(
                        "M16D derived probability "
                        f"mismatch: {prefix} {line}"
                    )

                overs.append(
                    observed
                )

            if not (
                overs[0]
                >= overs[1]
                >= overs[2]
            ):
                raise CommandError(
                    "M16D cross-line coherence "
                    f"failed: {prefix}"
                )

    return seen


def settle_rows(
    candidates,
    settlements,
    matches,
    now,
    digest,
):
    existing = {
        int(
            row["match_id"]
        )
        for row in settlements
    }

    if len(
        existing
    ) != len(
        settlements
    ):
        raise CommandError(
            "Duplicate M16D settlement"
        )

    output = []
    reasons = Counter()

    for row in candidates:
        match_id = int(
            row["match_id"]
        )

        if match_id in existing:
            continue

        match = matches.get(
            match_id
        )

        if match is None:
            reasons[
                "pending"
            ] += 1
            continue

        if (
            match.start_timestamp
            .isoformat()
            != row["kickoff"]
        ):
            reasons[
                "kickoff_changed"
            ] += 1
            continue

        total_goals = (
            int(
                match.home_score
            )
            + int(
                match.away_score
            )
        )

        settlement = {
            "schema_version": 1,
            "experiment": (
                EXPERIMENT
            ),
            "match_id": (
                match_id
            ),
            "kickoff": (
                row["kickoff"]
            ),
            "settled_at": (
                aware(now)
                .isoformat()
            ),
            "home_goals": int(
                match.home_score
            ),
            "away_goals": int(
                match.away_score
            ),
            "total_goals": (
                total_goals
            ),
            "m16d_freeze_sha256": (
                digest
            ),
        }

        for line in TARGET_LINES:
            suffix = str(
                line
            ).replace(
                ".",
                ""
            )

            settlement[
                f"over_{suffix}_hit"
            ] = int(
                total_goals
                > line
            )

        output.append(
            settlement
        )

    output.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
        )
    )

    return (
        output,
        dict(reasons),
    )


def probability_metrics(
    y,
    p,
):
    y = np.asarray(
        y,
        dtype=float,
    )

    p = np.asarray(
        p,
        dtype=float,
    )

    if not len(y):
        return None

    eps = 1e-12

    p = np.clip(
        p,
        eps,
        1.0 - eps,
    )

    return {
        "n": int(
            len(y)
        ),
        "actual_rate": float(
            np.mean(y)
        ),
        "mean_probability": float(
            np.mean(p)
        ),
        "calibration_gap": float(
            np.mean(y)
            - np.mean(p)
        ),
        "logloss": float(
            -np.mean(
                y
                * np.log(p)
                + (
                    1.0 - y
                )
                * np.log(
                    1.0 - p
                )
            )
        ),
        "brier": float(
            np.mean(
                (
                    p - y
                ) ** 2
            )
        ),
    }


def checkpoint(
    n,
):
    next_point = next(
        (
            point
            for point
            in CHECKPOINTS
            if n < point
        ),
        None,
    )

    return {
        "next": next_point,
        "progress": (
            f"{n}/{next_point}"
            if next_point
            else "complete"
        ),
        "status": (
            "INSUFFICIENT_PROSPECTIVE_SAMPLE"
            if n < CHECKPOINTS[0]
            else "DESCRIPTIVE_ONLY"
        ),
    }


def build_report(
    candidates,
    settlements,
    freeze,
    digest,
):
    checked_candidates(
        candidates,
        digest,
        freeze["frozen_at"],
    )

    settled = {}

    for row in settlements:
        match_id = int(
            row["match_id"]
        )

        if (
            match_id in settled
            or row.get(
                "m16d_freeze_sha256"
            )
            != digest
        ):
            raise CommandError(
                "Duplicate/wrong-freeze "
                "M16D settlement"
            )

        settled[
            match_id
        ] = row

    candidate_ids = {
        int(
            row["match_id"]
        )
        for row in candidates
    }

    if (
        set(settled)
        - candidate_ids
    ):
        raise CommandError(
            "M16D settlement without "
            "frozen candidate"
        )

    scored = [
        (
            row,
            settled[
                int(
                    row["match_id"]
                )
            ],
        )
        for row in candidates
        if int(
            row["match_id"]
        ) in settled
    ]

    models = (
        "MARKET",
        "JOINT",
        "M2B",
        "M16D",
    )

    per_line = {}

    pooled_y = []
    pooled = {
        name: []
        for name in models
    }

    for line in TARGET_LINES:
        keys = (
            _market_probability_keys(
                line
            )
        )

        suffix = str(
            line
        ).replace(
            ".",
            ""
        )

        y = [
            int(
                settlement[
                    f"over_{suffix}_hit"
                ]
            )
            for _candidate, settlement
            in scored
        ]

        probabilities = {
            "MARKET": [
                float(
                    candidate[
                        keys[
                            "market_over"
                        ]
                    ]
                )
                for candidate, _settlement
                in scored
            ],
            "JOINT": [
                float(
                    candidate[
                        keys[
                            "joint_over"
                        ]
                    ]
                )
                for candidate, _settlement
                in scored
            ],
            "M2B": [
                float(
                    candidate[
                        keys[
                            "m2b_over"
                        ]
                    ]
                )
                for candidate, _settlement
                in scored
            ],
            "M16D": [
                float(
                    candidate[
                        keys[
                            "m16d_over"
                        ]
                    ]
                )
                for candidate, _settlement
                in scored
            ],
        }

        per_line[
            str(line)
        ] = {
            name: probability_metrics(
                y,
                probabilities[name],
            )
            for name in models
        }

        pooled_y.extend(y)

        for name in models:
            pooled[name].extend(
                probabilities[name]
            )

    aggregate = {
        name: probability_metrics(
            pooled_y,
            pooled[name],
        )
        for name in models
    }

    n_matches = len(
        scored
    )

    deltas = {}

    if n_matches:
        for baseline in (
            "MARKET",
            "JOINT",
            "M2B",
        ):
            deltas[
                baseline
            ] = {
                "logloss": (
                    aggregate[
                        "M16D"
                    ][
                        "logloss"
                    ]
                    - aggregate[
                        baseline
                    ][
                        "logloss"
                    ]
                ),
                "brier": (
                    aggregate[
                        "M16D"
                    ][
                        "brier"
                    ]
                    - aggregate[
                        baseline
                    ][
                        "brier"
                    ]
                ),
            }

    return {
        "schema_version": 1,
        "experiment": (
            EXPERIMENT
        ),
        "freeze": {
            "frozen_at": (
                freeze[
                    "frozen_at"
                ]
            ),
            "sha256": digest,
            "source_commit": (
                freeze[
                    "source_commit"
                ]
            ),
        },
        "counts": {
            "candidates": len(
                candidates
            ),
            "settled_matches": (
                n_matches
            ),
            "pending_matches": (
                len(candidates)
                - n_matches
            ),
            "pooled_binary_events": (
                len(
                    pooled_y
                )
            ),
        },
        "aggregate": (
            aggregate
        ),
        "per_line": (
            per_line
        ),
        "m16d_deltas": (
            deltas
        ),
        "checkpoint": (
            checkpoint(
                n_matches
            )
        ),
        "decision_policy": (
            "DESCRIPTIVE ONLY; "
            "NO AUTO PROMOTION"
        ),
    }


def report_text(
    report,
):
    def metric(
        name,
        item,
    ):
        if item is None:
            return (
                f"{name:<8} n/a"
            )

        return (
            f"{name:<8} "
            f"N={item['n']:5d} "
            f"ACT={item['actual_rate']:.4f} "
            f"P={item['mean_probability']:.4f} "
            f"CAL={item['calibration_gap']:+.4f} "
            f"LL={item['logloss']:.6f} "
            f"BR={item['brier']:.6f}"
        )

    lines = [
        "=" * 96,
        (
            "MAGICSCORE M16D "
            "PROSPECTIVE SHADOW v1"
        ),
        "=" * 96,
        "",
        (
            "JOINT latent-Poisson baseline "
            "vs frozen M16D residual challenger"
        ),
        (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO AUTO PROMOTION"
        ),
        "",
        (
            "Freeze: "
            f"{report['freeze']['frozen_at']}"
        ),
        (
            "SHA256: "
            f"{report['freeze']['sha256']}"
        ),
        (
            "Source commit: "
            f"{report['freeze']['source_commit']}"
        ),
        "",
        "COUNTS",
        (
            "Candidates: "
            f"{report['counts']['candidates']}"
        ),
        (
            "Settled matches: "
            f"{report['counts']['settled_matches']}"
        ),
        (
            "Pending matches: "
            f"{report['counts']['pending_matches']}"
        ),
        (
            "Pooled binary events: "
            f"{report['counts']['pooled_binary_events']}"
        ),
        "",
        (
            "CHECKPOINT: "
            f"{report['checkpoint']['progress']} "
            f"{report['checkpoint']['status']}"
        ),
        "",
        "POOLED 3-LINE QUALITY",
    ]

    for name in (
        "MARKET",
        "JOINT",
        "M2B",
        "M16D",
    ):
        lines.append(
            metric(
                name,
                report[
                    "aggregate"
                ][name],
            )
        )

    lines += [
        "",
        "M16D DELTA",
        (
            "negative LL/BR = improvement"
        ),
    ]

    for baseline in (
        "MARKET",
        "JOINT",
        "M2B",
    ):
        item = report[
            "m16d_deltas"
        ].get(
            baseline
        )

        if item is None:
            lines.append(
                f"vs {baseline:<6} n/a"
            )
        else:
            lines.append(
                f"vs {baseline:<6} "
                f"LL={item['logloss']:+.6f} "
                f"BR={item['brier']:+.6f}"
            )

    lines += [
        "",
        "PER LINE",
    ]

    for line in TARGET_LINES:
        lines.append("")
        lines.append(
            f"O/U {line}"
        )

        for name in (
            "MARKET",
            "JOINT",
            "M2B",
            "M16D",
        ):
            lines.append(
                metric(
                    name,
                    report[
                        "per_line"
                    ][
                        str(line)
                    ][name],
                )
            )

    lines += [
        "",
        (
            "DECISION: descriptive evidence "
            "only; no automatic promotion."
        ),
    ]

    return "\n".join(
        lines
    )
