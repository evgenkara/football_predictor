from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


SCHEMA_VERSION = 1

ROOT = Path(
    "artifacts/product/"
    "telegram_selector_dataset_v1"
)

DATASET = ROOT / "dataset.jsonl"
MANIFEST = ROOT / "manifest.json"
FORENSICS_JSON = ROOT / "forensics.json"
FORENSICS_TXT = ROOT / "forensics.txt"

KYIV = ZoneInfo(
    "Europe/Kyiv"
)

CONFIDENCE_BUCKETS = (
    ("<0.50", None, 0.50),
    ("0.50–<0.60", 0.50, 0.60),
    ("0.60–<0.65", 0.60, 0.65),
    ("0.65–<0.70", 0.65, 0.70),
    ("0.70–<0.745", 0.70, 0.745),
    ("0.745–<0.80", 0.745, 0.80),
    (">=0.80", 0.80, None),
)

# Fixed diagnostic grid.
#
# These thresholds are NOT a product-selection policy and are
# NOT eligible for retrospective promotion.
CONFIDENCE_FRONTIER = (
    0.50,
    0.55,
    0.60,
    0.65,
    0.70,
    0.745,
    0.80,
)

M16G_PATH = Path(
    "artifacts/model_arena/"
    "m16g_1x2_fragility_shadow_v1/"
    "prospective_candidates.jsonl"
)

M16L_PATH = Path(
    "artifacts/model_arena/"
    "m16l_temporal_market_movement_shadow_v1/"
    "prospective_candidates.jsonl"
)

M16D_PATH = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_shadow_v1/"
    "prospective_candidates.jsonl"
)

M17C_PATH = Path(
    "artifacts/model_arena/"
    "m17c_btts_model_decisiveness_shadow_v1/"
    "prospective_candidates.jsonl"
)

M17D_PATH = Path(
    "artifacts/model_arena/"
    "m17d_goal_market_router_shadow_v1/"
    "prospective_candidates.jsonl"
)


M16G_FIELDS = (
    "primary_fragility_score",
    "market_ha_gap",
    "market_home",
    "market_draw",
    "market_away",
    "draw_pressure",
    "dc_home",
    "dc_draw",
    "dc_away",
    "lambda_total",
    "totals",
    "btts_yes",
)

M16L_FIELDS = (
    "adverse_move_t24_t6",
    "market_ha_gap_t24",
    "p_pick_t24",
    "p_pick_t6",
    "draw_rise_t24_t6",
    "opposite_rise_t24_t6",
    "margin_deterioration_t24_t6",
    "hours_t6_to_kickoff",
)

M16D_FIELDS = (
    "m16d_over_25",
    "m16d_under_25",
    "market_over_25",
    "market_under_25",
    "market_lambda",
    "market_lambda_spread",
    "market_lambda_curvature",
    "bookmaker_count_25",
)

M17C_FIELDS = (
    "selected_side",
    "selected_model_probability",
    "selected_market_probability",
    "model_gap",
    "decisiveness_deficit",
    "model_market_disagreement",
    "abs_model_market_disagreement",
)

M17D_FIELDS = (
    "route",
    "route_reason",

    "totals_selected_side",
    "totals_model_support",
    "totals_gap",
    "totals_market_support",
    "totals_abs_disagreement",

    "btts_selected_side",
    "btts_model_support",
    "btts_gap",
    "btts_market_support",
    "btts_abs_disagreement",

    "model_logic_violation",
    "market_logic_violation",
    "cross_market_coherence_residual",
)


# ============================================================
# GENERIC HELPERS
# ============================================================

def utcnow():
    return datetime.now(
        timezone.utc
    )


def aware(value):
    if isinstance(
        value,
        datetime,
    ):
        result = value

    else:
        result = datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        )

    if result.tzinfo is None:
        result = result.replace(
            tzinfo=timezone.utc
        )

    return result.astimezone(
        timezone.utc
    )


