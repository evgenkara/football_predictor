"""Prospective-only M16G 1X2 structural fragility shadow.

Scientific contract
-------------------
V091 remains the underlying 1X2 predictor.

M16G does NOT replace V091 probabilities and does NOT publish picks.

Decision point:
    first prospective cycle where both a V091 H/A prediction and a complete
    pre-kickoff T24 cross-market state are available.

PRIMARY signal:
    market_ha_gap = abs(P_market(H) - P_market(A))
    LOWER = more fragile
    evaluation risk score = -market_ha_gap

SECONDARY signal:
    draw_pressure = P_draw_DC - P_draw_V091
    HIGHER = more fragile

Frozen gates:
    primary fragility AUC >= 0.60
    confidence-conditional draw-pressure AUC >= 0.56
    secondary draw-pressure fragility AUC >= 0.56

Checkpoints:
    100 / 250 / 500 settled H/A predictions.

No fitted model.
No retrospective threshold selection.
No NO PICK threshold.
No product use.
No automatic promotion.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from django.db.models import F
from scipy.optimize import brentq
from scipy.stats import rankdata, skellam

from football.models import Match
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)
from predictions.management.commands.run_magicscore_goal_distribution_m16f import (
    extract_1x2,
)
from predictions.services.model_arena.btts_m13 import (
    paired_market,
)
from predictions.services.model_arena.goal_distribution_m16d import (
    TARGET_LINES,
    joint_market_lambda,
)
from predictions.services.model_arena.market_universe_audit import (
    normalize_snapshot,
)
from predictions.services.model_arena.totals_m14 import (
    no_vig,
    pair_two_way_market,
)


EXPERIMENT = "m16g_1x2_fragility_shadow_v1"
MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"

ROOT = Path(
    "artifacts/model_arena/"
    "m16g_1x2_fragility_shadow_v1"
)

FREEZE_NAME = "prospective_freeze.json"
FREEZE_SHA_NAME = "prospective_freeze.sha256"
CANDIDATES_NAME = "prospective_candidates.jsonl"
SETTLEMENTS_NAME = "prospective_settlements.jsonl"
REPORT_JSON_NAME = "prospective_report.json"
REPORT_TXT_NAME = "prospective_report.txt"

CHECKPOINTS = (100, 250, 500)

PRIMARY_AUC_MIN = 0.60
CONDITIONAL_AUC_MIN = 0.56
SECONDARY_AUC_MIN = 0.56

EPS = 1e-8


PINNED_SOURCE_PATHS = {
    "m16g_shadow_source": Path(
        "predictions/services/model_arena/"
        "m16g_fragility_shadow.py"
    ),
    "m16f_1x2_extractor_source": Path(
        "predictions/management/commands/"
        "run_magicscore_goal_distribution_m16f.py"
    ),
    "btts_market_source": Path(
        "predictions/services/model_arena/"
        "btts_m13.py"
    ),
    "latent_total_source": Path(
        "predictions/services/model_arena/"
        "goal_distribution_m16d.py"
    ),
    "market_normalizer_source": Path(
        "predictions/services/model_arena/"
        "market_universe_audit.py"
    ),
    "totals_market_source": Path(
        "predictions/services/model_arena/"
        "totals_m14.py"
    ),
}


def _paths(root=ROOT):
    root = Path(root)
    return {
        "root": root,
        "freeze": root / FREEZE_NAME,
        "freeze_sha": root / FREEZE_SHA_NAME,
        "candidates": root / CANDIDATES_NAME,
        "settlements": root / SETTLEMENTS_NAME,
        "report_json": root / REPORT_JSON_NAME,
        "report_txt": root / REPORT_TXT_NAME,
    }


def utcnow():
    return datetime.now(timezone.utc)


def dt(value):
    if isinstance(value, datetime):
        return value

    return datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )


def sha256(path: Path) -> str:
    h = hashlib.sha256()

    with Path(path).open("rb") as handle:
        for chunk in iter(
            lambda: handle.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def atomic_json(path: Path, payload):
    path = Path(path)
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = path.with_name(
        path.name + ".tmp"
    )

    text = json.dumps(
        payload,
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
    ) + "\n"

    with tmp.open(
        "w",
        encoding="utf-8",
    ) as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())

    tmp.replace(path)


def read_jsonl(path: Path):
    path = Path(path)

    if not path.is_file():
        return []

    rows = []

    with path.open(
        "r",
        encoding="utf-8",
    ) as handle:
        for line in handle:
            if line.strip():
                rows.append(
                    json.loads(line)
                )

    return rows


def append_jsonl(path: Path, rows):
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
    ) as handle:
        for row in rows:
            handle.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    ensure_ascii=False,
                )
            )
            handle.write("\n")

        handle.flush()
        os.fsync(handle.fileno())


def git_head():
    return subprocess.check_output(
        [
            "git",
            "rev-parse",
            "HEAD",
        ],
        text=True,
    ).strip()


def source_manifest():
    result = {}

    for name, path in PINNED_SOURCE_PATHS.items():

        if not path.is_file():
            raise RuntimeError(
                f"Pinned M16G source missing: {path}"
            )

        result[name] = {
            "path": str(path),
            "sha256": sha256(path),
        }

    return result


def assert_pinned_sources_clean():
    paths = [
        str(path)
        for path in PINNED_SOURCE_PATHS.values()
    ]

    status = subprocess.check_output(
        [
            "git",
            "status",
            "--porcelain",
            "--",
            *paths,
        ],
        text=True,
    ).strip()

    if status:
        raise RuntimeError(
            "Pinned M16G scoring source is not clean:\n"
            + status
        )


def create_freeze(
    root=ROOT,
    now=None,
):
    now = now or utcnow()
    p = _paths(root)

    if p["root"].exists():
        existing = list(
            p["root"].iterdir()
        )

        if existing:
            raise RuntimeError(
                "M16G freeze root is not empty: "
                f"{p['root']}"
            )

    p["root"].mkdir(
        parents=True,
        exist_ok=True,
    )

    assert_pinned_sources_clean()

    freeze = {
        "experiment": EXPERIMENT,
        "version": 1,
        "frozen_at": now.isoformat(),
        "source_commit": git_head(),
        "model_version": MODEL_VERSION,
        "snapshot_label": SNAPSHOT_LABEL,
        "decision_point": (
            "first hourly prospective cycle after both "
            "V091 H/A prediction and complete pre-kickoff "
            "T24 totals+BTTS+1X2 state are available"
        ),
        "candidate_contract": {
            "prediction_outcomes": [
                "H",
                "A",
            ],
            "requires_future_kickoff": True,
            "requires_t24": True,
            "requires_three_totals_lines": True,
            "requires_btts": True,
            "requires_1x2": True,
            "requires_dc_solution": True,
            "no_odds_threshold": True,
            "no_confidence_threshold": True,
            "no_product_filter": True,
        },
        "signals": {
            "primary": {
                "name": "market_ha_gap",
                "formula": (
                    "abs(P_market_home - P_market_away)"
                ),
                "risk_direction": "LOWER",
                "evaluation_score": "-market_ha_gap",
            },
            "secondary": {
                "name": "draw_pressure",
                "formula": (
                    "P_draw_DC - P_draw_V091"
                ),
                "risk_direction": "HIGHER",
            },
        },
        "gates": {
            "primary_fragility_auc_min": (
                PRIMARY_AUC_MIN
            ),
            "confidence_conditional_auc_min": (
                CONDITIONAL_AUC_MIN
            ),
            "secondary_fragility_auc_min": (
                SECONDARY_AUC_MIN
            ),
        },
        "checkpoints": list(
            CHECKPOINTS
        ),
        "historical_reference_only": {
            "temporal_clean_n": 1529,
            "primary_market_ha_gap_auc": (
                0.658561
            ),
            "secondary_draw_pressure_auc": (
                0.574692
            ),
            "draw_pressure_confidence_conditional_auc": (
                0.590887
            ),
            "draw_specific_auc": (
                0.515977
            ),
            "note": (
                "Viewed retrospective evidence. "
                "Never use for threshold selection."
            ),
        },
        "scientific_contract": {
            "prospective_only_after_freeze": True,
            "append_only_ledgers": True,
            "threshold_selection_allowed": False,
            "product_use": False,
            "automatic_promotion": False,
        },
        "pinned_sources": source_manifest(),
    }

    atomic_json(
        p["freeze"],
        freeze,
    )

    digest = sha256(
        p["freeze"]
    )

    p["freeze_sha"].write_text(
        f"{digest}  {FREEZE_NAME}\n",
        encoding="utf-8",
    )

    p["candidates"].touch()
    p["settlements"].touch()

    return freeze, digest


def load_freeze(
    root=ROOT,
    verify_sources=True,
):
    p = _paths(root)

    if not p["freeze"].is_file():
        raise RuntimeError(
            "M16G prospective freeze missing: "
            f"{p['freeze']}"
        )

    if not p["freeze_sha"].is_file():
        raise RuntimeError(
            "M16G freeze SHA sidecar missing: "
            f"{p['freeze_sha']}"
        )

    expected = (
        p["freeze_sha"]
        .read_text(
            encoding="utf-8"
        )
        .split()[0]
    )

    actual = sha256(
        p["freeze"]
    )

    if expected != actual:
        raise RuntimeError(
            "M16G prospective freeze hash mismatch"
        )

    freeze = json.loads(
        p["freeze"].read_text(
            encoding="utf-8"
        )
    )

    if (
        freeze.get("experiment")
        != EXPERIMENT
    ):
        raise RuntimeError(
            "Unexpected M16G freeze experiment"
        )

    if (
        freeze.get("model_version")
        != MODEL_VERSION
    ):
        raise RuntimeError(
            "Unexpected M16G V091 model version"
        )

    if verify_sources:
        for name, info in (
            freeze[
                "pinned_sources"
            ].items()
        ):
            path = Path(
                info["path"]
            )

            if not path.is_file():
                raise RuntimeError(
                    "Pinned M16G source disappeared: "
                    f"{name} {path}"
                )

            current = sha256(
                path
            )

            if (
                current
                != info["sha256"]
            ):
                raise RuntimeError(
                    "Pinned M16G source changed: "
                    f"{name} {path}"
                )

    return freeze, actual


# ============================================================
# DIXON-COLES RECONSTRUCTION
# ============================================================

def poisson_btts(
    lambda_home,
    lambda_away,
):
    return (
        1.0
        - math.exp(-lambda_home)
        - math.exp(-lambda_away)
        + math.exp(
            -(
                lambda_home
                + lambda_away
            )
        )
    )


def poisson_1x2(
    lambda_home,
    lambda_away,
):
    p_draw = float(
        skellam.pmf(
            0,
            lambda_home,
            lambda_away,
        )
    )

    p_away = float(
        skellam.cdf(
            -1,
            lambda_home,
            lambda_away,
        )
    )

    p_home = (
        1.0
        - p_draw
        - p_away
    )

    return (
        p_home,
        p_draw,
        p_away,
    )


def dc_rho_bounds(
    lambda_home,
    lambda_away,
):
    return (
        max(
            -1.0 / lambda_home,
            -1.0 / lambda_away,
        ),
        min(
            1.0,
            1.0
            / (
                lambda_home
                * lambda_away
            ),
        ),
    )


def dc_state(
    lambda_total,
    share_home,
    target_btts,
):
    lambda_home = (
        lambda_total
        * share_home
    )

    lambda_away = (
        lambda_total
        - lambda_home
    )

    if (
        lambda_home <= 0.0
        or lambda_away <= 0.0
    ):
        return None

    base_btts = poisson_btts(
        lambda_home,
        lambda_away,
    )

    cell = (
        math.exp(
            -lambda_total
        )
        * lambda_home
        * lambda_away
    )

    if cell <= 0.0:
        return None

    rho = (
        base_btts
        - target_btts
    ) / cell

    rho_min, rho_max = (
        dc_rho_bounds(
            lambda_home,
            lambda_away,
        )
    )

    if (
        rho < rho_min - 1e-9
        or rho > rho_max + 1e-9
    ):
        return None

    p_home_0, p_draw_0, p_away_0 = (
        poisson_1x2(
            lambda_home,
            lambda_away,
        )
    )

    p_home = (
        p_home_0
        + cell * rho
    )

    p_draw = (
        p_draw_0
        - 2.0 * cell * rho
    )

    p_away = (
        p_away_0
        + cell * rho
    )

    if min(
        p_home,
        p_draw,
        p_away,
    ) < -1e-9:
        return None

    if abs(
        p_home
        + p_draw
        + p_away
        - 1.0
    ) > 1e-8:
        raise RuntimeError(
            "M16G DC normalization failed"
        )

    return {
        "lambda_home": float(
            lambda_home
        ),
        "lambda_away": float(
            lambda_away
        ),
        "rho": float(rho),
        "p_home": float(
            p_home
        ),
        "p_draw": float(
            p_draw
        ),
        "p_away": float(
            p_away
        ),
        "btts": float(
            base_btts
            - cell * rho
        ),
    }


def solve_dc(
    lambda_total,
    target_btts,
    market_home,
    market_away,
):
    denominator = (
        market_home
        + market_away
    )

    if denominator <= 0.0:
        return None

    target_direction = (
        market_home
        / denominator
    )

    if market_home >= market_away:
        low = 0.5
        high = 1.0 - EPS
    else:
        low = EPS
        high = 0.5

    def objective(share):
        state = dc_state(
            lambda_total,
            share,
            target_btts,
        )

        if state is None:
            return None

        ha = (
            state["p_home"]
            + state["p_away"]
        )

        if ha <= 0.0:
            return None

        return (
            state["p_home"]
            / ha
            - target_direction
        )

    valid = []

    for share in np.linspace(
        low,
        high,
        401,
    ):
        value = objective(
            float(share)
        )

        if (
            value is not None
            and math.isfinite(value)
        ):
            valid.append(
                (
                    float(share),
                    float(value),
                )
            )

    if not valid:
        return None

    for share, value in valid:
        if abs(value) <= 1e-10:
            return dc_state(
                lambda_total,
                share,
                target_btts,
            )

    bracket = None

    for left, right in zip(
        valid,
        valid[1:],
    ):
        if (
            left[1] == 0.0
            or right[1] == 0.0
            or (
                left[1]
                * right[1]
                < 0.0
            )
        ):
            bracket = (
                left[0],
                right[0],
            )
            break

    if bracket is None:
        return None

    def root_function(share):
        value = objective(
            share
        )

        if value is None:
            raise RuntimeError(
                "Invalid M16G DC root state"
            )

        return value

    share = float(
        brentq(
            root_function,
            bracket[0],
            bracket[1],
            xtol=1e-12,
            rtol=1e-12,
            maxiter=200,
        )
    )

    return dc_state(
        lambda_total,
        share,
        target_btts,
    )


# ============================================================
# MARKET STATE
# ============================================================

def build_market_state(
    snapshot,
):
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
        "as_of": max(
            snapshot.captured_at,
            snapshot.source_updated_at,
        ),
    }

    q = defaultdict(Counter)

    try:
        normalized = (
            normalize_snapshot(
                source,
                q,
            )
        )
    except Exception:
        return None, (
            "normalization_error"
        )

    totals = {}

    for line in TARGET_LINES:

        pairs = (
            pair_two_way_market(
                normalized,
                line,
            )
        )

        if len(pairs) != 1:
            return None, (
                "missing_totals"
            )

        pair = pairs[0]

        p_over, _ = no_vig(
            pair[
                "over"
            ][
                "median_odds"
            ],
            pair[
                "under"
            ][
                "median_odds"
            ],
        )

        totals[line] = float(
            p_over
        )

    btts_rows = [
        row
        for row in normalized
        if row.get(
            "market_family"
        ) == "BTTS"
    ]

    btts_pairs, _ = (
        paired_market(
            btts_rows
        )
    )

    btts = btts_pairs.get(
        snapshot.match_id
    )

    if btts is None:
        return None, "missing_btts"

    market = extract_1x2(
        snapshot.raw_data
    )

    if market is None:
        return None, "missing_1x2"

    try:
        lambda_total = float(
            joint_market_lambda(
                totals
            )
        )
    except Exception:
        return None, "lambda_error"

    dc = solve_dc(
        lambda_total,
        float(
            btts["p_yes"]
        ),
        float(
            market["p_home"]
        ),
        float(
            market["p_away"]
        ),
    )

    if dc is None:
        return None, "dc_unsolved"

    state = {
        "totals": {
            str(line): float(
                probability
            )
            for line, probability
            in totals.items()
        },
        "lambda_total": (
            lambda_total
        ),
        "btts_yes": float(
            btts["p_yes"]
        ),
        "market_home": float(
            market["p_home"]
        ),
        "market_draw": float(
            market["p_draw"]
        ),
        "market_away": float(
            market["p_away"]
        ),
        "market_ha_gap": abs(
            float(
                market["p_home"]
            )
            - float(
                market["p_away"]
            )
        ),
        "dc_home": float(
            dc["p_home"]
        ),
        "dc_draw": float(
            dc["p_draw"]
        ),
        "dc_away": float(
            dc["p_away"]
        ),
        "dc_rho": float(
            dc["rho"]
        ),
        "dc_lambda_home": float(
            dc["lambda_home"]
        ),
        "dc_lambda_away": float(
            dc["lambda_away"]
        ),
    }

    return state, None


# ============================================================
# CANDIDATE LEDGER
# ============================================================

def checked_candidates(
    rows,
    freeze_hash,
    frozen_at,
):
    frozen_at = dt(
        frozen_at
    )

    seen = set()

    for row in rows:

        if (
            row.get(
                "freeze_sha256"
            )
            != freeze_hash
        ):
            raise RuntimeError(
                "M16G candidate freeze hash mismatch"
            )

        key = int(
            row[
                "prediction_snapshot_id"
            ]
        )

        if key in seen:
            raise RuntimeError(
                "Duplicate M16G prediction snapshot "
                f"in candidate ledger: {key}"
            )

        seen.add(key)

        created = dt(
            row[
                "candidate_created_at"
            ]
        )

        kickoff = dt(
            row["kickoff"]
        )

        if created < frozen_at:
            raise RuntimeError(
                "M16G candidate predates freeze"
            )

        if kickoff <= frozen_at:
            raise RuntimeError(
                "M16G candidate kickoff is not prospective"
            )

        if created >= kickoff:
            raise RuntimeError(
                "M16G candidate was not frozen pre-kickoff"
            )

        if row.get(
            "predicted_outcome"
        ) not in (
            "H",
            "A",
        ):
            raise RuntimeError(
                "M16G candidate is not an H/A V091 prediction"
            )


def collect(
    root=ROOT,
    now=None,
):
    now = now or utcnow()

    freeze, freeze_hash = (
        load_freeze(root)
    )

    frozen_at = dt(
        freeze["frozen_at"]
    )

    if now <= frozen_at:
        raise RuntimeError(
            "Current time is not after M16G freeze"
        )

    p = _paths(root)

    existing = read_jsonl(
        p["candidates"]
    )

    checked_candidates(
        existing,
        freeze_hash,
        frozen_at,
    )

    existing_ids = {
        int(
            row[
                "prediction_snapshot_id"
            ]
        )
        for row in existing
    }

    future_boundary = max(
        now,
        frozen_at,
    )

    predictions = list(
        MagicscorePredictionSnapshot.objects
        .select_related("match")
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=(
                SNAPSHOT_LABEL
            ),
            predicted_outcome__in=(
                "H",
                "A",
            ),
            kickoff__gt=(
                future_boundary
            ),
            generated_at__lte=now,
            data_cutoff__lte=now,
        )
        .order_by(
            "kickoff",
            "match_id",
            "id",
        )
    )

    match_ids = {
        prediction.match_id
        for prediction in predictions
    }

    snapshots = {
        row.match_id: row
        for row in (
            ApiFootballOddsSnapshot.objects
            .select_related("match")
            .filter(
                match_id__in=(
                    match_ids
                ),
                snapshot_label="T24",
                available=True,
                captured_at__lte=now,
                source_updated_at__lte=now,
                captured_at__lt=F(
                    "kickoff"
                ),
                source_updated_at__lt=F(
                    "kickoff"
                ),
            )
            .order_by(
                "match_id",
                "id",
            )
        )
    }

    reasons = Counter()
    new_rows = []

    for prediction in predictions:

        prediction_id = int(
            prediction.id
        )

        if (
            prediction_id
            in existing_ids
        ):
            reasons[
                "already_frozen"
            ] += 1
            continue

        snapshot = snapshots.get(
            prediction.match_id
        )

        if snapshot is None:
            reasons[
                "missing_t24"
            ] += 1
            continue

        if (
            snapshot.kickoff
            != prediction.kickoff
        ):
            reasons[
                "kickoff_mismatch"
            ] += 1
            continue

        market_state, reason = (
            build_market_state(
                snapshot
            )
        )

        if market_state is None:
            reasons[reason] += 1
            continue

        row = {
            "experiment": EXPERIMENT,
            "freeze_sha256": (
                freeze_hash
            ),
            "source_commit": (
                freeze[
                    "source_commit"
                ]
            ),
            "candidate_created_at": (
                now.isoformat()
            ),
            "decision_point_at": max(
                snapshot.captured_at,
                snapshot.source_updated_at,
            ).isoformat(),
            "prediction_snapshot_id": (
                prediction_id
            ),
            "match_id": int(
                prediction.match_id
            ),
            "kickoff": (
                prediction.kickoff
                .isoformat()
            ),
            "v091_generated_at": (
                prediction.generated_at
                .isoformat()
            ),
            "v091_data_cutoff": (
                prediction.data_cutoff
                .isoformat()
            ),
            "t24_snapshot_id": int(
                snapshot.id
            ),
            "t24_captured_at": (
                snapshot.captured_at
                .isoformat()
            ),
            "t24_source_updated_at": (
                snapshot.source_updated_at
                .isoformat()
            ),
            "predicted_outcome": (
                str(
                    prediction.predicted_outcome
                )
            ),
            "confidence": float(
                prediction.confidence
            ),
            "high_confidence": bool(
                prediction.high_confidence
            ),
            "v091_home": float(
                prediction.p_home
            ),
            "v091_draw": float(
                prediction.p_draw
            ),
            "v091_away": float(
                prediction.p_away
            ),
            **market_state,
        }

        row["draw_pressure"] = (
            row["dc_draw"]
            - row["v091_draw"]
        )

        row[
            "primary_fragility_score"
        ] = -row[
            "market_ha_gap"
        ]

        new_rows.append(
            row
        )

        existing_ids.add(
            prediction_id
        )

        reasons[
            "new_candidate"
        ] += 1

    append_jsonl(
        p["candidates"],
        new_rows,
    )

    return {
        "freeze_sha256": (
            freeze_hash
        ),
        "v091_future_predictions": (
            len(predictions)
        ),
        "t24_available": (
            len(snapshots)
        ),
        "new_candidates": (
            len(new_rows)
        ),
        "candidate_total": (
            len(existing)
            + len(new_rows)
        ),
        "reasons": dict(
            reasons
        ),
    }


# ============================================================
# SETTLEMENT
# ============================================================

def settle(
    root=ROOT,
    now=None,
):
    now = now or utcnow()

    freeze, freeze_hash = (
        load_freeze(root)
    )

    p = _paths(root)

    candidates = read_jsonl(
        p["candidates"]
    )

    checked_candidates(
        candidates,
        freeze_hash,
        freeze["frozen_at"],
    )

    settlements = read_jsonl(
        p["settlements"]
    )

    settled_ids = set()

    for row in settlements:

        if (
            row.get(
                "freeze_sha256"
            )
            != freeze_hash
        ):
            raise RuntimeError(
                "M16G settlement freeze hash mismatch"
            )

        key = int(
            row[
                "prediction_snapshot_id"
            ]
        )

        if key in settled_ids:
            raise RuntimeError(
                "Duplicate M16G settlement: "
                f"{key}"
            )

        settled_ids.add(key)

    pending_candidates = [
        row
        for row in candidates
        if int(
            row[
                "prediction_snapshot_id"
            ]
        ) not in settled_ids
    ]

    match_ids = {
        int(
            row["match_id"]
        )
        for row in pending_candidates
    }

    matches = {
        match.id: match
        for match in (
            Match.objects
            .filter(
                id__in=match_ids,
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .only(
                "id",
                "start_timestamp",
                "home_score",
                "away_score",
                "status",
            )
        )
    }

    reasons = Counter()
    new_rows = []

    for candidate in sorted(
        pending_candidates,
        key=lambda row: (
            row["kickoff"],
            int(row["match_id"]),
        ),
    ):

        match = matches.get(
            int(
                candidate[
                    "match_id"
                ]
            )
        )

        if match is None:
            reasons["pending"] += 1
            continue

        home_score = int(
            match.home_score
        )

        away_score = int(
            match.away_score
        )

        if home_score > away_score:
            actual = "H"
        elif home_score < away_score:
            actual = "A"
        else:
            actual = "D"

        predicted = candidate[
            "predicted_outcome"
        ]

        row = {
            "experiment": EXPERIMENT,
            "freeze_sha256": (
                freeze_hash
            ),
            "prediction_snapshot_id": int(
                candidate[
                    "prediction_snapshot_id"
                ]
            ),
            "match_id": int(
                candidate["match_id"]
            ),
            "kickoff": (
                candidate["kickoff"]
            ),
            "settled_at": (
                now.isoformat()
            ),
            "home_score": (
                home_score
            ),
            "away_score": (
                away_score
            ),
            "actual_outcome": (
                actual
            ),
            "predicted_outcome": (
                predicted
            ),
            "correct": (
                actual == predicted
            ),
            "loss": (
                actual != predicted
            ),
            "draw_loss": (
                actual == "D"
            ),
            "opposite_loss": (
                actual
                not in (
                    predicted,
                    "D",
                )
            ),
        }

        new_rows.append(
            row
        )

        settled_ids.add(
            row[
                "prediction_snapshot_id"
            ]
        )

        reasons[
            "new_settlement"
        ] += 1

    append_jsonl(
        p["settlements"],
        new_rows,
    )

    return {
        "candidates": len(
            candidates
        ),
        "new_settlements": len(
            new_rows
        ),
        "settled_total": (
            len(settlements)
            + len(new_rows)
        ),
        "reasons": dict(
            reasons
        ),
    }


# ============================================================
# METRICS
# ============================================================

def auc_binary(
    positive_scores,
    negative_scores,
):
    positive_scores = np.asarray(
        positive_scores,
        dtype=float,
    )

    negative_scores = np.asarray(
        negative_scores,
        dtype=float,
    )

    if (
        len(positive_scores) == 0
        or len(negative_scores) == 0
    ):
        return None

    combined = np.concatenate(
        [
            positive_scores,
            negative_scores,
        ]
    )

    ranks = rankdata(
        combined,
        method="average",
    )

    n_pos = len(
        positive_scores
    )

    n_neg = len(
        negative_scores
    )

    rank_sum = ranks[
        :n_pos
    ].sum()

    return float(
        (
            rank_sum
            - n_pos
            * (
                n_pos + 1
            )
            / 2.0
        )
        / (
            n_pos
            * n_neg
        )
    )


def conditional_auc(
    rows,
    score_key,
    direction=1.0,
    buckets=5,
):
    if not rows:
        return None

    ordered = sorted(
        rows,
        key=lambda row: (
            float(
                row["confidence"]
            ),
            int(
                row["match_id"]
            ),
        ),
    )

    groups = [
        []
        for _ in range(
            buckets
        )
    ]

    for index, row in enumerate(
        ordered
    ):
        bucket = min(
            buckets - 1,
            (
                index
                * buckets
                // len(ordered)
            ),
        )

        groups[
            bucket
        ].append(row)

    weighted = 0.0
    pair_count = 0

    for group in groups:

        positive = [
            direction
            * float(
                row[score_key]
            )
            for row in group
            if row["loss"]
        ]

        negative = [
            direction
            * float(
                row[score_key]
            )
            for row in group
            if row["correct"]
        ]

        auc = auc_binary(
            positive,
            negative,
        )

        if auc is None:
            continue

        pairs = (
            len(positive)
            * len(negative)
        )

        weighted += (
            auc * pairs
        )

        pair_count += pairs

    if pair_count == 0:
        return None

    return float(
        weighted
        / pair_count
    )


def metric_summary(rows):
    rows = list(rows)

    if not rows:
        return {
            "n": 0,
            "correct": 0,
            "loss": 0,
            "accuracy": None,
            "draw_losses": 0,
            "opposite_losses": 0,
            "primary_market_ha_gap_fragility_auc": None,
            "secondary_draw_pressure_fragility_auc": None,
            "draw_pressure_confidence_conditional_auc": None,
            "primary_confidence_conditional_auc": None,
            "draw_specific_auc": None,
            "confidence_reference_fragility_auc": None,
        }

    correct = [
        row
        for row in rows
        if row["correct"]
    ]

    losses = [
        row
        for row in rows
        if row["loss"]
    ]

    draw_losses = [
        row
        for row in rows
        if row[
            "draw_loss"
        ]
    ]

    opposite_losses = [
        row
        for row in rows
        if row[
            "opposite_loss"
        ]
    ]

    primary_auc = auc_binary(
        [
            -float(
                row[
                    "market_ha_gap"
                ]
            )
            for row in losses
        ],
        [
            -float(
                row[
                    "market_ha_gap"
                ]
            )
            for row in correct
        ],
    )

    secondary_auc = auc_binary(
        [
            float(
                row[
                    "draw_pressure"
                ]
            )
            for row in losses
        ],
        [
            float(
                row[
                    "draw_pressure"
                ]
            )
            for row in correct
        ],
    )

    draw_specific = auc_binary(
        [
            float(
                row[
                    "draw_pressure"
                ]
            )
            for row in draw_losses
        ],
        [
            float(
                row[
                    "draw_pressure"
                ]
            )
            for row in opposite_losses
        ],
    )

    confidence_reference = (
        auc_binary(
            [
                -float(
                    row[
                        "confidence"
                    ]
                )
                for row in losses
            ],
            [
                -float(
                    row[
                        "confidence"
                    ]
                )
                for row in correct
            ],
        )
    )

    return {
        "n": len(rows),
        "correct": len(
            correct
        ),
        "loss": len(
            losses
        ),
        "accuracy": (
            len(correct)
            / len(rows)
        ),
        "draw_losses": len(
            draw_losses
        ),
        "opposite_losses": len(
            opposite_losses
        ),
        "primary_market_ha_gap_fragility_auc": (
            primary_auc
        ),
        "secondary_draw_pressure_fragility_auc": (
            secondary_auc
        ),
        "draw_pressure_confidence_conditional_auc": (
            conditional_auc(
                rows,
                "draw_pressure",
                direction=1.0,
            )
        ),
        "primary_confidence_conditional_auc": (
            conditional_auc(
                rows,
                "market_ha_gap",
                direction=-1.0,
            )
        ),
        "draw_specific_auc": (
            draw_specific
        ),
        "confidence_reference_fragility_auc": (
            confidence_reference
        ),
    }


def join_settled_rows(
    candidates,
    settlements,
    freeze_hash,
):
    candidate_by_id = {
        int(
            row[
                "prediction_snapshot_id"
            ]
        ): row
        for row in candidates
    }

    rows = []
    seen = set()

    for settlement in settlements:

        if (
            settlement.get(
                "freeze_sha256"
            )
            != freeze_hash
        ):
            raise RuntimeError(
                "M16G settlement belongs to another freeze"
            )

        key = int(
            settlement[
                "prediction_snapshot_id"
            ]
        )

        if key in seen:
            raise RuntimeError(
                "Duplicate M16G joined settlement"
            )

        seen.add(key)

        candidate = (
            candidate_by_id.get(
                key
            )
        )

        if candidate is None:
            raise RuntimeError(
                "M16G settlement has no candidate: "
                f"{key}"
            )

        row = dict(
            candidate
        )

        row.update({
            "actual_outcome": (
                settlement[
                    "actual_outcome"
                ]
            ),
            "correct": bool(
                settlement[
                    "correct"
                ]
            ),
            "loss": bool(
                settlement[
                    "loss"
                ]
            ),
            "draw_loss": bool(
                settlement[
                    "draw_loss"
                ]
            ),
            "opposite_loss": bool(
                settlement[
                    "opposite_loss"
                ]
            ),
            "settled_at": (
                settlement[
                    "settled_at"
                ]
            ),
        })

        rows.append(row)

    return rows


def evaluate_gates(
    metrics,
    freeze,
):
    gates = freeze[
        "gates"
    ]

    values = {
        "primary": metrics[
            "primary_market_ha_gap_fragility_auc"
        ],
        "conditional": metrics[
            "draw_pressure_confidence_conditional_auc"
        ],
        "secondary": metrics[
            "secondary_draw_pressure_fragility_auc"
        ],
    }

    thresholds = {
        "primary": float(
            gates[
                "primary_fragility_auc_min"
            ]
        ),
        "conditional": float(
            gates[
                "confidence_conditional_auc_min"
            ]
        ),
        "secondary": float(
            gates[
                "secondary_fragility_auc_min"
            ]
        ),
    }

    checks = {}

    for key in (
        "primary",
        "conditional",
        "secondary",
    ):
        value = values[key]

        checks[key] = {
            "value": value,
            "threshold": (
                thresholds[key]
            ),
            "pass": (
                value is not None
                and value
                >= thresholds[key]
            ),
        }

    checks["all_pass"] = all(
        item["pass"]
        for key, item
        in checks.items()
        if key != "all_pass"
    )

    return checks


def build_report(
    root=ROOT,
):
    freeze, freeze_hash = (
        load_freeze(root)
    )

    p = _paths(root)

    candidates = read_jsonl(
        p["candidates"]
    )

    checked_candidates(
        candidates,
        freeze_hash,
        freeze["frozen_at"],
    )

    settlements = read_jsonl(
        p["settlements"]
    )

    rows = join_settled_rows(
        candidates,
        settlements,
        freeze_hash,
    )

    all_metrics = metric_summary(
        rows
    )

    checkpoints = []

    for checkpoint in (
        freeze["checkpoints"]
    ):

        checkpoint = int(
            checkpoint
        )

        if len(rows) < checkpoint:
            checkpoints.append({
                "n": checkpoint,
                "status": (
                    "INSUFFICIENT_PROSPECTIVE_SAMPLE"
                ),
                "settled": len(
                    rows
                ),
            })
            continue

        subset = rows[
            :checkpoint
        ]

        metrics = metric_summary(
            subset
        )

        checkpoints.append({
            "n": checkpoint,
            "status": (
                "CHECKPOINT_REACHED"
            ),
            "metrics": metrics,
            "gates": evaluate_gates(
                metrics,
                freeze,
            ),
            "automatic_promotion": (
                False
            ),
        })

    next_checkpoint = None

    for checkpoint in (
        freeze["checkpoints"]
    ):
        if len(rows) < int(
            checkpoint
        ):
            next_checkpoint = int(
                checkpoint
            )
            break

    return {
        "experiment": EXPERIMENT,
        "freeze_sha256": (
            freeze_hash
        ),
        "frozen_at": (
            freeze["frozen_at"]
        ),
        "source_commit": (
            freeze[
                "source_commit"
            ]
        ),
        "generated_at": (
            utcnow().isoformat()
        ),
        "counts": {
            "candidates": len(
                candidates
            ),
            "settled": len(
                rows
            ),
            "pending": (
                len(candidates)
                - len(rows)
            ),
        },
        "current_all_settled": (
            all_metrics
        ),
        "next_checkpoint": (
            next_checkpoint
        ),
        "checkpoints": (
            checkpoints
        ),
        "frozen_gates": (
            freeze[
                "gates"
            ]
        ),
        "scientific_status": (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO AUTO PROMOTION"
        ),
    }


def fmt(value):
    if value is None:
        return "n/a"

    return f"{value:.6f}"


def report_text(report):
    lines = [
        "=" * 96,
        "MAGICSCORE M16G 1X2 FRAGILITY SHADOW v1",
        "=" * 96,
        "",
        (
            "PRIMARY: low market H/A gap -> "
            "structural fragility"
        ),
        (
            "SECONDARY: DC draw pressure -> "
            "orthogonal fragility"
        ),
        (
            "PROSPECTIVE ONLY / NO PRODUCT USE / "
            "NO AUTO PROMOTION"
        ),
        "",
        f"Freeze: {report['frozen_at']}",
        f"SHA256: {report['freeze_sha256']}",
        f"Source commit: {report['source_commit']}",
        "",
        "COUNTS",
        (
            f"Candidates: {report['counts']['candidates']}"
        ),
        (
            f"Settled H/A: {report['counts']['settled']}"
        ),
        (
            f"Pending: {report['counts']['pending']}"
        ),
        "",
    ]

    metrics = report[
        "current_all_settled"
    ]

    lines.extend([
        "ALL SETTLED — DESCRIPTIVE",
        (
            f"N={metrics['n']} "
            f"ACC={fmt(metrics['accuracy'])}"
        ),
        (
            "PRIMARY market_ha_gap fragility AUC: "
            + fmt(
                metrics[
                    "primary_market_ha_gap_fragility_auc"
                ]
            )
        ),
        (
            "SECONDARY draw_pressure fragility AUC: "
            + fmt(
                metrics[
                    "secondary_draw_pressure_fragility_auc"
                ]
            )
        ),
        (
            "draw_pressure confidence-conditional AUC: "
            + fmt(
                metrics[
                    "draw_pressure_confidence_conditional_auc"
                ]
            )
        ),
        (
            "primary confidence-conditional AUC: "
            + fmt(
                metrics[
                    "primary_confidence_conditional_auc"
                ]
            )
        ),
        (
            "draw-specific AUC (control only): "
            + fmt(
                metrics[
                    "draw_specific_auc"
                ]
            )
        ),
        (
            "confidence reference fragility AUC: "
            + fmt(
                metrics[
                    "confidence_reference_fragility_auc"
                ]
            )
        ),
        "",
        "FROZEN GATES",
        (
            "PRIMARY >= "
            f"{report['frozen_gates']['primary_fragility_auc_min']:.2f}"
        ),
        (
            "CONDITIONAL >= "
            f"{report['frozen_gates']['confidence_conditional_auc_min']:.2f}"
        ),
        (
            "SECONDARY >= "
            f"{report['frozen_gates']['secondary_fragility_auc_min']:.2f}"
        ),
        "",
        "CHECKPOINTS",
    ])

    for item in report[
        "checkpoints"
    ]:

        if (
            item["status"]
            != "CHECKPOINT_REACHED"
        ):
            lines.append(
                f"N={item['n']}: "
                f"{item['settled']}/{item['n']} "
                "INSUFFICIENT_PROSPECTIVE_SAMPLE"
            )
            continue

        gates = item[
            "gates"
        ]

        lines.append(
            (
                f"N={item['n']}: "
                f"PRIMARY={fmt(gates['primary']['value'])} "
                f"COND={fmt(gates['conditional']['value'])} "
                f"SECONDARY={fmt(gates['secondary']['value'])} "
                f"GATE={'PASS' if gates['all_pass'] else 'FAIL'} "
                "NO_AUTO_PROMOTION"
            )
        )

    lines.extend([
        "",
        (
            "DECISION: evidence collection only; "
            "no automatic routing or product change."
        ),
        "",
    ])

    return "\n".join(
        lines
    )


def write_report(
    root=ROOT,
):
    report = build_report(
        root
    )

    p = _paths(root)

    atomic_json(
        p["report_json"],
        report,
    )

    text = report_text(
        report
    )

    p["report_txt"].write_text(
        text + "\n",
        encoding="utf-8",
    )

    return report, text
