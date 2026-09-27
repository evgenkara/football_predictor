from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import subprocess
from collections import Counter
from pathlib import Path

from django.utils import timezone


SCHEMA_VERSION = "telegram_selector_arena_v1"

ROOT = Path(
    "artifacts/product/"
    "telegram_selector_arena_v1"
)

FREEZE = ROOT / "freeze.json"
CANDIDATES = ROOT / "candidates.jsonl"
SETTLEMENTS = ROOT / "settlements.jsonl"
REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"

M16G_PATH = Path(
    "artifacts/model_arena/"
    "m16g_1x2_fragility_shadow_v1/"
    "prospective_candidates.jsonl"
)

HC_THRESHOLD = 0.745

CHECKPOINTS = (
    100,
    250,
    500,
)

POLICIES = (
    "S0_CURRENT_QUALIFIED",
    "S1_HC_0745",
    "S2_M16G_SAFE50",
    "S3_M16G_SAFE25",
    "S4_M16G_SAFE10",
)


def _canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha(value):
    return hashlib.sha256(
        _canonical(value)
    ).hexdigest()


def _git_head():
    return subprocess.check_output(
        [
            "git",
            "rev-parse",
            "HEAD",
        ],
        text=True,
    ).strip()


def _iso(value):
    if value is None:
        return None

    if isinstance(value, str):
        return value

    return value.isoformat()


def _parse_dt(value):
    if value is None:
        return None

    if hasattr(value, "tzinfo"):
        return value

    from datetime import datetime

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def _read_jsonl(path):
    path = Path(path)

    if not path.exists():
        return []

    rows = []

    with path.open(
        "r",
        encoding="utf-8",
    ) as fh:

        for lineno, line in enumerate(
            fh,
            start=1,
        ):
            line = line.strip()

            if not line:
                continue

            try:
                rows.append(
                    json.loads(line)
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Invalid JSONL {path}:{lineno}"
                ) from exc

    return rows