def iso(value):
    if value is None:
        return None

    return aware(
        value
    ).isoformat()


def read_jsonl(path):
    path = Path(path)

    if not path.exists():
        return []

    rows = []

    for line in path.read_text(
        encoding="utf-8"
    ).splitlines():

        if line.strip():
            rows.append(
                json.loads(
                    line
                )
            )

    return rows


def write_json_atomic(
    path,
    payload,
):
    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = path.with_suffix(
        path.suffix
        + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    tmp.replace(
        path
    )


def write_jsonl_atomic(
    path,
    rows,
):
    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = path.with_suffix(
        path.suffix
        + ".tmp"
    )

    with tmp.open(
        "w",
        encoding="utf-8",
    ) as handle:

        for row in rows:
            handle.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )

            handle.write(
                "\n"
            )

    tmp.replace(
        path
    )


def valid_odds(value):
    if value is None:
        return None

    try:
        value = float(
            value
        )

    except (
        TypeError,
        ValueError,
    ):
        return None

    if (
        not math.isfinite(
            value
        )
        or value <= 1.0
    ):
        return None

    return value


def confidence_bucket(
    confidence,
):
    confidence = float(
        confidence
    )

    for name, low, high in CONFIDENCE_BUCKETS:

        if (
            (
                low is None
                or confidence >= low
            )
            and (
                high is None
                or confidence < high
            )
        ):
            return name

    return "N/A"


def odds_bucket(
    odds,
):
    odds = valid_odds(
        odds
    )

    if odds is None:
        return "MISSING"

    if odds < 1.40:
        return "<1.40"

    if odds < 1.60:
        return "1.40–<1.60"

    if odds < 1.80:
        return "1.60–<1.80"

    if odds < 2.00:
        return "1.80–<2.00"

    return ">=2.00"


def failure_type(
    predicted_outcome,
    actual_outcome,
    correct,
):
    if correct is True:
        return "WIN"

    if correct is not False:
        return None

    predicted_outcome = str(
        predicted_outcome
    )

    actual_outcome = str(
        actual_outcome
    )

    if (
        predicted_outcome
        in (
            "H",
            "A",
        )
        and actual_outcome
        == "D"
    ):
        return "DRAW_LOSS"

    if (
        predicted_outcome
        in (
            "H",
            "A",
        )
        and actual_outcome
        in (
            "H",
            "A",
        )
        and predicted_outcome
        != actual_outcome
    ):
        return "OPPOSITE_LOSS"

    return "OTHER_LOSS"


def flat_profit(
    correct,
    odds,
):
    odds = valid_odds(
        odds
    )

    if (
        odds is None
        or correct is None
    ):
        return None

    return (
        odds - 1.0
        if bool(
            correct
        )
        else -1.0
    )


def project_fields(
    row,
    fields,
):
    return {
        field: row.get(
            field
        )
        for field in fields
    }


# ============================================================
# TEMPORAL PROVENANCE
# ============================================================

def feature_state(
    candidate,
    send_at,
    fields,
):
    if candidate is None:
        return {
            "status": "MISSING",
            "candidate_created_at": None,
            "features": None,
        }

    created_raw = (
        candidate.get(
            "candidate_created_at"
        )
    )

    if created_raw is None:
        return {
            "status": "NO_CREATION_TIME",
            "candidate_created_at": None,
            "features": None,
        }

    created = aware(
        created_raw
    )

    send_at = aware(
        send_at
    )

    status = (
        "AT_SEND"
        if created <= send_at
        else "POST_SEND_RESEARCH_ONLY"
    )

    return {
        "status": (
            status
        ),
        "candidate_created_at": (
            created.isoformat()
        ),
        "features": (
            project_fields(
                candidate,
                fields,
            )
        ),
    }


