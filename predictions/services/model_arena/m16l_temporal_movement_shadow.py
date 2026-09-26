"""M16L v1 prospective temporal market-movement shadow.

Scientific contract
-------------------
Base prediction:
    Magicscore V091, H/A selections only.

Decision point:
    first prospective collection after M16L freeze once both
    M20_T24 and M20_T6 real pre-kickoff snapshots exist.

PRIMARY:
    adverse_move_t24_t6 =
        P_M20_T24(V091 selected side)
        - P_M20_T6(V091 selected side)

Direction:
    HIGHER = more adverse movement = more fragility.

No fitted model.
No threshold.
No PICK/NO PICK routing.
No product use.
No automatic promotion.

The candidate and settlement ledgers are append-only.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

from django.core.management.base import CommandError
from django.utils import timezone

from predictions.services.model_arena.odds_microstructure_v2 import (
    build_1x2_consensus,
)


EXPERIMENT = "m16l_temporal_market_movement_shadow_v1"

ROOT = Path(
    "artifacts/model_arena/"
    "m16l_temporal_market_movement_shadow_v1"
)

FREEZE_PATH = ROOT / "prospective_freeze.json"
FREEZE_SHA_PATH = ROOT / "prospective_freeze.sha256"

CANDIDATES_PATH = ROOT / "prospective_candidates.jsonl"
SETTLEMENTS_PATH = ROOT / "prospective_settlements.jsonl"

REPORT_JSON_PATH = ROOT / "prospective_report.json"
REPORT_TXT_PATH = ROOT / "prospective_report.txt"

SERVICE_PATH = Path(
    "predictions/services/model_arena/"
    "m16l_temporal_movement_shadow.py"
)

CONSENSUS_PATH = Path(
    "predictions/services/model_arena/"
    "odds_microstructure_v2.py"
)

MODEL_VERSION = "magicscore_1x2_v0.9.1"
PREDICTION_LABEL = "PROSPECTIVE"

EARLY_LABEL = "M20_T24"
MID_LABEL = "M20_T6"

CHECKPOINTS = (
    100,
    250,
    500,
)

GATES = {
    "primary_auc_min": 0.55,
    "structural_gap_conditional_auc_min": 0.55,
    "confidence_conditional_auc_min": 0.55,
    "double_conditional_auc_min": 0.55,
}

RETROSPECTIVE_REFERENCE = {
    "n": 273,
    "primary_auc": 0.589272,
    "structural_gap_conditional_auc": 0.589977,
    "exact_m16g_gap_conditional_auc": 0.598274,
    "confidence_conditional_auc": 0.569161,
    "double_conditional_auc": 0.577164,
}


def aware(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(
            value.replace(
                "Z",
                "+00:00",
            )
        )

    if value.tzinfo is None:
        raise CommandError(
            "Naive timestamp in M16L contract"
        )

    return value


def sha256_file(path):
    path = Path(path)

    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for chunk in iter(
            lambda: handle.read(
                1024 * 1024
            ),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def read_jsonl(path):
    path = Path(path)

    if not path.is_file():
        return []

    rows = []

    with path.open(
        encoding="utf-8",
    ) as handle:
        for line_no, line in enumerate(
            handle,
            1,
        ):
            if not line.strip():
                continue

            try:
                rows.append(
                    json.loads(line)
                )
            except Exception as exc:
                raise CommandError(
                    f"Bad JSONL {path}:"
                    f"{line_no}: {exc}"
                ) from exc

    return rows


def append_jsonl(path, rows):
    path = Path(path)
    rows = list(rows)

    if not rows:
        return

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
                    allow_nan=False,
                    separators=(
                        ",",
                        ":",
                    ),
                )
                + "\n"
            )


def git_commit():
    return (
        subprocess.check_output(
            [
                "git",
                "rev-parse",
                "HEAD",
            ],
            text=True,
        )
        .strip()
    )


def git_clean(path):
    output = subprocess.check_output(
        [
            "git",
            "status",
            "--porcelain",
            "--",
            str(path),
        ],
        text=True,
    )

    return not output.strip()


def create_freeze():
    if (
        FREEZE_PATH.exists()
        or FREEZE_SHA_PATH.exists()
    ):
        raise CommandError(
            "M16L prospective freeze already exists"
        )

    if ROOT.exists() and any(
        ROOT.iterdir()
    ):
        raise CommandError(
            "M16L artifact root is not empty "
            "before freeze"
        )

    for path in (
        SERVICE_PATH,
        CONSENSUS_PATH,
    ):
        if not path.is_file():
            raise CommandError(
                f"Pinned M16L source missing: {path}"
            )

        if not git_clean(
            path
        ):
            raise CommandError(
                f"Pinned M16L source is dirty: {path}"
            )

    now = timezone.now()

    freeze = {
        "schema_version": 1,
        "experiment": EXPERIMENT,
        "frozen_at": (
            now.isoformat()
        ),
        "source_commit": (
            git_commit()
        ),

        "base_prediction": {
            "model_version": (
                MODEL_VERSION
            ),
            "snapshot_label": (
                PREDICTION_LABEL
            ),
            "eligible_outcomes": [
                "H",
                "A",
            ],
        },

        "market_snapshots": {
            "early": EARLY_LABEL,
            "mid": MID_LABEL,
        },

        "decision_point": (
            "first prospective collector run "
            "after freeze with V091 H/A + "
            "M20_T24 + M20_T6 available "
            "before kickoff"
        ),

        "primary": {
            "name": (
                "adverse_move_t24_t6"
            ),
            "formula": (
                "P_M20_T24(V091_pick) - "
                "P_M20_T6(V091_pick)"
            ),
            "risk_direction": (
                "HIGHER_IS_MORE_FRAGILE"
            ),
        },

        "secondary_diagnostics": [
            "draw_rise_t24_t6",
            "opposite_rise_t24_t6",
            "margin_deterioration_t24_t6",
        ],

        "checkpoints": list(
            CHECKPOINTS
        ),

        "checkpoint_policy": (
            "first-N candidates ordered by "
            "candidate_created_at, kickoff, match_id; "
            "checkpoint is READY only when every "
            "candidate in the first-N prefix is settled"
        ),

        "gates": dict(
            GATES
        ),

        "retrospective_reference": dict(
            RETROSPECTIVE_REFERENCE
        ),

        "pinned_assets": {
            "m16l_service": {
                "path": str(
                    SERVICE_PATH
                ),
                "sha256": sha256_file(
                    SERVICE_PATH
                ),
            },
            "odds_consensus": {
                "path": str(
                    CONSENSUS_PATH
                ),
                "sha256": sha256_file(
                    CONSENSUS_PATH
                ),
            },
        },

        "no_training": True,
        "no_threshold_selection": True,
        "no_product_routing": True,
        "no_auto_promotion": True,
    }

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    FREEZE_PATH.write_text(
        json.dumps(
            freeze,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    digest = sha256_file(
        FREEZE_PATH
    )

    FREEZE_SHA_PATH.write_text(
        f"{digest}  "
        f"{FREEZE_PATH.name}\n",
        encoding="utf-8",
    )

    return (
        freeze,
        digest,
    )


def load_freeze():
    if (
        not FREEZE_PATH.is_file()
        or not FREEZE_SHA_PATH.is_file()
    ):
        raise CommandError(
            "M16L prospective freeze missing"
        )

    expected = (
        FREEZE_SHA_PATH
        .read_text(
            encoding="utf-8",
        )
        .split()[0]
    )

    actual = sha256_file(
        FREEZE_PATH
    )

    if expected != actual:
        raise CommandError(
            "M16L prospective freeze hash mismatch"
        )

    freeze = json.loads(
        FREEZE_PATH.read_text(
            encoding="utf-8",
        )
    )

    if (
        freeze.get(
            "experiment"
        )
        != EXPERIMENT
        or freeze.get(
            "checkpoints"
        )
        != list(
            CHECKPOINTS
        )
        or freeze.get(
            "gates"
        )
        != GATES
        or freeze.get(
            "market_snapshots"
        )
        != {
            "early": EARLY_LABEL,
            "mid": MID_LABEL,
        }
        or freeze.get(
            "primary",
            {},
        ).get(
            "name"
        )
        != "adverse_move_t24_t6"
        or freeze.get(
            "primary",
            {},
        ).get(
            "risk_direction"
        )
        != "HIGHER_IS_MORE_FRAGILE"
    ):
        raise CommandError(
            "M16L frozen scientific contract mismatch"
        )

    aware(
        freeze[
            "frozen_at"
        ]
    )

    for (
        name,
        asset,
    ) in freeze[
        "pinned_assets"
    ].items():

        path = Path(
            asset[
                "path"
            ]
        )

        if not path.is_file():
            raise CommandError(
                f"M16L pinned asset missing: "
                f"{name}"
            )

        digest = sha256_file(
            path
        )

        if digest != asset[
            "sha256"
        ]:
            raise CommandError(
                f"M16L pinned asset changed: "
                f"{name}"
            )

    return (
        freeze,
        actual,
    )


def consensus_probability(
    snapshot,
):
    result = build_1x2_consensus(
        snapshot.raw_data
    )

    if not result:
        return None

    probabilities = result.get(
        "probability"
    )

    if not isinstance(
        probabilities,
        dict,
    ):
        return None

    try:
        output = {
            "HOME": float(
                probabilities[
                    "HOME"
                ]
            ),
            "DRAW": float(
                probabilities[
                    "DRAW"
                ]
            ),
            "AWAY": float(
                probabilities[
                    "AWAY"
                ]
            ),
        }

    except (
        KeyError,
        TypeError,
        ValueError,
    ):
        return None

    if not all(
        math.isfinite(
            value
        )
        for value
        in output.values()
    ):
        return None

    return output


def selected_margin(
    probabilities,
    selected,
):
    others = [
        probability
        for (
            outcome,
            probability,
        )
        in probabilities.items()
        if outcome != selected
    ]

    return (
        probabilities[
            selected
        ]
        - max(
            others
        )
    )


def movement_features(
    p24,
    p6,
    selected,
):
    opposite = (
        "AWAY"
        if selected == "HOME"
        else "HOME"
    )

    return {
        "p_pick_t24": float(
            p24[
                selected
            ]
        ),
        "p_pick_t6": float(
            p6[
                selected
            ]
        ),
        "market_ha_gap_t24": float(
            abs(
                p24[
                    "HOME"
                ]
                - p24[
                    "AWAY"
                ]
            )
        ),
        "adverse_move_t24_t6": float(
            p24[
                selected
            ]
            - p6[
                selected
            ]
        ),
        "draw_rise_t24_t6": float(
            p6[
                "DRAW"
            ]
            - p24[
                "DRAW"
            ]
        ),
        "opposite_rise_t24_t6": float(
            p6[
                opposite
            ]
            - p24[
                opposite
            ]
        ),
        "margin_deterioration_t24_t6": float(
            selected_margin(
                p24,
                selected,
            )
            - selected_margin(
                p6,
                selected,
            )
        ),
    }


def candidate_key(row):
    return int(
        row[
            "match_id"
        ]
    )


def validate_candidates(
    rows,
    freeze_hash,
):
    keys = set()

    for row in rows:
        if row.get(
            "experiment"
        ) != EXPERIMENT:
            raise CommandError(
                "Wrong M16L experiment in candidate ledger"
            )

        if row.get(
            "freeze_sha256"
        ) != freeze_hash:
            raise CommandError(
                "M16L candidate freeze hash mismatch"
            )

        key = candidate_key(
            row
        )

        if key in keys:
            raise CommandError(
                f"Duplicate M16L candidate: {key}"
            )

        keys.add(
            key
        )

        if row.get(
            "predicted_outcome"
        ) not in (
            "H",
            "A",
        ):
            raise CommandError(
                "Invalid M16L candidate outcome"
            )

        for field in (
            "confidence",
            "p_pick_t24",
            "p_pick_t6",
            "market_ha_gap_t24",
            "adverse_move_t24_t6",
            "draw_rise_t24_t6",
            "opposite_rise_t24_t6",
            "margin_deterioration_t24_t6",
        ):
            value = float(
                row[
                    field
                ]
            )

            if not math.isfinite(
                value
            ):
                raise CommandError(
                    f"Nonfinite M16L candidate "
                    f"field: {field}"
                )

        t24 = aware(
            row[
                "t24_captured_at"
            ]
        )

        t6 = aware(
            row[
                "t6_captured_at"
            ]
        )

        kickoff = aware(
            row[
                "kickoff"
            ]
        )

        created = aware(
            row[
                "candidate_created_at"
            ]
        )

        if not (
            t24
            < t6
            < kickoff
        ):
            raise CommandError(
                "M16L temporal sequence invalid"
            )

        if created >= kickoff:
            raise CommandError(
                "M16L candidate created after kickoff"
            )


def collect_candidates():
    # ORM is intentionally imported lazily.
    # Pure M16L scoring/report helpers must remain importable
    # without initializing the Django app registry.
    from predictions.models import (
        ApiFootballOddsSnapshot,
        MagicscorePredictionSnapshot,
    )

    freeze, freeze_hash = (
        load_freeze()
    )

    now = timezone.now()

    if now <= aware(
        freeze[
            "frozen_at"
        ]
    ):
        raise CommandError(
            "Current time is not after M16L freeze"
        )

    existing = read_jsonl(
        CANDIDATES_PATH
    )

    validate_candidates(
        existing,
        freeze_hash,
    )

    existing_keys = {
        candidate_key(
            row
        )
        for row
        in existing
    }

    prediction_rows = list(
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=(
                PREDICTION_LABEL
            ),
            predicted_outcome__in=(
                "H",
                "A",
            ),
            kickoff__gt=now,
        )
        .order_by(
            "kickoff",
            "match_id",
        )
    )

    prediction_ids = [
        int(
            row.match_id
        )
        for row in prediction_rows
    ]

    if len(
        prediction_ids
    ) != len(
        set(
            prediction_ids
        )
    ):
        raise CommandError(
            "Duplicate prospective V091 rows "
            "in M16L universe"
        )

    snapshot_rows = list(
        ApiFootballOddsSnapshot.objects
        .filter(
            match_id__in=(
                prediction_ids
            ),
            snapshot_label__in=(
                EARLY_LABEL,
                MID_LABEL,
            ),
            available=True,
        )
        .order_by(
            "match_id",
            "snapshot_label",
            "id",
        )
    )

    snapshots = {}

    for snapshot in snapshot_rows:
        key = (
            int(
                snapshot.match_id
            ),
            snapshot.snapshot_label,
        )

        if key in snapshots:
            raise CommandError(
                "Duplicate M16L match/label snapshot"
            )

        snapshots[
            key
        ] = snapshot

    reasons = Counter()
    output = []

    for prediction in prediction_rows:

        match_id = int(
            prediction.match_id
        )

        if match_id in existing_keys:
            reasons[
                "already_candidate"
            ] += 1
            continue

        t24 = snapshots.get(
            (
                match_id,
                EARLY_LABEL,
            )
        )

        t6 = snapshots.get(
            (
                match_id,
                MID_LABEL,
            )
        )

        if t24 is None:
            reasons[
                "missing_m20_t24"
            ] += 1
            continue

        if t6 is None:
            reasons[
                "missing_m20_t6"
            ] += 1
            continue

        if (
            t24.kickoff
            != prediction.kickoff
            or t6.kickoff
            != prediction.kickoff
        ):
            reasons[
                "kickoff_mismatch"
            ] += 1
            continue

        if not (
            t24.captured_at
            < t6.captured_at
            < prediction.kickoff
        ):
            reasons[
                "bad_capture_sequence"
            ] += 1
            continue

        if (
            prediction.generated_at
            > t6.captured_at
        ):
            reasons[
                "v091_not_available_at_t6"
            ] += 1
            continue

        if (
            prediction.data_cutoff
            > t6.captured_at
        ):
            reasons[
                "v091_cutoff_after_t6"
            ] += 1
            continue

        for snapshot in (
            t24,
            t6,
        ):
            if (
                snapshot.source_updated_at
                is not None
                and snapshot.source_updated_at
                > snapshot.captured_at
            ):
                reasons[
                    "source_after_capture"
                ] += 1
                break

        else:
            pass

        if (
            (
                t24.source_updated_at
                is not None
                and t24.source_updated_at
                > t24.captured_at
            )
            or (
                t6.source_updated_at
                is not None
                and t6.source_updated_at
                > t6.captured_at
            )
        ):
            continue

        p24 = consensus_probability(
            t24
        )

        p6 = consensus_probability(
            t6
        )

        if p24 is None:
            reasons[
                "bad_t24_consensus"
            ] += 1
            continue

        if p6 is None:
            reasons[
                "bad_t6_consensus"
            ] += 1
            continue

        selected = (
            "HOME"
            if prediction.predicted_outcome
            == "H"
            else "AWAY"
        )

        features = movement_features(
            p24,
            p6,
            selected,
        )

        candidate = {
            "schema_version": 1,
            "experiment": EXPERIMENT,
            "freeze_sha256": (
                freeze_hash
            ),

            "candidate_created_at": (
                now.isoformat()
            ),

            "match_id": (
                match_id
            ),

            "kickoff": (
                prediction.kickoff
                .isoformat()
            ),

            "predicted_outcome": (
                prediction.predicted_outcome
            ),

            "confidence": float(
                prediction.confidence
            ),

            "high_confidence": bool(
                prediction.high_confidence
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
                t24.id
            ),

            "t6_snapshot_id": int(
                t6.id
            ),

            "t24_captured_at": (
                t24.captured_at
                .isoformat()
            ),

            "t6_captured_at": (
                t6.captured_at
                .isoformat()
            ),

            "t24_source_updated_at": (
                t24.source_updated_at
                .isoformat()
                if (
                    t24.source_updated_at
                    is not None
                )
                else None
            ),

            "t6_source_updated_at": (
                t6.source_updated_at
                .isoformat()
                if (
                    t6.source_updated_at
                    is not None
                )
                else None
            ),

            "hours_t6_to_kickoff": (
                (
                    prediction.kickoff
                    - t6.captured_at
                ).total_seconds()
                / 3600.0
            ),

            **features,
        }

        output.append(
            candidate
        )

        existing_keys.add(
            match_id
        )

        reasons[
            "new_candidate"
        ] += 1

    output.sort(
        key=lambda row: (
            row[
                "kickoff"
            ],
            row[
                "match_id"
            ],
        )
    )

    append_jsonl(
        CANDIDATES_PATH,
        output,
    )

    total = (
        len(existing)
        + len(output)
    )

    return {
        "future_v091_ha": (
            len(
                prediction_rows
            )
        ),
        "new_candidates": (
            len(output)
        ),
        "candidate_total": (
            total
        ),
        "reasons": dict(
            reasons
        ),
    }


def validate_settlements(
    rows,
    freeze_hash,
):
    keys = set()

    for row in rows:
        if row.get(
            "experiment"
        ) != EXPERIMENT:
            raise CommandError(
                "Wrong M16L experiment in settlement ledger"
            )

        if row.get(
            "freeze_sha256"
        ) != freeze_hash:
            raise CommandError(
                "M16L settlement freeze hash mismatch"
            )

        key = int(
            row[
                "match_id"
            ]
        )

        if key in keys:
            raise CommandError(
                f"Duplicate M16L settlement: {key}"
            )

        keys.add(
            key
        )


def settle_candidates():
    # Settlement needs ORM access, but module import does not.
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    freeze, freeze_hash = (
        load_freeze()
    )

    candidates = read_jsonl(
        CANDIDATES_PATH
    )

    settlements = read_jsonl(
        SETTLEMENTS_PATH
    )

    validate_candidates(
        candidates,
        freeze_hash,
    )

    validate_settlements(
        settlements,
        freeze_hash,
    )

    existing = {
        int(
            row[
                "match_id"
            ]
        )
        for row
        in settlements
    }

    candidate_ids = [
        int(
            row[
                "match_id"
            ]
        )
        for row
        in candidates
        if int(
            row[
                "match_id"
            ]
        )
        not in existing
    ]

    predictions = {
        int(
            row.match_id
        ): row
        for row in (
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=MODEL_VERSION,
                snapshot_label__iexact=(
                    PREDICTION_LABEL
                ),
                match_id__in=(
                    candidate_ids
                ),
                settled=True,
                actual_outcome__in=(
                    "H",
                    "D",
                    "A",
                ),
            )
        )
    }

    now = timezone.now()
    output = []
    reasons = Counter()

    for candidate in candidates:

        match_id = int(
            candidate[
                "match_id"
            ]
        )

        if match_id in existing:
            continue

        prediction = predictions.get(
            match_id
        )

        if prediction is None:
            reasons[
                "pending"
            ] += 1
            continue

        if (
            prediction.kickoff
            .isoformat()
            != candidate[
                "kickoff"
            ]
        ):
            reasons[
                "kickoff_changed"
            ] += 1
            continue

        if (
            prediction.predicted_outcome
            != candidate[
                "predicted_outcome"
            ]
        ):
            reasons[
                "prediction_changed"
            ] += 1
            continue

        actual = str(
            prediction.actual_outcome
        )

        predicted = str(
            candidate[
                "predicted_outcome"
            ]
        )

        correct = (
            actual
            == predicted
        )

        output.append({
            "schema_version": 1,
            "experiment": EXPERIMENT,
            "freeze_sha256": (
                freeze_hash
            ),

            "match_id": (
                match_id
            ),

            "kickoff": (
                candidate[
                    "kickoff"
                ]
            ),

            "settled_at": (
                now.isoformat()
            ),

            "predicted_outcome": (
                predicted
            ),

            "actual_outcome": (
                actual
            ),

            "correct": bool(
                correct
            ),

            "loss": bool(
                not correct
            ),

            "draw_loss": bool(
                not correct
                and actual == "D"
            ),

            "opposite_loss": bool(
                not correct
                and actual != "D"
            ),
        })

        existing.add(
            match_id
        )

        reasons[
            "new_settlement"
        ] += 1

    output.sort(
        key=lambda row: (
            row[
                "kickoff"
            ],
            row[
                "match_id"
            ],
        )
    )

    append_jsonl(
        SETTLEMENTS_PATH,
        output,
    )

    return {
        "candidates": (
            len(candidates)
        ),
        "new_settlements": (
            len(output)
        ),
        "settled_total": (
            len(settlements)
            + len(output)
        ),
        "reasons": dict(
            reasons
        ),
    }


def auc_binary(
    positive_scores,
    negative_scores,
):
    positive = [
        float(value)
        for value
        in positive_scores
        if math.isfinite(
            float(value)
        )
    ]

    negative = [
        float(value)
        for value
        in negative_scores
        if math.isfinite(
            float(value)
        )
    ]

    if (
        not positive
        or not negative
    ):
        return None

    items = [
        (
            value,
            1,
        )
        for value
        in positive
    ] + [
        (
            value,
            0,
        )
        for value
        in negative
    ]

    items.sort(
        key=lambda item:
            item[0]
    )

    rank_sum_positive = 0.0
    index = 0

    while index < len(
        items
    ):
        end = index + 1

        while (
            end < len(
                items
            )
            and items[end][0]
            == items[index][0]
        ):
            end += 1

        average_rank = (
            (
                index + 1
            )
            + end
        ) / 2.0

        positives_in_group = sum(
            label
            for _, label
            in items[
                index:end
            ]
        )

        rank_sum_positive += (
            average_rank
            * positives_in_group
        )

        index = end

    n_positive = len(
        positive
    )

    n_negative = len(
        negative
    )

    return (
        rank_sum_positive
        - n_positive
        * (
            n_positive + 1
        )
        / 2.0
    ) / (
        n_positive
        * n_negative
    )


def safe_mean(values):
    values = list(
        values
    )

    if not values:
        return None

    return (
        sum(
            float(value)
            for value
            in values
        )
        / len(values)
    )


def rank_groups(
    rows,
    key,
    groups=5,
):
    if not rows:
        return {}

    ordered = sorted(
        rows,
        key=lambda row: (
            float(
                row[
                    key
                ]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    )

    output = {}

    for index, row in enumerate(
        ordered
    ):
        bucket = min(
            groups - 1,
            index
            * groups
            // len(
                ordered
            ),
        )

        output[
            int(
                row[
                    "match_id"
                ]
            )
        ] = (
            bucket + 1
        )

    return output


def pair_weighted_auc(
    rows,
    group_key,
):
    groups = sorted({
        row[
            group_key
        ]
        for row
        in rows
    })

    numerator = 0.0
    denominator = 0

    for group in groups:
        subset = [
            row
            for row
            in rows
            if row[
                group_key
            ] == group
        ]

        losses = [
            row[
                "adverse_move_t24_t6"
            ]
            for row
            in subset
            if row[
                "loss"
            ]
        ]

        correct = [
            row[
                "adverse_move_t24_t6"
            ]
            for row
            in subset
            if row[
                "correct"
            ]
        ]

        auc = auc_binary(
            losses,
            correct,
        )

        pairs = (
            len(losses)
            * len(correct)
        )

        if (
            auc is not None
            and pairs > 0
        ):
            numerator += (
                auc
                * pairs
            )

            denominator += (
                pairs
            )

    if not denominator:
        return None

    return (
        numerator
        / denominator
    )


def extreme_metrics(
    rows,
):
    if len(rows) < 10:
        return {
            "n_each": 0,
            "low20_accuracy": None,
            "high20_accuracy": None,
            "high_minus_low": None,
        }

    ordered = sorted(
        rows,
        key=lambda row: (
            float(
                row[
                    "adverse_move_t24_t6"
                ]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    )

    n = max(
        1,
        int(
            round(
                len(ordered)
                * 0.20
            )
        ),
    )

    low = ordered[
        :n
    ]

    high = ordered[
        -n:
    ]

    low_accuracy = safe_mean(
        row[
            "correct"
        ]
        for row
        in low
    )

    high_accuracy = safe_mean(
        row[
            "correct"
        ]
        for row
        in high
    )

    return {
        "n_each": n,
        "low20_accuracy": (
            low_accuracy
        ),
        "high20_accuracy": (
            high_accuracy
        ),
        "high_minus_low": (
            None
            if (
                low_accuracy
                is None
                or high_accuracy
                is None
            )
            else (
                high_accuracy
                - low_accuracy
            )
        ),
    }


def evaluate_rows(
    rows,
):
    rows = list(
        rows
    )

    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "primary_auc": None,
            "structural_gap_conditional_auc": None,
            "confidence_conditional_auc": None,
            "double_conditional_auc": None,
            **extreme_metrics(
                []
            ),
        }

    primary_auc = auc_binary(
        [
            row[
                "adverse_move_t24_t6"
            ]
            for row
            in rows
            if row[
                "loss"
            ]
        ],
        [
            row[
                "adverse_move_t24_t6"
            ]
            for row
            in rows
            if row[
                "correct"
            ]
        ],
    )

    gap_groups = rank_groups(
        rows,
        "market_ha_gap_t24",
        5,
    )

    confidence_groups = (
        rank_groups(
            rows,
            "confidence",
            5,
        )
    )

    working = []

    for row in rows:
        item = dict(
            row
        )

        match_id = int(
            row[
                "match_id"
            ]
        )

        item[
            "_gap_q"
        ] = gap_groups[
            match_id
        ]

        item[
            "_confidence_q"
        ] = (
            confidence_groups[
                match_id
            ]
        )

        item[
            "_double_q"
        ] = (
            f"G"
            f"{item['_gap_q']}"
            f"C"
            f"{item['_confidence_q']}"
        )

        working.append(
            item
        )

    return {
        "n": (
            len(rows)
        ),

        "accuracy": safe_mean(
            row[
                "correct"
            ]
            for row
            in rows
        ),

        "primary_auc": (
            primary_auc
        ),

        "structural_gap_conditional_auc": (
            pair_weighted_auc(
                working,
                "_gap_q",
            )
        ),

        "confidence_conditional_auc": (
            pair_weighted_auc(
                working,
                "_confidence_q",
            )
        ),

        "double_conditional_auc": (
            pair_weighted_auc(
                working,
                "_double_q",
            )
        ),

        **extreme_metrics(
            rows
        ),
    }


def merged_settled_rows(
    candidates,
    settlements,
):
    by_candidate = {
        int(
            row[
                "match_id"
            ]
        ): row
        for row
        in candidates
    }

    output = []

    for settlement in settlements:
        match_id = int(
            settlement[
                "match_id"
            ]
        )

        candidate = by_candidate.get(
            match_id
        )

        if candidate is None:
            raise CommandError(
                "M16L settlement without candidate"
            )

        output.append({
            **candidate,
            **settlement,
        })

    return output


def checkpoint_report(
    candidates,
    settlements,
    n,
):
    ordered_candidates = sorted(
        candidates,
        key=lambda row: (
            row[
                "candidate_created_at"
            ],
            row[
                "kickoff"
            ],
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    )

    if len(
        ordered_candidates
    ) < n:
        return {
            "checkpoint_n": n,
            "candidate_prefix": (
                len(
                    ordered_candidates
                )
            ),
            "settled_prefix": 0,
            "status": (
                "INSUFFICIENT_CANDIDATES"
            ),
            "metrics": None,
        }

    prefix = (
        ordered_candidates[
            :n
        ]
    )

    settlements_by_match = {
        int(
            row[
                "match_id"
            ]
        ): row
        for row
        in settlements
    }

    settled_prefix = sum(
        int(
            candidate[
                "match_id"
            ]
        )
        in settlements_by_match
        for candidate
        in prefix
    )

    if settled_prefix < n:
        return {
            "checkpoint_n": n,
            "candidate_prefix": n,
            "settled_prefix": (
                settled_prefix
            ),
            "status": (
                "AWAITING_SETTLEMENTS"
            ),
            "metrics": None,
        }

    rows = []

    for candidate in prefix:
        settlement = (
            settlements_by_match[
                int(
                    candidate[
                        "match_id"
                    ]
                )
            ]
        )

        rows.append({
            **candidate,
            **settlement,
        })

    metrics = evaluate_rows(
        rows
    )

    gates = {
        "primary_auc": (
            metrics[
                "primary_auc"
            ]
            is not None
            and metrics[
                "primary_auc"
            ]
            >= GATES[
                "primary_auc_min"
            ]
        ),

        "structural_gap_conditional_auc": (
            metrics[
                "structural_gap_conditional_auc"
            ]
            is not None
            and metrics[
                "structural_gap_conditional_auc"
            ]
            >= GATES[
                "structural_gap_conditional_auc_min"
            ]
        ),

        "confidence_conditional_auc": (
            metrics[
                "confidence_conditional_auc"
            ]
            is not None
            and metrics[
                "confidence_conditional_auc"
            ]
            >= GATES[
                "confidence_conditional_auc_min"
            ]
        ),

        "double_conditional_auc": (
            metrics[
                "double_conditional_auc"
            ]
            is not None
            and metrics[
                "double_conditional_auc"
            ]
            >= GATES[
                "double_conditional_auc_min"
            ]
        ),
    }

    return {
        "checkpoint_n": n,
        "candidate_prefix": n,
        "settled_prefix": n,
        "status": "READY",
        "metrics": metrics,
        "gates": gates,
        "all_gates_pass": all(
            gates.values()
        ),
    }


def build_report():
    freeze, freeze_hash = (
        load_freeze()
    )

    candidates = read_jsonl(
        CANDIDATES_PATH
    )

    settlements = read_jsonl(
        SETTLEMENTS_PATH
    )

    validate_candidates(
        candidates,
        freeze_hash,
    )

    validate_settlements(
        settlements,
        freeze_hash,
    )

    candidate_ids = {
        int(
            row[
                "match_id"
            ]
        )
        for row
        in candidates
    }

    settlement_ids = {
        int(
            row[
                "match_id"
            ]
        )
        for row
        in settlements
    }

    if not settlement_ids.issubset(
        candidate_ids
    ):
        raise CommandError(
            "M16L settlement ledger contains "
            "unknown candidate"
        )

    settled_rows = (
        merged_settled_rows(
            candidates,
            settlements,
        )
    )

    report = {
        "schema_version": 1,
        "experiment": EXPERIMENT,

        "freeze": {
            "frozen_at": (
                freeze[
                    "frozen_at"
                ]
            ),
            "sha256": (
                freeze_hash
            ),
            "source_commit": (
                freeze[
                    "source_commit"
                ]
            ),
        },

        "counts": {
            "candidates": (
                len(
                    candidates
                )
            ),
            "settled": (
                len(
                    settlements
                )
            ),
            "pending": (
                len(
                    candidates
                )
                - len(
                    settlements
                )
            ),
        },

        "all_settled_descriptive": (
            evaluate_rows(
                settled_rows
            )
        ),

        "gates": dict(
            GATES
        ),

        "checkpoints": [
            checkpoint_report(
                candidates,
                settlements,
                n,
            )
            for n in CHECKPOINTS
        ],

        "decision": (
            "evidence collection only; "
            "no automatic routing or product change"
        ),
    }

    return report


def fmt(value):
    if value is None:
        return "n/a"

    return f"{value:.4f}"


def report_text(
    report,
):
    metrics = report[
        "all_settled_descriptive"
    ]

    lines = [
        "=" * 96,
        "MAGICSCORE M16L TEMPORAL MARKET MOVEMENT SHADOW v1",
        "=" * 96,
        "",
        (
            "PRIMARY: adverse T24→T6 movement "
            "against frozen V091 H/A pick"
        ),
        (
            "PROSPECTIVE ONLY / NO THRESHOLD / "
            "NO PRODUCT USE / NO AUTO PROMOTION"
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
            "Settled: "
            f"{report['counts']['settled']}"
        ),
        (
            "Pending: "
            f"{report['counts']['pending']}"
        ),
        "",
        "ALL SETTLED — DESCRIPTIVE",
        (
            f"N={metrics['n']} "
            f"ACC={fmt(metrics['accuracy'])}"
        ),
        (
            "PRIMARY adverse-move AUC: "
            f"{fmt(metrics['primary_auc'])}"
        ),
        (
            "structural-gap conditional AUC: "
            f"{fmt(metrics['structural_gap_conditional_auc'])}"
        ),
        (
            "confidence conditional AUC: "
            f"{fmt(metrics['confidence_conditional_auc'])}"
        ),
        (
            "double gap×confidence conditional AUC: "
            f"{fmt(metrics['double_conditional_auc'])}"
        ),
        (
            "LOW20/HIGH20 accuracy: "
            f"{fmt(metrics['low20_accuracy'])} / "
            f"{fmt(metrics['high20_accuracy'])}"
        ),
        "",
        "FROZEN GATES",
        (
            "PRIMARY >= "
            f"{GATES['primary_auc_min']:.2f}"
        ),
        (
            "STRUCTURAL CONDITIONAL >= "
            f"{GATES['structural_gap_conditional_auc_min']:.2f}"
        ),
        (
            "CONFIDENCE CONDITIONAL >= "
            f"{GATES['confidence_conditional_auc_min']:.2f}"
        ),
        (
            "DOUBLE CONDITIONAL >= "
            f"{GATES['double_conditional_auc_min']:.2f}"
        ),
        "",
        "CHECKPOINTS",
    ]

    for checkpoint in report[
        "checkpoints"
    ]:
        n = checkpoint[
            "checkpoint_n"
        ]

        status = checkpoint[
            "status"
        ]

        settled = checkpoint[
            "settled_prefix"
        ]

        if status != "READY":
            lines.append(
                f"N={n}: "
                f"{settled}/{n} "
                f"{status}"
            )
            continue

        metrics = checkpoint[
            "metrics"
        ]

        lines.append(
            (
                f"N={n}: READY "
                f"AUC={fmt(metrics['primary_auc'])} "
                f"GAP={fmt(metrics['structural_gap_conditional_auc'])} "
                f"CONF={fmt(metrics['confidence_conditional_auc'])} "
                f"DOUBLE={fmt(metrics['double_conditional_auc'])} "
                f"ALL_PASS={checkpoint['all_gates_pass']}"
            )
        )

    lines.extend([
        "",
        (
            "DECISION: evidence collection only; "
            "no automatic routing or product change."
        ),
    ])

    return "\n".join(
        lines
    )


def write_report():
    report = build_report()

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    REPORT_JSON_PATH.write_text(
        json.dumps(
            report,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    text = report_text(
        report
    )

    REPORT_TXT_PATH.write_text(
        text + "\n",
        encoding="utf-8",
    )

    return (
        report,
        text,
    )
