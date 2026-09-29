from __future__ import annotations

import hashlib
import json
import math

from collections import Counter, defaultdict
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_integrity import (
    build_integrity_inventory,
)


SCHEMA_VERSION = (
    "magicscore_full_model_audit_v1_pass_b"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_V1"
)

PASS_NAME = (
    "PASS_B_EVIDENCE_PERFORMANCE"
)


OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b_performance"
)


# ============================================================
# ADAPTER STATES
# ============================================================

PERFORMANCE_READY = (
    "PERFORMANCE_READY"
)

ZERO_SETTLED = (
    "ZERO_SETTLED"
)

NEEDS_ADAPTER = (
    "NEEDS_ADAPTER"
)

NO_EVIDENCE_FOUND = (
    "NO_EVIDENCE_FOUND"
)

DB_BASELINE = (
    "V091_DB"
)

SELECTION_SETTLEMENT = (
    "SELECTION_SETTLEMENT_LEDGER"
)

CANDIDATE_SETTLEMENT = (
    "CANDIDATE_SETTLEMENT_LEDGER"
)

SETTLEMENT_ONLY = (
    "SETTLEMENT_LEDGER_ONLY"
)


JOIN_KEYS = (
    "snapshot_id",
    "candidate_id",
    "selection_id",
    "prediction_id",
)


CORRECT_KEYS = (
    "correct",
    "is_correct",
    "won",
    "win",
)


ODDS_KEYS = (
    "selected_odds",
    "odds_at_send",
    "odds",
    "price",
)


PROBABILITY_KEYS = (
    "selected_probability",
    "selected_model_probability",
    "model_probability",
    "probability",
    "confidence",
)


DATE_KEYS = (
    "kickoff",
    "selected_at",
    "candidate_created_at",
    "created_at",
    "settled_at",
)


SIDE_KEYS = (
    "pick",
    "predicted_outcome",
    "prediction",
    "outcome",
)


GROUP_KEYS = (
    "policy",
    "strategy",
    "selector",
    "policy_name",
)


VOID_STATUSES = {
    "VOID",
    "PUSH",
    "CANCELLED",
    "CANCELED",
}


# ============================================================
# GENERIC
# ============================================================

def repo_root() -> Path:
    return Path(
        settings.BASE_DIR
    ).resolve()


def canonical_bytes(
    value,
) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode(
        "utf-8"
    )


def sha256_payload(
    value,
) -> str:
    return hashlib.sha256(
        canonical_bytes(
            value
        )
    ).hexdigest()


def sha256_file(
    path: Path,
) -> str:
    digest = hashlib.sha256()

    with path.open(
        "rb"
    ) as handle:

        while True:
            chunk = handle.read(
                1024 * 1024
            )

            if not chunk:
                break

            digest.update(
                chunk
            )

    return digest.hexdigest()


def safe_float(
    value,
):
    if value is None:
        return None

    try:
        result = float(
            value
        )

    except (
        TypeError,
        ValueError,
    ):
        return None

    if not math.isfinite(
        result
    ):
        return None

    return result


def safe_bool(
    value,
):
    if isinstance(
        value,
        bool,
    ):
        return value

    if value in (
        0,
        1,
    ):
        return bool(
            value
        )

    return None


def first_value(
    *rows,
    keys,
):
    for row in rows:

        if not isinstance(
            row,
            dict,
        ):
            continue

        for key in keys:

            if (
                key in row
                and row[
                    key
                ]
                is not None
            ):
                return row[
                    key
                ]

    return None


def parse_date_day(
    value,
):
    if value is None:
        return None

    text = str(
        value
    )

    if not text:
        return None

    try:
        parsed = datetime.fromisoformat(
            text.replace(
                "Z",
                "+00:00",
            )
        )

        return str(
            parsed.date()
        )

    except ValueError:

        if len(
            text
        ) >= 10:
            return text[
                :10
            ]

    return None