def split_feature_state(
    state,
):
    if state[
        "status"
    ] == "AT_SEND":

        return (
            state[
                "features"
            ],
            None,
        )

    if state[
        "status"
    ] == "POST_SEND_RESEARCH_ONLY":

        return (
            None,
            state[
                "features"
            ],
        )

    return (
        None,
        None,
    )


# ============================================================
# SHADOW SOURCE INDEXES
# ============================================================

def unique_index(
    rows,
    key_fn,
    name,
):
    result = {}

    for row in rows:

        key = key_fn(
            row
        )

        if key in result:
            raise RuntimeError(
                f"duplicate {name} key: {key}"
            )

        result[
            key
        ] = row

    return result


def load_shadow_indexes():
    m16g_rows = read_jsonl(
        M16G_PATH
    )

    m16l_rows = read_jsonl(
        M16L_PATH
    )

    m16d_rows = read_jsonl(
        M16D_PATH
    )

    m17c_rows = read_jsonl(
        M17C_PATH
    )

    m17d_rows = read_jsonl(
        M17D_PATH
    )

    return {
        "m16g": {
            "rows": m16g_rows,
            "index": unique_index(
                m16g_rows,
                lambda row: int(
                    row[
                        "prediction_snapshot_id"
                    ]
                ),
                "M16G prediction_snapshot_id",
            ),
        },

        "m16l": {
            "rows": m16l_rows,
            "index": unique_index(
                m16l_rows,
                lambda row: int(
                    row[
                        "match_id"
                    ]
                ),
                "M16L match_id",
            ),
        },

        "m16d": {
            "rows": m16d_rows,
            "index": unique_index(
                m16d_rows,
                lambda row: int(
                    row[
                        "match_id"
                    ]
                ),
                "M16D match_id",
            ),
        },

        "m17c": {
            "rows": m17c_rows,
            "index": unique_index(
                m17c_rows,
                lambda row: int(
                    row[
                        "match_id"
                    ]
                ),
                "M17C match_id",
            ),
        },

        "m17d": {
            "rows": m17d_rows,
            "index": unique_index(
                m17d_rows,
                lambda row: int(
                    row[
                        "match_id"
                    ]
                ),
                "M17D match_id",
            ),
        },
    }


def exact_m16l_candidate(
    snapshot,
    indexes,
):
    candidate = (
        indexes[
            "m16l"
        ][
            "index"
        ].get(
            int(
                snapshot.match_id
            )
        )
    )

    if candidate is None:
        return None

    if (
        str(
            candidate.get(
                "predicted_outcome"
            )
        )
        != str(
            snapshot.predicted_outcome
        )
    ):
        return None

    if (
        aware(
            candidate[
                "v091_generated_at"
            ]
        )
        != aware(
            snapshot.generated_at
        )
    ):
        return None

    if (
        aware(
            candidate[
                "v091_data_cutoff"
            ]
        )
        != aware(
            snapshot.data_cutoff
        )
    ):
        return None

    return candidate


# ============================================================
# DATASET BUILD
# ============================================================