def _atomic_json(
    path,
    value,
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
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    os.replace(
        tmp,
        path,
    )


def _append_unique(
    path,
    new_rows,
    *,
    key,
):
    new_rows = list(
        new_rows
    )

    if not new_rows:
        return 0

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    lock_path = path.with_suffix(
        path.suffix + ".lock"
    )

    added = 0

    with lock_path.open(
        "a+",
        encoding="utf-8",
    ) as lock:

        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX,
        )

        existing = {
            row[key]
            for row in _read_jsonl(
                path
            )
        }

        with path.open(
            "a",
            encoding="utf-8",
        ) as fh:

            for row in new_rows:

                if row[key] in existing:
                    continue

                fh.write(
                    json.dumps(
                        row,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )

                fh.flush()
                os.fsync(
                    fh.fileno()
                )

                existing.add(
                    row[key]
                )

                added += 1

    return added


def linear_quantile(
    values,
    q,
):
    values = sorted(
        float(value)
        for value in values
    )

    if not values:
        raise ValueError(
            "quantile requires values"
        )

    if not (
        0.0 <= q <= 1.0
    ):
        raise ValueError(
            "q must be in [0, 1]"
        )

    if len(values) == 1:
        return values[0]

    pos = (
        len(values) - 1
    ) * q

    lo = int(
        math.floor(pos)
    )

    hi = int(
        math.ceil(pos)
    )

    if lo == hi:
        return values[lo]

    weight = pos - lo

    return (
        values[lo]
        * (1.0 - weight)
        + values[hi]
        * weight
    )


def wilson_interval(
    wins,
    n,
):
    if n <= 0:
        return (
            None,
            None,
        )

    z = 1.959963984540054
    z2 = z * z

    p = wins / n

    denom = (
        1.0
        + z2 / n
    )

    center = (
        p
        + z2 / (
            2.0 * n
        )
    ) / denom

    half = (
        z
        * math.sqrt(
            p * (
                1.0 - p
            ) / n
            + z2
            / (
                4.0
                * n
                * n
            )
        )
        / denom
    )

    return (
        max(
            0.0,
            center - half,
        ),
        min(
            1.0,
            center + half,
        ),
    )


def policy_flags(
    *,
    confidence,
    risk,
    cutpoints,
):
    risk = float(
        risk
    )

    confidence = float(
        confidence
    )

    return {
        "S0_CURRENT_QUALIFIED":
            True,

        "S1_HC_0745":
            confidence
            >= HC_THRESHOLD,

        "S2_M16G_SAFE50":
            risk
            <= float(
                cutpoints[
                    "safe50"
                ]
            ),

        "S3_M16G_SAFE25":
            risk
            <= float(
                cutpoints[
                    "safe25"
                ]
            ),

        "S4_M16G_SAFE10":
            risk
            <= float(
                cutpoints[
                    "safe10"
                ]
            ),
    }


def longest_losing_streak(
    rows,
):
    current = 0
    maximum = 0

    for row in rows:

        if row[
            "correct"
        ] is False:

            current += 1

            maximum = max(
                maximum,
                current,
            )

        else:
            current = 0

    return maximum


def _load_m16g_index(
    *,
    at=None,
):
    rows = _read_jsonl(
        M16G_PATH
    )

    index = {}
    freeze_hashes = set()
    source_commits = set()

    for row in rows:

        created = _parse_dt(
            row.get(
                "candidate_created_at"
            )
        )

        if (
            at is not None
            and created is not None
            and created > at
        ):
            continue

        snapshot_id = row.get(
            "prediction_snapshot_id"
        )

        if snapshot_id is None:
            continue

        snapshot_id = int(
            snapshot_id
        )

        if snapshot_id in index:
            raise RuntimeError(
                "Duplicate M16G "
                f"prediction_snapshot_id={snapshot_id}"
            )

        index[
            snapshot_id
        ] = row

        if row.get(
            "freeze_sha256"
        ):
            freeze_hashes.add(
                row[
                    "freeze_sha256"
                ]
            )

        if row.get(
            "source_commit"
        ):
            source_commits.add(
                row[
                    "source_commit"
                ]
            )

    return (
        index,
        freeze_hashes,
        source_commits,
    )


def _qualified_universe(
    now,
):
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    from predictions.management.commands.notify_magicscore_telegram import (
        MODEL_VERSION,
        TELEGRAM_MIN_CONFIDENCE,
        telegram_market,
    )

    snapshots = (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=(
                "PROSPECTIVE"
            ),
            kickoff__gt=now,
            generated_at__lte=now,
            confidence__gte=(
                TELEGRAM_MIN_CONFIDENCE
            ),
        )
        .order_by(
            "kickoff",
            "id",
        )
    )

    rows = []

    for snapshot in snapshots:

        market = telegram_market(
            snapshot,
            now=now,
        )

        if market is None:
            continue

        rows.append(
            (
                snapshot,
                market,
            )
        )

    return rows


def _market_value(
    market,
    name,
):
    obj = market.get(
        "odds_snapshot"
    )

    if obj is None:
        return None

    if isinstance(
        obj,
        dict,
    ):
        return obj.get(
            name
        )

    return getattr(
        obj,
        name,
        None,
    )