def median(
    values,
):
    values = sorted(
        values
    )

    if not values:
        return None

    middle = (
        len(
            values
        )
        // 2
    )

    if (
        len(
            values
        )
        % 2
    ):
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

    p = (
        wins
        / n
    )

    z2 = (
        z
        * z
    )

    denominator = (
        1.0
        + z2
        / n
    )

    center = (
        p
        + z2
        / (
            2.0
            * n
        )
    ) / denominator

    half = (
        z
        * math.sqrt(
            p
            * (
                1.0
                - p
            )
            / n
            + z2
            / (
                4.0
                * n
                * n
            )
        )
        / denominator
    )

    return (
        max(
            0.0,
            center
            - half,
        ),
        min(
            1.0,
            center
            + half,
        ),
    )


def longest_losing_streak(
    results,
):
    maximum = 0
    current = 0

    for result in results:

        if result is False:
            current += 1

            maximum = max(
                maximum,
                current,
            )

        elif result is True:
            current = 0

    return maximum


def read_jsonl(
    path: Path,
) -> list[dict]:
    rows = []

    if not path.exists():
        return rows

    with path.open(
        "r",
        encoding="utf-8",
    ) as handle:

        for lineno, line in enumerate(
            handle,
            start=1,
        ):
            line = line.strip()

            if not line:
                continue

            try:
                value = json.loads(
                    line
                )

            except Exception as exc:
                raise RuntimeError(
                    f"Invalid JSONL {path}:{lineno}"
                ) from exc

            if isinstance(
                value,
                dict,
            ):
                rows.append(
                    value
                )

    return rows


# ============================================================
# STANDARD PERFORMANCE RECORD
# ============================================================

def normalize_record(
    primary,
    settlement=None,
    *,
    group=None,
):
    settlement = (
        settlement
        or {}
    )

    status = first_value(
        settlement,
        primary,
        keys=(
            "settlement_status",
            "status",
            "result_status",
        ),
    )

    is_void = (
        str(
            status
        ).upper()
        in VOID_STATUSES
        if status is not None
        else False
    )

    correct = safe_bool(
        first_value(
            settlement,
            primary,
            keys=CORRECT_KEYS,
        )
    )

    odds = safe_float(
        first_value(
            primary,
            settlement,
            keys=ODDS_KEYS,
        )
    )

    if (
        odds is not None
        and odds <= 1.0
    ):
        odds = None

    probability = safe_float(
        first_value(
            primary,
            settlement,
            keys=PROBABILITY_KEYS,
        )
    )

    if (
        probability is not None
        and not (
            0.0
            <= probability
            <= 1.0
        )
    ):
        probability = None

    day = parse_date_day(
        first_value(
            primary,
            settlement,
            keys=DATE_KEYS,
        )
    )

    side = first_value(
        primary,
        settlement,
        keys=SIDE_KEYS,
    )

    if side is not None:
        side = str(
            side
        ).upper()

    if group is None:
        group = first_value(
            primary,
            settlement,
            keys=GROUP_KEYS,
        )

    if group is None:
        group = "ALL"

    return {
        "group":
            str(
                group
            ),

        "correct":
            correct,

        "void":
            is_void,

        "odds":
            odds,

        "probability":
            probability,

        "day":
            day,

        "side":
            side,
    }


# ============================================================
# STANDARD METRICS
# ============================================================