def build_dataset_rows():
    # Lazy ORM import keeps pure helpers testable without
    # requiring Django settings at module import time.
    from predictions.models import (
        MagicscoreTelegramDelivery,
    )

    deliveries = list(
        MagicscoreTelegramDelivery.objects
        .filter(
            prediction_sent_at__isnull=False,
            subscriber__is_admin=False,
        )
        .exclude(
            subscriber_id=2
        )
        .select_related(
            "snapshot"
        )
        .order_by(
            "prediction_sent_at",
            "pk",
        )
    )

    grouped = defaultdict(
        list
    )

    for delivery in deliveries:
        grouped[
            delivery.snapshot_id
        ].append(
            delivery
        )

    shadow = (
        load_shadow_indexes()
    )

    dataset = []

    for snapshot_id in sorted(
        grouped
    ):
        rows = sorted(
            grouped[
                snapshot_id
            ],
            key=lambda row: (
                row.prediction_sent_at,
                row.pk,
            ),
        )

        first = rows[
            0
        ]

        snapshot = (
            first.snapshot
        )

        send_at = aware(
            first.prediction_sent_at
        )

        generated_at = aware(
            snapshot.generated_at
        )

        data_cutoff = aware(
            snapshot.data_cutoff
        )

        kickoff = aware(
            snapshot.kickoff
        )

        if generated_at > send_at:
            raise RuntimeError(
                "prediction snapshot generated after "
                f"Telegram send: snapshot={snapshot.pk}"
            )

        if data_cutoff > generated_at:
            raise RuntimeError(
                "snapshot data_cutoff after generated_at: "
                f"snapshot={snapshot.pk}"
            )

        if send_at >= kickoff:
            raise RuntimeError(
                "Telegram prediction sent at/after kickoff: "
                f"snapshot={snapshot.pk}"
            )

        odds = valid_odds(
            first.predicted_outcome_odds_at_send
        )

        plan_counts = Counter(
            str(
                row.plan_at_send
            )
            for row in rows
            if row.plan_at_send
        )

        access_counts = Counter(
            str(
                row.access_at_send
            )
            for row in rows
            if row.access_at_send
        )

        match_id = int(
            snapshot.match_id
        )

        source_candidates = {
            "m16g": (
                shadow[
                    "m16g"
                ][
                    "index"
                ].get(
                    int(
                        snapshot.pk
                    )
                )
            ),

            "m16l": (
                exact_m16l_candidate(
                    snapshot,
                    shadow,
                )
            ),

            "m16d": (
                shadow[
                    "m16d"
                ][
                    "index"
                ].get(
                    match_id
                )
            ),

            "m17c": (
                shadow[
                    "m17c"
                ][
                    "index"
                ].get(
                    match_id
                )
            ),

            "m17d": (
                shadow[
                    "m17d"
                ][
                    "index"
                ].get(
                    match_id
                )
            ),
        }

        field_map = {
            "m16g": (
                M16G_FIELDS
            ),
            "m16l": (
                M16L_FIELDS
            ),
            "m16d": (
                M16D_FIELDS
            ),
            "m17c": (
                M17C_FIELDS
            ),
            "m17d": (
                M17D_FIELDS
            ),
        }

        provenance = {}
        features_at_send = {}
        research_after_send = {}

        for name in (
            "m16g",
            "m16l",
            "m16d",
            "m17c",
            "m17d",
        ):
            state = (
                feature_state(
                    source_candidates[
                        name
                    ],
                    send_at,
                    field_map[
                        name
                    ],
                )
            )

            provenance[
                name
            ] = {
                "status": (
                    state[
                        "status"
                    ]
                ),
                "candidate_created_at": (
                    state[
                        "candidate_created_at"
                    ]
                ),
            }

            at_send, after_send = (
                split_feature_state(
                    state
                )
            )

            features_at_send[
                name
            ] = at_send

            research_after_send[
                name
            ] = after_send

        correct = (
            snapshot.correct
        )

        actual_outcome = (
            snapshot.actual_outcome
            if snapshot.actual_outcome
            else None
        )

        failure = (
            failure_type(
                snapshot.predicted_outcome,
                actual_outcome,
                correct,
            )
            if snapshot.settlement_status
            == "SETTLED"
            else None
        )

        dataset.append({
            "schema_version": (
                SCHEMA_VERSION
            ),

            "snapshot_id": (
                int(
                    snapshot.pk
                )
            ),

            "match_id": (
                match_id
            ),

            "model_version": (
                snapshot.model_version
            ),

            "snapshot_label": (
                snapshot.snapshot_label
            ),

            "kickoff": (
                kickoff.isoformat()
            ),

            "local_match_day": str(
                kickoff.astimezone(
                    KYIV
                ).date()
            ),

            "generated_at": (
                generated_at.isoformat()
            ),

            "data_cutoff": (
                data_cutoff.isoformat()
            ),

            "artifact_fit_cutoff": (
                iso(
                    snapshot.artifact_fit_cutoff
                )
            ),

            "first_prediction_sent_at": (
                send_at.isoformat()
            ),

            "local_send_day": str(
                send_at.astimezone(
                    KYIV
                ).date()
            ),

            "delivery_count": len(
                rows
            ),

            "recipient_count": len({
                int(
                    row.subscriber_id
                )
                for row in rows
            }),

            "first_plan_at_send": (
                first.plan_at_send
            ),

            "first_access_at_send": (
                first.access_at_send
            ),

            "plan_counts": dict(
                sorted(
                    plan_counts.items()
                )
            ),

            "access_counts": dict(
                sorted(
                    access_counts.items()
                )
            ),

            "odds_at_send": (
                odds
            ),

            "odds_provenance": (
                "CONTEMPORANEOUS_PERSISTED"
                if odds is not None
                else "MISSING_HISTORICAL"
            ),

            "odds_bucket": (
                odds_bucket(
                    odds
                )
            ),

            # Base model state — guaranteed to predate send.
            "predicted_outcome": (
                snapshot.predicted_outcome
            ),

            "confidence": float(
                snapshot.confidence
            ),

            "confidence_bucket": (
                confidence_bucket(
                    snapshot.confidence
                )
            ),

            "high_confidence": bool(
                snapshot.high_confidence
            ),

            "hc_threshold": float(
                snapshot.hc_threshold
            ),

            "p_home": float(
                snapshot.p_home
            ),

            "p_draw": float(
                snapshot.p_draw
            ),

            "p_away": float(
                snapshot.p_away
            ),

            "ad_p_home": float(
                snapshot.ad_p_home
            ),

            "ad_p_draw": float(
                snapshot.ad_p_draw
            ),

            "ad_p_away": float(
                snapshot.ad_p_away
            ),

            "sos_p_home": float(
                snapshot.sos_p_home
            ),

            "sos_p_draw": float(
                snapshot.sos_p_draw
            ),

            "sos_p_away": float(
                snapshot.sos_p_away
            ),

            "direct_p_home": float(
                snapshot.direct_p_home
            ),

            "direct_p_draw": float(
                snapshot.direct_p_draw
            ),

            "direct_p_away": float(
                snapshot.direct_p_away
            ),

            "settlement_status": (
                snapshot.settlement_status
            ),

            "actual_outcome": (
                actual_outcome
            ),

            "correct": (
                correct
            ),

            "home_score": (
                snapshot.home_score
            ),

            "away_score": (
                snapshot.away_score
            ),

            "settled_at": (
                iso(
                    snapshot.settled_at
                )
            ),

            "failure_type": (
                failure
            ),

            "flat_1u_profit": (
                flat_profit(
                    correct,
                    odds,
                )
                if snapshot.settlement_status
                == "SETTLED"
                else None
            ),

            # Only these are legal candidates for future
            # retrospective selector training.
            "features_at_send": (
                features_at_send
            ),

            # Explicitly separated leakage-prone research.
            "research_after_send": (
                research_after_send
            ),

            "feature_provenance": (
                provenance
            ),
        })

    manifest = {
        "schema_version": (
            SCHEMA_VERSION
        ),

        "generated_at": (
            utcnow().isoformat()
        ),

        "scope": (
            "successful non-admin Telegram prediction deliveries"
        ),

        "unit_of_analysis": (
            "unique MagicscorePredictionSnapshot / snapshot_id"
        ),

        "deliveries": len(
            deliveries
        ),

        "unique_predictions": len(
            dataset
        ),

        "first_send_at": (
            dataset[
                0
            ][
                "first_prediction_sent_at"
            ]
            if dataset
            else None
        ),

        "last_send_at": (
            dataset[
                -1
            ][
                "first_prediction_sent_at"
            ]
            if dataset
            else None
        ),

        "odds_rule": (
            "earliest successful customer delivery only; "
            "never reconstructed historically"
        ),

        "temporal_feature_rule": (
            "shadow candidate is selector-eligible only when "
            "candidate_created_at <= first_prediction_sent_at"
        ),

        "research_sources": {
            name: len(
                shadow[
                    name
                ][
                    "rows"
                ]
            )
            for name in (
                "m16g",
                "m16l",
                "m16d",
                "m17c",
                "m17d",
            )
        },

        "product_policy_changed": (
            False
        ),
    }

    return (
        dataset,
        manifest,
    )