def freeze_arena():
    if FREEZE.exists():
        raise RuntimeError(
            "Selector Arena v1 "
            "already frozen"
        )

    from predictions.management.commands.notify_magicscore_telegram import (
        MODEL_VERSION,
        TELEGRAM_MIN_CONFIDENCE,
        TELEGRAM_MIN_ODDS,
    )

    now = timezone.now()

    qualified = (
        _qualified_universe(
            now
        )
    )

    (
        m16g,
        freeze_hashes,
        source_commits,
    ) = _load_m16g_index(
        at=now
    )

    risks = []
    reference_ids = []

    for snapshot, _ in qualified:

        row = m16g.get(
            int(
                snapshot.pk
            )
        )

        if row is None:
            raise RuntimeError(
                "M16G coverage is not 100% "
                f"for freeze cohort; missing "
                f"snapshot={snapshot.pk}"
            )

        if (
            row.get(
                "predicted_outcome"
            )
            != snapshot.predicted_outcome
        ):
            raise RuntimeError(
                "M16G side mismatch "
                f"snapshot={snapshot.pk}"
            )

        risk = row.get(
            "primary_fragility_score"
        )

        if (
            risk is None
            or not math.isfinite(
                float(
                    risk
                )
            )
        ):
            raise RuntimeError(
                "Invalid M16G risk "
                f"snapshot={snapshot.pk}"
            )

        risks.append(
            float(
                risk
            )
        )

        reference_ids.append(
            int(
                snapshot.pk
            )
        )

    if len(risks) < 20:
        raise RuntimeError(
            "Freeze reference cohort too small: "
            f"N={len(risks)}"
        )

    if len(
        freeze_hashes
    ) != 1:
        raise RuntimeError(
            "Expected one M16G freeze SHA, "
            f"got {freeze_hashes}"
        )

    cutpoints = {
        "safe50": (
            linear_quantile(
                risks,
                0.50,
            )
        ),
        "safe25": (
            linear_quantile(
                risks,
                0.25,
            )
        ),
        "safe10": (
            linear_quantile(
                risks,
                0.10,
            )
        ),
    }

    payload = {
        "schema_version":
            SCHEMA_VERSION,

        "scientific_status":
            (
                "PROSPECTIVE_SCREENING_ONLY"
            ),

        "frozen_at":
            now.isoformat(),

        "source_commit":
            _git_head(),

        "product_contract": {
            "model_version":
                MODEL_VERSION,
            "snapshot_label":
                "PROSPECTIVE",
            "min_confidence":
                float(
                    TELEGRAM_MIN_CONFIDENCE
                ),
            "min_odds":
                float(
                    TELEGRAM_MIN_ODDS
                ),
        },

        "m16g_contract": {
            "freeze_sha256":
                next(
                    iter(
                        freeze_hashes
                    )
                ),
            "source_commits":
                sorted(
                    source_commits
                ),
            "risk_field":
                (
                    "primary_fragility_score"
                ),
            "risk_direction":
                (
                    "LOWER_IS_SAFER"
                ),
        },

        "reference_cohort": {
            "n":
                len(
                    reference_ids
                ),
            "snapshot_ids":
                reference_ids,
            "outcomes_read":
                False,
            "settlements_read":
                False,
        },

        "cutpoints": (
            cutpoints
        ),

        "policies": {
            "S0_CURRENT_QUALIFIED": {
                "rule":
                    "all qualified"
            },

            "S1_HC_0745": {
                "rule":
                    "confidence >= 0.745"
            },

            "S2_M16G_SAFE50": {
                "rule":
                    (
                        "primary_fragility_score "
                        "<= frozen q50"
                    )
            },

            "S3_M16G_SAFE25": {
                "rule":
                    (
                        "primary_fragility_score "
                        "<= frozen q25"
                    )
            },

            "S4_M16G_SAFE10": {
                "rule":
                    (
                        "primary_fragility_score "
                        "<= frozen q10"
                    )
            },
        },

        "checkpoints":
            list(
                CHECKPOINTS
            ),

        "scientific_guard": {
            "no_product_use":
                True,
            "no_auto_promotion":
                True,
            "no_postfreeze_threshold_fit":
                True,
            "promotion_requires_new_confirmatory_freeze":
                True,
        },
    }

    payload[
        "sha256"
    ] = _sha(
        payload
    )

    _atomic_json(
        FREEZE,
        payload,
    )

    return payload


def load_freeze():
    if not FREEZE.exists():
        raise FileNotFoundError(
            "Selector Arena freeze missing"
        )

    freeze = json.loads(
        FREEZE.read_text(
            encoding="utf-8"
        )
    )

    expected = freeze.get(
        "sha256"
    )

    unsigned = dict(
        freeze
    )

    unsigned.pop(
        "sha256",
        None,
    )

    actual = _sha(
        unsigned
    )

    if expected != actual:
        raise RuntimeError(
            "Selector Arena freeze SHA mismatch"
        )

    return freeze