def performance_metrics(
    records,
):
    records = list(
        records
    )

    void_n = sum(
        row[
            "void"
        ]
        is True
        for row in records
    )

    settled = [
        row
        for row in records
        if (
            not row[
                "void"
            ]
            and row[
                "correct"
            ]
            is not None
        )
    ]

    pending_n = sum(
        (
            not row[
                "void"
            ]
            and row[
                "correct"
            ]
            is None
        )
        for row in records
    )

    wins = sum(
        row[
            "correct"
        ]
        is True
        for row in settled
    )

    losses = (
        len(
            settled
        )
        - wins
    )

    n = len(
        settled
    )

    accuracy = (
        wins
        / n
        if n
        else None
    )

    wilson_low, wilson_high = (
        wilson_interval(
            wins,
            n,
        )
    )

    odds_rows = [
        row
        for row in settled
        if row[
            "odds"
        ]
        is not None
    ]

    odds = [
        row[
            "odds"
        ]
        for row in odds_rows
    ]

    flat_profit_partial = sum(
        (
            row[
                "odds"
            ]
            - 1.0
        )
        if row[
            "correct"
        ]
        else -1.0
        for row in odds_rows
    )

    odds_coverage = (
        len(
            odds_rows
        )
        / n
        if n
        else None
    )

    roi_complete = (
        n > 0
        and len(
            odds_rows
        )
        == n
    )

    roi_flat = (
        flat_profit_partial
        / n
        if roi_complete
        else None
    )

    partial_roi = (
        flat_profit_partial
        / len(
            odds_rows
        )
        if odds_rows
        else None
    )

    probability_rows = [
        row
        for row in settled
        if row[
            "probability"
        ]
        is not None
    ]

    brier = None
    log_loss = None

    if probability_rows:

        brier = sum(
            (
                row[
                    "probability"
                ]
                - (
                    1.0
                    if row[
                        "correct"
                    ]
                    else 0.0
                )
            ) ** 2
            for row in probability_rows
        ) / len(
            probability_rows
        )

        eps = 1e-15

        losses_log = []

        for row in probability_rows:

            probability = min(
                1.0
                - eps,
                max(
                    eps,
                    row[
                        "probability"
                    ],
                ),
            )

            y = (
                1.0
                if row[
                    "correct"
                ]
                else 0.0
            )

            losses_log.append(
                -(
                    y
                    * math.log(
                        probability
                    )
                    + (
                        1.0
                        - y
                    )
                    * math.log(
                        1.0
                        - probability
                    )
                )
            )

        log_loss = (
            sum(
                losses_log
            )
            / len(
                losses_log
            )
        )

    days = sorted({
        row[
            "day"
        ]
        for row in records
        if row[
            "day"
        ]
        is not None
    })

    side_counts = Counter(
        row[
            "side"
        ]
        for row in settled
        if row[
            "side"
        ]
        is not None
    )

    results = [
        row[
            "correct"
        ]
        for row in settled
    ]

    return {
        "selection_n":
            len(
                records
            ),

        "settled_n":
            n,

        "wins":
            wins,

        "losses":
            losses,

        "void_n":
            void_n,

        "pending_n":
            pending_n,

        "accuracy":
            accuracy,

        "wilson95_low":
            wilson_low,

        "wilson95_high":
            wilson_high,

        "longest_losing_streak":
            longest_losing_streak(
                results
            ),

        "odds_n":
            len(
                odds_rows
            ),

        "odds_coverage":
            odds_coverage,

        "average_odds":
            (
                sum(
                    odds
                )
                / len(
                    odds
                )
                if odds
                else None
            ),

        "median_odds":
            median(
                odds
            ),

        "flat_profit_partial_1u":
            (
                flat_profit_partial
                if odds_rows
                else None
            ),

        "partial_roi":
            partial_roi,

        "roi_complete":
            roi_complete,

        "roi_flat_1u":
            roi_flat,

        "probability_n":
            len(
                probability_rows
            ),

        "probability_coverage":
            (
                len(
                    probability_rows
                )
                / n
                if n
                else None
            ),

        "brier_selected_outcome":
            brier,

        "binary_log_loss_selected_outcome":
            log_loss,

        "active_days":
            len(
                days
            ),

        "first_day":
            (
                days[
                    0
                ]
                if days
                else None
            ),

        "last_day":
            (
                days[
                    -1
                ]
                if days
                else None
            ),

        "selections_per_active_day":
            (
                len(
                    records
                )
                / len(
                    days
                )
                if days
                else None
            ),

        "side_counts":
            dict(
                sorted(
                    side_counts.items()
                )
            ),
    }


def grouped_metrics(
    records,
):
    groups = defaultdict(
        list
    )

    for row in records:
        groups[
            row[
                "group"
            ]
        ].append(
            row
        )

    return {
        group:
            performance_metrics(
                values
            )
        for group, values
        in sorted(
            groups.items()
        )
    }


# ============================================================
# ARTIFACT DISCOVERY
# ============================================================

def integrity_rows_by_id(
    source,
):
    return {
        row[
            "canonical_id"
        ]:
            row
        for row in source[
            "integrity_catalog"
        ]
    }


def artifact_dirs_for_unit(
    unit,
    source,
):
    directories = set(
        unit.get(
            "artifact_dirs",
            []
        )
    )

    unit_id = unit[
        "analysis_unit_id"
    ]

    for row in source[
        "integrity_catalog"
    ]:

        if (
            row.get(
                "integrity_target"
            )
            != unit_id
        ):
            continue

        directories.update(
            row.get(
                "artifact_dirs",
                []
            )
        )

    return sorted(
        directories
    )