def build_and_write_dataset():
    rows, manifest = (
        build_dataset_rows()
    )

    write_jsonl_atomic(
        DATASET,
        rows,
    )

    write_json_atomic(
        MANIFEST,
        manifest,
    )

    return (
        rows,
        manifest,
    )


# ============================================================
# FORENSICS
# ============================================================

def metric_block(
    rows,
):
    rows = list(
        rows
    )

    settled = [
        row
        for row in rows
        if (
            row[
                "settlement_status"
            ]
            == "SETTLED"
            and row[
                "correct"
            ]
            is not None
        )
    ]

    wins = sum(
        row[
            "correct"
        ]
        is True
        for row in settled
    )

    losses = sum(
        row[
            "correct"
        ]
        is False
        for row in settled
    )

    odds_rows = [
        row
        for row in settled
        if valid_odds(
            row[
                "odds_at_send"
            ]
        )
        is not None
    ]

    profit = sum(
        float(
            row[
                "flat_1u_profit"
            ]
        )
        for row in odds_rows
    )

    return {
        "predictions": len(
            rows
        ),

        "pending": sum(
            row[
                "settlement_status"
            ]
            == "PENDING"
            for row in rows
        ),

        "void": sum(
            row[
                "settlement_status"
            ]
            == "VOID"
            for row in rows
        ),

        "settled_valid": len(
            settled
        ),

        "wins": (
            wins
        ),

        "losses": (
            losses
        ),

        "accuracy": (
            None
            if not (
                wins
                + losses
            )
            else wins
            / (
                wins
                + losses
            )
        ),

        "valid_odds": len(
            odds_rows
        ),

        "odds_coverage_settled": (
            None
            if not settled
            else len(
                odds_rows
            )
            / len(
                settled
            )
        ),

        "average_odds": (
            None
            if not odds_rows
            else sum(
                float(
                    row[
                        "odds_at_send"
                    ]
                )
                for row in odds_rows
            )
            / len(
                odds_rows
            )
        ),

        "profit_flat_1u": (
            None
            if not odds_rows
            else profit
        ),

        "roi_flat_1u": (
            None
            if not odds_rows
            else profit
            / len(
                odds_rows
            )
        ),
    }