def collect_candidates():
    freeze = load_freeze()

    now = timezone.now()

    existing = {
        int(
            row[
                "snapshot_id"
            ]
        )
        for row in _read_jsonl(
            CANDIDATES
        )
    }

    qualified = (
        _qualified_universe(
            now
        )
    )

    m16g, _, _ = (
        _load_m16g_index(
            at=now
        )
    )

    new_rows = []
    reasons = Counter()

    for snapshot, market in qualified:

        snapshot_id = int(
            snapshot.pk
        )

        if snapshot_id in existing:
            reasons[
                "already_recorded"
            ] += 1
            continue

        risk_row = m16g.get(
            snapshot_id
        )

        if risk_row is None:
            reasons[
                "missing_m16g"
            ] += 1
            continue

        if (
            risk_row.get(
                "predicted_outcome"
            )
            != snapshot.predicted_outcome
        ):
            reasons[
                "m16g_side_mismatch"
            ] += 1
            continue

        risk = float(
            risk_row[
                "primary_fragility_score"
            ]
        )

        odds = float(
            market[
                "odds"
            ]
        )

        flags = policy_flags(
            confidence=(
                snapshot.confidence
            ),
            risk=risk,
            cutpoints=(
                freeze[
                    "cutpoints"
                ]
            ),
        )

        odds_captured_at = (
            _market_value(
                market,
                "captured_at",
            )
        )

        row = {
            "schema_version":
                SCHEMA_VERSION,

            "freeze_sha256":
                freeze[
                    "sha256"
                ],

            "observed_at":
                now.isoformat(),

            "snapshot_id":
                snapshot_id,

            "match_id":
                int(
                    snapshot.match_id
                ),

            "kickoff":
                _iso(
                    snapshot.kickoff
                ),

            "local_match_day":
                str(
                    timezone.localtime(
                        snapshot.kickoff
                    ).date()
                ),

            "generated_at":
                _iso(
                    snapshot.generated_at
                ),

            "predicted_outcome":
                snapshot.predicted_outcome,

            "confidence":
                float(
                    snapshot.confidence
                ),

            "odds":
                odds,

            "odds_snapshot_id":
                _market_value(
                    market,
                    "pk",
                ),

            "odds_captured_at":
                _iso(
                    odds_captured_at
                ),

            "odds_snapshot_label":
                _market_value(
                    market,
                    "snapshot_label",
                ),

            "m16g": {
                "primary_fragility_score":
                    risk,

                "market_ha_gap":
                    risk_row.get(
                        "market_ha_gap"
                    ),

                "draw_pressure":
                    risk_row.get(
                        "draw_pressure"
                    ),

                "candidate_created_at":
                    risk_row.get(
                        "candidate_created_at"
                    ),

                "freeze_sha256":
                    risk_row.get(
                        "freeze_sha256"
                    ),
            },

            "policies":
                flags,

            "outcome_access":
                "PRE_OUTCOME",
        }

        new_rows.append(
            row
        )

        reasons[
            "new_candidate"
        ] += 1

    added = _append_unique(
        CANDIDATES,
        new_rows,
        key="snapshot_id",
    )

    all_rows = _read_jsonl(
        CANDIDATES
    )

    return {
        "new":
            added,
        "total":
            len(
                all_rows
            ),
        "reasons":
            dict(
                sorted(
                    reasons.items()
                )
            ),
    }


def settle_candidates():
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    candidates = _read_jsonl(
        CANDIDATES
    )

    settled_existing = {
        int(
            row[
                "snapshot_id"
            ]
        )
        for row in _read_jsonl(
            SETTLEMENTS
        )
    }

    candidate_ids = [
        int(
            row[
                "snapshot_id"
            ]
        )
        for row in candidates
        if int(
            row[
                "snapshot_id"
            ]
        )
        not in settled_existing
    ]

    snapshots = {
        int(
            snapshot.pk
        ): snapshot
        for snapshot in (
            MagicscorePredictionSnapshot.objects
            .filter(
                pk__in=candidate_ids
            )
        )
    }

    new_rows = []
    pending = 0

    for candidate in candidates:

        snapshot_id = int(
            candidate[
                "snapshot_id"
            ]
        )

        if snapshot_id in settled_existing:
            continue

        snapshot = snapshots.get(
            snapshot_id
        )

        if snapshot is None:
            continue

        if (
            snapshot.settlement_status
            != "SETTLED"
            or snapshot.correct
            is None
        ):
            pending += 1
            continue

        new_rows.append({
            "schema_version":
                SCHEMA_VERSION,

            "snapshot_id":
                snapshot_id,

            "match_id":
                int(
                    snapshot.match_id
                ),

            "kickoff":
                _iso(
                    snapshot.kickoff
                ),

            "predicted_outcome":
                snapshot.predicted_outcome,

            "actual_outcome":
                snapshot.actual_outcome,

            "correct":
                bool(
                    snapshot.correct
                ),

            "home_score":
                snapshot.home_score,

            "away_score":
                snapshot.away_score,

            "settled_at":
                _iso(
                    snapshot.settled_at
                ),

            "outcome_access":
                "POST_OUTCOME",
        })

    added = _append_unique(
        SETTLEMENTS,
        new_rows,
        key="snapshot_id",
    )

    return {
        "candidates":
            len(
                candidates
            ),

        "new_settlements":
            added,

        "settled_total":
            len(
                _read_jsonl(
                    SETTLEMENTS
                )
            ),

        "pending":
            pending,
    }