def evidence_files_for_unit(
    unit,
    source,
):
    files = []

    for directory in artifact_dirs_for_unit(
        unit,
        source,
    ):
        root = (
            repo_root()
            / directory
        )

        if not root.exists():
            continue

        for path in root.rglob(
            "*"
        ):
            if not path.is_file():
                continue

            if path.suffix.lower() not in {
                ".json",
                ".jsonl",
                ".txt",
                ".csv",
            }:
                continue

            files.append({
                "path":
                    str(
                        path.relative_to(
                            repo_root()
                        )
                    ),

                "name":
                    path.name,

                "suffix":
                    path.suffix.lower(),

                "size_bytes":
                    path.stat().st_size,
            })

    return sorted(
        files,
        key=lambda row: row[
            "path"
        ],
    )


def matching_jsonl_files(
    evidence_files,
    tokens,
):
    result = []

    for row in evidence_files:

        if (
            row[
                "suffix"
            ]
            != ".jsonl"
        ):
            continue

        lower = row[
            "name"
        ].lower()

        if any(
            token in lower
            for token in tokens
        ):
            result.append(
                repo_root()
                / row[
                    "path"
                ]
            )

    return result


def choose_join_key(
    left,
    right,
):
    if (
        not left
        or not right
    ):
        return None

    left_keys = set()

    right_keys = set()

    for row in left[
        :100
    ]:
        left_keys.update(
            row.keys()
        )

    for row in right[
        :100
    ]:
        right_keys.update(
            row.keys()
        )

    for key in JOIN_KEYS:

        if (
            key in left_keys
            and key in right_keys
        ):
            return key

    return None


# ============================================================
# LEDGER ADAPTERS
# ============================================================

def selection_settlement_records(
    evidence_files,
):
    selection_files = (
        matching_jsonl_files(
            evidence_files,
            (
                "selection",
            ),
        )
    )

    settlement_files = (
        matching_jsonl_files(
            evidence_files,
            (
                "settlement",
            ),
        )
    )

    for selection_path in selection_files:

        selections = read_jsonl(
            selection_path
        )

        if not selections:
            continue

        for settlement_path in settlement_files:

            settlements = read_jsonl(
                settlement_path
            )

            if not settlements:
                continue

            join_key = choose_join_key(
                selections,
                settlements,
            )

            if join_key is None:
                continue

            settlement_map = {}

            for row in settlements:

                value = row.get(
                    join_key
                )

                if value is None:
                    continue

                settlement_map[
                    str(
                        value
                    )
                ] = row

            records = []

            for row in selections:

                value = row.get(
                    join_key
                )

                settlement = (
                    settlement_map.get(
                        str(
                            value
                        )
                    )
                    if value is not None
                    else None
                )

                records.append(
                    normalize_record(
                        row,
                        settlement,
                    )
                )

            return {
                "adapter":
                    SELECTION_SETTLEMENT,

                "records":
                    records,

                "files": [
                    str(
                        selection_path.relative_to(
                            repo_root()
                        )
                    ),
                    str(
                        settlement_path.relative_to(
                            repo_root()
                        )
                    ),
                ],

                "join_key":
                    join_key,
            }

    return None


def candidate_settlement_records(
    evidence_files,
):
    candidate_files = (
        matching_jsonl_files(
            evidence_files,
            (
                "candidate",
                "prospective",
            ),
        )
    )

    settlement_files = (
        matching_jsonl_files(
            evidence_files,
            (
                "settlement",
            ),
        )
    )

    for candidate_path in candidate_files:

        candidates = read_jsonl(
            candidate_path
        )

        if not candidates:
            continue

        for settlement_path in settlement_files:

            settlements = read_jsonl(
                settlement_path
            )

            if not settlements:
                continue

            join_key = choose_join_key(
                candidates,
                settlements,
            )

            if join_key is None:
                continue

            settlement_map = {}

            for row in settlements:

                value = row.get(
                    join_key
                )

                if value is None:
                    continue

                settlement_map[
                    str(
                        value
                    )
                ] = row

            records = []

            for row in candidates:

                value = row.get(
                    join_key
                )

                settlement = (
                    settlement_map.get(
                        str(
                            value
                        )
                    )
                    if value is not None
                    else None
                )

                records.append(
                    normalize_record(
                        row,
                        settlement,
                    )
                )

            return {
                "adapter":
                    CANDIDATE_SETTLEMENT,

                "records":
                    records,

                "files": [
                    str(
                        candidate_path.relative_to(
                            repo_root()
                        )
                    ),
                    str(
                        settlement_path.relative_to(
                            repo_root()
                        )
                    ),
                ],

                "join_key":
                    join_key,
            }

    return None