def grouped_metrics(
    rows,
    key_fn,
):
    groups = defaultdict(
        list
    )

    for row in rows:
        groups[
            str(
                key_fn(
                    row
                )
            )
        ].append(
            row
        )

    return {
        key: metric_block(
            groups[
                key
            ]
        )
        for key in sorted(
            groups
        )
    }


def build_forensics(
    rows,
):
    rows = list(
        rows
    )

    dataset_days = sorted({
        row[
            "local_match_day"
        ]
        for row in rows
    })

    settled = [
        row
        for row in rows
        if (
            row[
                "settlement_status"
            ]
            == "SETTLED"
            and row[
                "correct"
            ]
            is not None
        )
    ]

    failure_counts = Counter(
        row[
            "failure_type"
        ]
        for row in settled
        if row[
            "failure_type"
        ]
    )

    feature_coverage = {}

    for source in (
        "m16g",
        "m16l",
        "m16d",
        "m17c",
        "m17d",
    ):
        statuses = Counter(
            row[
                "feature_provenance"
            ][
                source
            ][
                "status"
            ]
            for row in rows
        )

        feature_coverage[
            source
        ] = dict(
            sorted(
                statuses.items()
            )
        )

    frontier = []

    total_days = len(
        dataset_days
    )

    for threshold in CONFIDENCE_FRONTIER:

        selected = [
            row
            for row in rows
            if float(
                row[
                    "confidence"
                ]
            ) >= threshold
        ]

        block = (
            metric_block(
                selected
            )
        )

        selected_days = {
            row[
                "local_match_day"
            ]
            for row in selected
        }

        block.update({
            "confidence_gte": (
                threshold
            ),

            "dataset_calendar_days": (
                total_days
            ),

            "days_with_pick": len(
                selected_days
            ),

            "picks_per_dataset_day": (
                None
                if not total_days
                else len(
                    selected
                )
                / total_days
            ),
        })

        frontier.append(
            block
        )

    report = {
        "schema_version": (
            SCHEMA_VERSION
        ),

        "generated_at": (
            utcnow().isoformat()
        ),

        "scientific_status": (
            "RETROSPECTIVE_DISCOVERY_ONLY"
        ),

        "product_policy_changed": (
            False
        ),

        "overall": (
            metric_block(
                rows
            )
        ),

        "by_confidence": (
            grouped_metrics(
                rows,
                lambda row: row[
                    "confidence_bucket"
                ],
            )
        ),

        "by_predicted_outcome": (
            grouped_metrics(
                rows,
                lambda row: row[
                    "predicted_outcome"
                ],
            )
        ),

        "by_odds_bucket_known_only": (
            grouped_metrics(
                [
                    row
                    for row in rows
                    if row[
                        "odds_at_send"
                    ]
                    is not None
                ],
                lambda row: row[
                    "odds_bucket"
                ],
            )
        ),

        "by_local_match_day": (
            grouped_metrics(
                rows,
                lambda row: row[
                    "local_match_day"
                ],
            )
        ),

        "failure_types": dict(
            sorted(
                failure_counts.items()
            )
        ),

        "feature_provenance": (
            feature_coverage
        ),

        "confidence_frontier": (
            frontier
        ),

        "frontier_warning": (
            "Descriptive discovery only. "
            "Do not choose or promote a threshold from this table "
            "without a frozen prospective selector test."
        ),
    }

    return report