def _median(values):
    values = sorted(
        values
    )

    if not values:
        return None

    n = len(
        values
    )

    middle = n // 2

    if n % 2:
        return values[
            middle
        ]

    return (
        values[
            middle - 1
        ]
        + values[
            middle
        ]
    ) / 2.0


def build_report():
    freeze = load_freeze()

    candidates = _read_jsonl(
        CANDIDATES
    )

    settlements = {
        int(
            row[
                "snapshot_id"
            ]
        ): row
        for row in _read_jsonl(
            SETTLEMENTS
        )
    }

    all_days = sorted({
        row[
            "local_match_day"
        ]
        for row in candidates
    })

    policy_rows = {}

    for policy in POLICIES:

        selected = [
            row
            for row in candidates
            if row[
                "policies"
            ][
                policy
            ]
        ]

        settled = [
            (
                row,
                settlements[
                    int(
                        row[
                            "snapshot_id"
                        ]
                    )
                ],
            )
            for row in selected
            if int(
                row[
                    "snapshot_id"
                ]
            )
            in settlements
        ]

        ordered = sorted(
            settled,
            key=lambda pair: (
                pair[
                    0
                ][
                    "kickoff"
                ],
                pair[
                    0
                ][
                    "snapshot_id"
                ],
            ),
        )

        wins = sum(
            result[
                "correct"
            ]
            for _, result
            in ordered
        )

        n = len(
            ordered
        )

        losses = (
            n - wins
        )

        accuracy = (
            wins / n
            if n
            else None
        )

        low, high = (
            wilson_interval(
                wins,
                n,
            )
        )

        odds = [
            float(
                row[
                    "odds"
                ]
            )
            for row, _
            in ordered
        ]

        profit = sum(
            (
                float(
                    row[
                        "odds"
                    ]
                )
                - 1.0
            )
            if result[
                "correct"
            ]
            else -1.0
            for row, result
            in ordered
        )

        active_days = {
            row[
                "local_match_day"
            ]
            for row in selected
        }

        settled_rows = [
            {
                "correct":
                    result[
                        "correct"
                    ]
            }
            for _, result
            in ordered
        ]

        rejected_settled = [
            settlements[
                int(
                    row[
                        "snapshot_id"
                    ]
                )
            ]
            for row in candidates
            if (
                not row[
                    "policies"
                ][
                    policy
                ]
                and int(
                    row[
                        "snapshot_id"
                    ]
                )
                in settlements
            )
        ]

        policy_rows[
            policy
        ] = {
            "selected":
                len(
                    selected
                ),

            "coverage":
                (
                    len(
                        selected
                    )
                    / len(
                        candidates
                    )
                    if candidates
                    else None
                ),

            "settled":
                n,

            "wins":
                wins,

            "losses":
                losses,

            "accuracy":
                accuracy,

            "wilson95_low":
                low,

            "wilson95_high":
                high,

            "active_days":
                len(
                    active_days
                ),

            "picks_per_candidate_day":
                (
                    len(
                        selected
                    )
                    / len(
                        all_days
                    )
                    if all_days
                    else None
                ),

            "average_odds":
                (
                    sum(
                        odds
                    ) / len(
                        odds
                    )
                    if odds
                    else None
                ),

            "median_odds":
                _median(
                    odds
                ),

            "profit_flat_1u":
                (
                    profit
                    if odds
                    else None
                ),

            "roi_flat_1u":
                (
                    profit / len(
                        odds
                    )
                    if odds
                    else None
                ),

            "longest_losing_streak":
                longest_losing_streak(
                    settled_rows
                ),

            "rejected_wins":
                sum(
                    row[
                        "correct"
                    ]
                    is True
                    for row in rejected_settled
                ),

            "rejected_losses":
                sum(
                    row[
                        "correct"
                    ]
                    is False
                    for row in rejected_settled
                ),
        }

    report = {
        "schema_version":
            SCHEMA_VERSION,

        "generated_at":
            timezone.now().isoformat(),

        "freeze": {
            "sha256":
                freeze[
                    "sha256"
                ],

            "frozen_at":
                freeze[
                    "frozen_at"
                ],

            "cutpoints":
                freeze[
                    "cutpoints"
                ],
        },

        "candidate_count":
            len(
                candidates
            ),

        "settlement_count":
            len(
                settlements
            ),

        "candidate_days":
            len(
                all_days
            ),

        "policies":
            policy_rows,

        "scientific_status":
            (
                "PROSPECTIVE_SCREENING_ONLY"
            ),

        "product_use":
            False,
    }

    _atomic_json(
        REPORT_JSON,
        report,
    )

    def pct(value):
        if value is None:
            return "n/a"

        return (
            f"{100.0 * value:.2f}%"
        )

    def num(value):
        if value is None:
            return "n/a"

        return (
            f"{value:.3f}"
        )

    lines = [
        "=" * 128,
        (
            "MAGICSCORE TELEGRAM "
            "SELECTOR ARENA v1 — M16G"
        ),
        "=" * 128,
        (
            "PROSPECTIVE SCREENING ONLY / "
            "NO PRODUCT USE / "
            "NO AUTO PROMOTION"
        ),
        "",
        (
            "Freeze: "
            + freeze[
                "frozen_at"
            ]
        ),
        (
            "SHA256: "
            + freeze[
                "sha256"
            ]
        ),
        (
            "Reference N: "
            + str(
                freeze[
                    "reference_cohort"
                ][
                    "n"
                ]
            )
        ),
        (
            "M16G cutpoints: "
            + json.dumps(
                freeze[
                    "cutpoints"
                ],
                sort_keys=True,
            )
        ),
        "",
        (
            f"Candidates: "
            f"{len(candidates)}"
        ),
        (
            f"Settled: "
            f"{len(settlements)}"
        ),
        (
            f"Candidate days: "
            f"{len(all_days)}"
        ),
        "",
        (
            "POLICY                  "
            "SEL   COV      SET   W/L      "
            "ACC       WILSON-LOW  PICKS/DAY "
            "AVGODDS  ROI       L-STREAK "
            "REJ-W/REJ-L"
        ),
        "-" * 128,
    ]

    for policy in POLICIES:

        row = policy_rows[
            policy
        ]

        lines.append(
            f"{policy:<23} "
            f"{row['selected']:<5} "
            f"{pct(row['coverage']):<8} "
            f"{row['settled']:<5} "
            f"{row['wins']}/{row['losses']:<6} "
            f"{pct(row['accuracy']):<9} "
            f"{pct(row['wilson95_low']):<11} "
            f"{num(row['picks_per_candidate_day']):<9} "
            f"{num(row['average_odds']):<8} "
            f"{pct(row['roi_flat_1u']):<9} "
            f"{row['longest_losing_streak']:<8} "
            f"{row['rejected_wins']}/"
            f"{row['rejected_losses']}"
        )

    lines.extend([
        "",
        "CHECKPOINTS",
    ])

    for checkpoint in CHECKPOINTS:

        lines.append(
            f"N={checkpoint}: "
            f"{len(settlements)}/{checkpoint} "
            + (
                "REACHED"
                if len(
                    settlements
                )
                >= checkpoint
                else "PENDING"
            )
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        (
            "Arena v1 screens frozen policies."
        ),
        (
            "Arena v1 may not directly promote "
            "a Telegram production selector."
        ),
        (
            "Any winner requires a new independent "
            "confirmatory freeze."
        ),
        (
            "M16L is intentionally absent from v1."
        ),
    ])

    text = (
        "\n".join(
            lines
        )
        + "\n"
    )

    REPORT_TXT.write_text(
        text,
        encoding="utf-8",
    )

    return (
        report,
        text,
    )