def settlement_only_records(
    evidence_files,
):
    settlement_files = (
        matching_jsonl_files(
            evidence_files,
            (
                "settlement",
            ),
        )
    )

    for path in settlement_files:

        rows = read_jsonl(
            path
        )

        if not rows:
            continue

        normalized = [
            normalize_record(
                row
            )
            for row in rows
        ]

        if not any(
            (
                row[
                    "correct"
                ]
                is not None
                or row[
                    "void"
                ]
            )
            for row in normalized
        ):
            continue

        return {
            "adapter":
                SETTLEMENT_ONLY,

            "records":
                normalized,

            "files": [
                str(
                    path.relative_to(
                        repo_root()
                    )
                )
            ],

            "join_key":
                None,
        }

    return None


# ============================================================
# V091 BASELINE DB ADAPTER
# ============================================================

def v091_records():
    from predictions.management.commands.notify_magicscore_telegram import (
        MODEL_VERSION,
    )

    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    queryset = (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=(
                "PROSPECTIVE"
            ),
        )
        .order_by(
            "kickoff",
            "id",
        )
    )

    records = []

    for snapshot in queryset.iterator():

        base = {
            "correct":
                snapshot.correct,

            "kickoff":
                (
                    snapshot.kickoff.isoformat()
                    if snapshot.kickoff
                    else None
                ),

            "predicted_outcome":
                snapshot.predicted_outcome,

            "confidence":
                snapshot.confidence,

            "settlement_status":
                snapshot.settlement_status,
        }

        records.append(
            normalize_record(
                base,
                group="ALL_PROSPECTIVE",
            )
        )

        confidence = safe_float(
            snapshot.confidence
        )

        if (
            confidence is not None
            and confidence >= 0.60
        ):
            records.append(
                normalize_record(
                    base,
                    group="CONF_GE_060",
                )
            )

        if (
            confidence is not None
            and confidence >= 0.745
        ):
            records.append(
                normalize_record(
                    base,
                    group="HC_GE_0745",
                )
            )

    return {
        "adapter":
            DB_BASELINE,

        "records":
            records,

        "files":
            [],

        "join_key":
            "snapshot.pk",

        "model_version":
            MODEL_VERSION,
    }


# ============================================================
# ADAPTER ROUTER
# ============================================================

def performance_adapter_for_unit(
    unit,
    source,
):
    unit_id = unit[
        "analysis_unit_id"
    ]

    evidence_files = (
        evidence_files_for_unit(
            unit,
            source,
        )
    )

    if unit_id == "V091":

        adapter = (
            v091_records()
        )

        return (
            adapter,
            evidence_files,
        )

    for adapter_fn in (
        selection_settlement_records,
        candidate_settlement_records,
        settlement_only_records,
    ):
        result = adapter_fn(
            evidence_files
        )

        if result is not None:
            return (
                result,
                evidence_files,
            )

    return (
        None,
        evidence_files,
    )


# ============================================================
# EVIDENCE EPOCH
# ============================================================

def evidence_epoch(
    unit,
):
    status = str(
        unit.get(
            "scientific_status"
        )
        or ""
    ).upper()

    if status in {
        "FROZEN_PROSPECTIVE",
        "PROSPECTIVE_SCREENING",
    }:
        return "PROSPECTIVE"

    if status == "REJECTED":
        return "REJECTED_EXPERIMENT"

    if (
        unit[
            "analysis_unit_id"
        ]
        == "V091"
    ):
        return "PROSPECTIVE_BASELINE"

    return "UNCLASSIFIED_EPOCH"


# ============================================================
# PER-UNIT AUDIT
# ============================================================