def load_dataset():
    return read_jsonl(
        DATASET
    )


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

    return f"{value:.{digits}f}"


def report_text(
    report,
):
    overall = (
        report[
            "overall"
        ]
    )

    lines = [
        "=" * 108,
        "MAGICSCORE TELEGRAM PERFORMANCE FORENSICS v1",
        "=" * 108,
        "",
        "RETROSPECTIVE DISCOVERY ONLY",
        "NO SELECTOR THRESHOLD / NO PRODUCT CHANGE / NO HISTORICAL ODDS RECONSTRUCTION",
        "",
        "OVERALL UNIQUE TELEGRAM PREDICTIONS",
        (
            f"N={overall['predictions']} "
            f"settled={overall['settled_valid']} "
            f"W={overall['wins']} "
            f"L={overall['losses']} "
            f"ACC={pct(overall['accuracy'])}"
        ),
        (
            f"known settled odds={overall['valid_odds']} "
            f"coverage={pct(overall['odds_coverage_settled'])} "
            f"avg_odds={number(overall['average_odds'])} "
            f"profit={number(overall['profit_flat_1u'], 2)} "
            f"ROI={pct(overall['roi_flat_1u'])}"
        ),
        "",
        "FAILURE FORENSICS",
    ]

    for key in (
        "WIN",
        "DRAW_LOSS",
        "OPPOSITE_LOSS",
        "OTHER_LOSS",
    ):
        lines.append(
            f"{key:<20} "
            f"{report['failure_types'].get(key, 0)}"
        )

    lines.extend([
        "",
        "BY CONFIDENCE",
    ])

    for bucket, block in report[
        "by_confidence"
    ].items():

        lines.append(
            f"{bucket:<16} "
            f"N={block['predictions']:<4} "
            f"settled={block['settled_valid']:<4} "
            f"W/L={block['wins']}/{block['losses']} "
            f"ACC={pct(block['accuracy'])} "
            f"oddsN={block['valid_odds']} "
            f"ROI={pct(block['roi_flat_1u'])}"
        )

    lines.extend([
        "",
        "BY PREDICTED OUTCOME",
    ])

    for outcome, block in report[
        "by_predicted_outcome"
    ].items():

        lines.append(
            f"{outcome:<8} "
            f"N={block['predictions']:<4} "
            f"settled={block['settled_valid']:<4} "
            f"W/L={block['wins']}/{block['losses']} "
            f"ACC={pct(block['accuracy'])}"
        )

    lines.extend([
        "",
        "KNOWN ODDS ONLY",
    ])

    for bucket, block in report[
        "by_odds_bucket_known_only"
    ].items():

        lines.append(
            f"{bucket:<14} "
            f"N={block['predictions']:<4} "
            f"settled={block['settled_valid']:<4} "
            f"ACC={pct(block['accuracy'])} "
            f"AVG_ODDS={number(block['average_odds'])} "
            f"ROI={pct(block['roi_flat_1u'])}"
        )

    lines.extend([
        "",
        "FEATURE TEMPORAL PROVENANCE",
        "AT_SEND features are the only features eligible for future selector research.",
    ])

    for source, states in report[
        "feature_provenance"
    ].items():

        lines.append(
            f"{source.upper():<8} "
            + " ".join(
                f"{key}={value}"
                for key, value in states.items()
            )
        )

    lines.extend([
        "",
        "CONFIDENCE × VOLUME FRONTIER — DESCRIPTIVE DISCOVERY ONLY",
        (
            "THRESHOLD   N     SETTLED   ACC       "
            "PICKS/DAY   DAYS   ODDS_N   AVG_ODDS   ROI"
        ),
        "-" * 108,
    ])

    for row in report[
        "confidence_frontier"
    ]:

        lines.append(
            f">={row['confidence_gte']:<8.3f} "
            f"{row['predictions']:<5} "
            f"{row['settled_valid']:<9} "
            f"{pct(row['accuracy']):<9} "
            f"{number(row['picks_per_dataset_day'],2):<11} "
            f"{row['days_with_pick']:<6} "
            f"{row['valid_odds']:<8} "
            f"{number(row['average_odds']):<10} "
            f"{pct(row['roi_flat_1u'])}"
        )

    lines.extend([
        "",
        "DAILY PERFORMANCE",
    ])

    for day, block in report[
        "by_local_match_day"
    ].items():

        lines.append(
            f"{day} "
            f"N={block['predictions']:<4} "
            f"settled={block['settled_valid']:<4} "
            f"W/L={block['wins']}/{block['losses']} "
            f"ACC={pct(block['accuracy'])} "
            f"ODDS_N={block['valid_odds']} "
            f"ROI={pct(block['roi_flat_1u'])}"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        (
            "This report may generate hypotheses. "
            "It cannot promote a selector policy."
        ),
        (
            "Any candidate Telegram Selector v1 must be frozen "
            "before prospective outcomes."
        ),
        (
            "research_after_send is forbidden from selector fitting "
            "or scoring."
        ),
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


def build_and_write_forensics():
    rows = (
        load_dataset()
    )

    report = (
        build_forensics(
            rows
        )
    )

    write_json_atomic(
        FORENSICS_JSON,
        report,
    )

    text = (
        report_text(
            report
        )
    )

    FORENSICS_TXT.write_text(
        text,
        encoding="utf-8",
    )

    return (
        report,
        text,
    )