def audit_unit(
    unit,
    source,
):
    adapter, evidence_files = (
        performance_adapter_for_unit(
            unit,
            source,
        )
    )

    report_files = [
        row[
            "path"
        ]
        for row in evidence_files
        if any(
            token in row[
                "name"
            ].lower()
            for token in (
                "report",
                "summary",
                "board",
            )
        )
    ]

    if adapter is None:

        state = (
            NEEDS_ADAPTER
            if evidence_files
            else NO_EVIDENCE_FOUND
        )

        return {
            "analysis_unit_id":
                unit[
                    "analysis_unit_id"
                ],

            "family_id":
                unit.get(
                    "family_id"
                ),

            "scientific_status":
                unit.get(
                    "scientific_status"
                ),

            "integrity_class":
                unit.get(
                    "integrity_class"
                ),

            "evidence_epoch":
                evidence_epoch(
                    unit
                ),

            "evidence_state":
                state,

            "adapter":
                None,

            "evidence_files":
                evidence_files,

            "report_files":
                report_files,

            "performance":
                {},

            "scientific_notes": [
                (
                    "No standardized performance metric "
                    "was inferred from ambiguous evidence."
                )
            ],
        }

    metrics = grouped_metrics(
        adapter[
            "records"
        ]
    )

    settled_total = sum(
        row[
            "settled_n"
        ]
        for row in metrics.values()
    )

    state = (
        PERFORMANCE_READY
        if settled_total > 0
        else ZERO_SETTLED
    )

    notes = []

    for group, row in metrics.items():

        if (
            row[
                "settled_n"
            ]
            > 0
            and not row[
                "roi_complete"
            ]
        ):
            notes.append(
                (
                    f"{group}: ROI incomplete; "
                    f"odds coverage="
                    f"{row['odds_coverage']}"
                )
            )

    return {
        "analysis_unit_id":
            unit[
                "analysis_unit_id"
            ],

        "family_id":
            unit.get(
                "family_id"
            ),

        "scientific_status":
            unit.get(
                "scientific_status"
            ),

        "integrity_class":
            unit.get(
                "integrity_class"
            ),

        "evidence_epoch":
            evidence_epoch(
                unit
            ),

        "evidence_state":
            state,

        "adapter":
            adapter[
                "adapter"
            ],

        "adapter_files":
            adapter[
                "files"
            ],

        "join_key":
            adapter.get(
                "join_key"
            ),

        "evidence_files":
            evidence_files,

        "report_files":
            report_files,

        "performance":
            metrics,

        "scientific_notes":
            notes,
    }


# ============================================================
# FULL PASS B
# ============================================================

def build_performance_audit():
    source = (
        build_integrity_inventory()
    )

    units = source[
        "final_analysis_units"
    ]

    reports = [
        audit_unit(
            unit,
            source,
        )
        for unit in units
    ]

    state_counts = Counter(
        row[
            "evidence_state"
        ]
        for row in reports
    )

    adapter_counts = Counter(
        row[
            "adapter"
        ]
        or "NONE"
        for row in reports
    )

    epoch_counts = Counter(
        row[
            "evidence_epoch"
        ]
        for row in reports
    )

    performance_ready = [
        row
        for row in reports
        if row[
            "evidence_state"
        ]
        == PERFORMANCE_READY
    ]

    needs_adapter = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "evidence_state"
        ]
        == NEEDS_ADAPTER
    ]

    no_evidence = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "evidence_state"
        ]
        == NO_EVIDENCE_FOUND
    ]

    zero_settled = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "evidence_state"
        ]
        == ZERO_SETTLED
    ]

    input_path = (
        repo_root()
        / "artifacts/audits/"
        "full_model_audit_v1_3/"
        "pass_a_integrity/"
        "analysis_units.json"
    )

    payload = {
        "schema_version":
            SCHEMA_VERSION,

        "audit_version":
            AUDIT_VERSION,

        "pass":
            PASS_NAME,

        "generated_at":
            datetime.now(
                dt_timezone.utc
            ).isoformat(),

        "input_contract": {
            "analysis_units":
                len(
                    units
                ),

            "official_v1_3_path":
                str(
                    input_path.relative_to(
                        repo_root()
                    )
                ),

            "official_v1_3_sha256":
                (
                    sha256_file(
                        input_path
                    )
                    if input_path.exists()
                    else None
                ),

            "live_integrity_sha256":
                source[
                    "integrity_sha256"
                ],
        },

        "metric_contract": {
            "accuracy":
                (
                    "wins / settled non-void rows"
                ),

            "wilson_interval":
                "95% binomial Wilson",

            "roi_full":
                (
                    "reported only when odds coverage "
                    "equals 100% of settled non-void rows"
                ),

            "partial_roi":
                (
                    "diagnostic only when odds coverage "
                    "is incomplete"
                ),

            "brier":
                (
                    "selected-outcome binary Brier score "
                    "when probability exists"
                ),

            "log_loss":
                (
                    "selected-outcome binary log loss "
                    "when probability exists"
                ),

            "cross_unit_aggregate_accuracy":
                False,

            "cross_market_pooling":
                False,
        },

        "summary": {
            "analysis_units":
                len(
                    units
                ),

            "performance_ready":
                len(
                    performance_ready
                ),

            "zero_settled":
                len(
                    zero_settled
                ),

            "needs_adapter":
                len(
                    needs_adapter
                ),

            "no_evidence_found":
                len(
                    no_evidence
                ),

            "evidence_state_counts":
                dict(
                    sorted(
                        state_counts.items()
                    )
                ),

            "adapter_counts":
                dict(
                    sorted(
                        adapter_counts.items()
                    )
                ),

            "epoch_counts":
                dict(
                    sorted(
                        epoch_counts.items()
                    )
                ),
        },

        "units":
            reports,

        "adapter_backlog": {
            "needs_adapter":
                sorted(
                    needs_adapter
                ),

            "no_evidence_found":
                sorted(
                    no_evidence
                ),

            "zero_settled":
                sorted(
                    zero_settled
                ),
        },

        "scientific_guard": {
            "outcomes_read":
                True,

            "settlements_read":
                True,

            "accuracy_calculated":
                True,

            "roi_requires_complete_odds":
                True,

            "partial_roi_is_diagnostic_only":
                True,

            "cross_unit_accuracy_not_calculated":
                True,

            "scientific_status_changed":
                False,

            "evidence_registry_changed":
                False,

            "thresholds_fitted":
                False,

            "product_policy_changed":
                False,

            "automatic_model_promotion":
                False,
        },
    }

    unsigned = dict(
        payload
    )

    payload[
        "pass_b_sha256"
    ] = sha256_payload(
        unsigned
    )

    return payload


# ============================================================
# TEXT REPORT
# ============================================================

def pct(
    value,
):
    if value is None:
        return "n/a"

    return (
        f"{100.0 * value:.2f}%"
    )


def number(
    value,
    digits=3,
):
    if value is None:
        return "n/a"

    return (
        f"{value:.{digits}f}"
    )


def text_report(
    payload,
):
    summary = payload[
        "summary"
    ]

    lines = [
        "=" * 170,
        "MAGICSCORE FULL MODEL AUDIT v1",
        "PASS B — EVIDENCE & PERFORMANCE AUDIT",
        "=" * 170,
        (
            "DESCRIPTIVE PERFORMANCE ONLY / "
            "NO STATUS PROMOTION / NO THRESHOLD FITTING / "
            "NO CROSS-MARKET POOLING"
        ),
        "",
        (
            "Pass B SHA256: "
            + payload[
                "pass_b_sha256"
            ]
        ),
        (
            "Analysis units: "
            f"{summary['analysis_units']}"
        ),
        (
            "Performance ready: "
            f"{summary['performance_ready']}"
        ),
        (
            "Zero settled: "
            f"{summary['zero_settled']}"
        ),
        (
            "Needs adapter: "
            f"{summary['needs_adapter']}"
        ),
        (
            "No evidence found: "
            f"{summary['no_evidence_found']}"
        ),
        "",
        "EVIDENCE STATES",
        "-" * 170,
    ]

    for key, value in (
        summary[
            "evidence_state_counts"
        ].items()
    ):
        lines.append(
            f"{key:<34} {value}"
        )

    lines.extend([
        "",
        "STANDARDIZED PERFORMANCE",
        "-" * 170,
        (
            "UNIT                                         "
            "GROUP                         "
            "SET   W/L        ACC       WILSON-L   "
            "ODDS   ROI       P-COV    BRIER    DAYS   STATE"
        ),
    ])

    for unit in payload[
        "units"
    ]:

        if not unit[
            "performance"
        ]:

            lines.append(
                f"{unit['analysis_unit_id']:<45}"
                f"{'-':<30}"
                f"{'-':<6}"
                f"{'-':<11}"
                f"{'-':<10}"
                f"{'-':<11}"
                f"{'-':<7}"
                f"{'-':<10}"
                f"{'-':<9}"
                f"{'-':<9}"
                f"{'-':<7}"
                f"{unit['evidence_state']}"
            )

            continue

        first = True

        for group, metrics in (
            unit[
                "performance"
            ].items()
        ):

            unit_name = (
                unit[
                    "analysis_unit_id"
                ]
                if first
                else ""
            )

            first = False

            odds_display = (
                number(
                    metrics[
                        "average_odds"
                    ],
                )
            )

            roi_display = (
                pct(
                    metrics[
                        "roi_flat_1u"
                    ]
                )
                if metrics[
                    "roi_complete"
                ]
                else (
                    "partial:"
                    + pct(
                        metrics[
                            "partial_roi"
                        ]
                    )
                    if metrics[
                        "partial_roi"
                    ]
                    is not None
                    else "n/a"
                )
            )

            lines.append(
                f"{unit_name:<45}"
                f"{group[:29]:<30}"
                f"{metrics['settled_n']:<6}"
                f"{metrics['wins']}/{metrics['losses']:<8}"
                f"{pct(metrics['accuracy']):<10}"
                f"{pct(metrics['wilson95_low']):<11}"
                f"{odds_display:<7}"
                f"{roi_display:<10}"
                f"{pct(metrics['probability_coverage']):<9}"
                f"{number(metrics['brier_selected_outcome']):<9}"
                f"{metrics['active_days']:<7}"
                f"{unit['evidence_state']}"
            )

    lines.extend([
        "",
        "ADAPTER BACKLOG",
        "-" * 170,
        "NEEDS_ADAPTER:",
    ])

    if payload[
        "adapter_backlog"
    ][
        "needs_adapter"
    ]:

        for value in payload[
            "adapter_backlog"
        ][
            "needs_adapter"
        ]:
            lines.append(
                f"  {value}"
            )

    else:
        lines.append(
            "  NONE"
        )

    lines.append(
        ""
    )

    lines.append(
        "NO_EVIDENCE_FOUND:"
    )

    if payload[
        "adapter_backlog"
    ][
        "no_evidence_found"
    ]:

        for value in payload[
            "adapter_backlog"
        ][
            "no_evidence_found"
        ]:
            lines.append(
                f"  {value}"
            )

    else:
        lines.append(
            "  NONE"
        )

    lines.append(
        ""
    )

    lines.append(
        "ZERO_SETTLED:"
    )

    if payload[
        "adapter_backlog"
    ][
        "zero_settled"
    ]:

        for value in payload[
            "adapter_backlog"
        ][
            "zero_settled"
        ]:
            lines.append(
                f"  {value}"
            )

    else:
        lines.append(
            "  NONE"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 170,
        (
            "1. Cross-unit aggregate accuracy is forbidden: "
            "markets and samples overlap."
        ),
        (
            "2. Full ROI is reported only at 100% settled-odds coverage."
        ),
        (
            "3. Partial ROI is diagnostic only."
        ),
        (
            "4. UNKNOWN/legacy evidence epoch is not silently "
            "relabelled retrospective or prospective."
        ),
        (
            "5. Missing adapter does not become inferred performance."
        ),
        (
            "6. No scientific status or Evidence Registry permission changes."
        ),
        (
            "7. No thresholds are fitted and no model is promoted automatically."
        ),
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


# ============================================================
# WRITE
# ============================================================

def write_performance_report(
    payload,
):
    root = (
        repo_root()
        / OUTPUT_ROOT
    )

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    json_path = (
        root
        / "performance.json"
    )

    text_path = (
        root
        / "performance.txt"
    )

    backlog_path = (
        root
        / "adapter_backlog.json"
    )

    json_path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    text_path.write_text(
        text_report(
            payload
        ),
        encoding="utf-8",
    )

    backlog_path.write_text(
        json.dumps(
            payload[
                "adapter_backlog"
            ],
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    return (
        json_path,
        text_path,
        backlog_path,
    )
