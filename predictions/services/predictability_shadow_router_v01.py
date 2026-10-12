from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import subprocess

from collections import Counter
from datetime import datetime
from pathlib import Path

from django.utils import timezone


SCHEMA_VERSION = (
    "predictability_shadow_router_v0.1"
)

HC_THRESHOLD = 0.745

CHECKPOINTS = (
    100,
    250,
    500,
)

POLICIES = (
    "R0_CURRENT",
    "R1_CURRENT_ALIGNED",
    "R2_PERSISTENT_ALIGNED",
    "R3_HC_CURRENT_ALIGNED",
    "R4_HC_PERSISTENT_ALIGNED",
)


ROOT = Path(
    "artifacts/product/"
    "predictability_shadow_router_v01"
)

FREEZE = ROOT / "freeze.json"

EVALUATIONS = (
    ROOT
    / "evaluation_events.jsonl"
)

SELECTIONS = (
    ROOT
    / "selections.jsonl"
)

SETTLEMENTS = (
    ROOT
    / "settlements.jsonl"
)

REPORT_JSON = (
    ROOT
    / "report.json"
)

REPORT_TXT = (
    ROOT
    / "report.txt"
)


# ============================================================
# GENERIC HELPERS
# ============================================================

def _canonical(
    value,
):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode(
        "utf-8"
    )


def _sha256(
    value,
):
    return hashlib.sha256(
        _canonical(
            value
        )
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


def _parse_dt(
    value,
):
    if value is None:
        return None

    if isinstance(
        value,
        datetime,
    ):
        return value

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def _iso(
    value,
):
    if value is None:
        return None

    if isinstance(
        value,
        str,
    ):
        return value

    return value.isoformat()


def _finite_float(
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


def _object_value(
    obj,
    name,
):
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


def _read_jsonl(
    path,
):
    path = Path(
        path
    )

    if not path.exists():
        return []

    rows = []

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
                rows.append(
                    json.loads(
                        line
                    )
                )

            except Exception as exc:
                raise RuntimeError(
                    f"Invalid JSONL "
                    f"{path}:{lineno}"
                ) from exc

    return rows


def _atomic_json(
    path,
    value,
):
    path = Path(
        path
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = path.with_suffix(
        path.suffix + ".tmp"
    )

    temporary.write_text(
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
        temporary,
        path,
    )


def _append_unique(
    path,
    rows,
    *,
    key,
):
    rows = list(
        rows
    )

    if not rows:
        return 0

    path = Path(
        path
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    lock_path = (
        path.with_suffix(
            path.suffix
            + ".lock"
        )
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
        ) as handle:

            for row in rows:

                identity = row[
                    key
                ]

                if identity in existing:
                    continue

                handle.write(
                    json.dumps(
                        row,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )

                handle.flush()

                os.fsync(
                    handle.fileno()
                )

                existing.add(
                    identity
                )

                added += 1

    return added


# ============================================================
# STATISTICS
# ============================================================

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

    probability = (
        wins / n
    )

    denominator = (
        1.0
        + z2 / n
    )

    center = (
        probability
        + z2
        / (
            2.0 * n
        )
    ) / denominator

    half = (
        z
        * math.sqrt(
            probability
            * (
                1.0
                - probability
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
            center - half,
        ),
        min(
            1.0,
            center + half,
        ),
    )


def _median(
    values,
):
    values = sorted(
        values
    )

    if not values:
        return None

    middle = (
        len(values)
        // 2
    )

    if (
        len(values)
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


def _longest_losing_streak(
    results,
):
    current = 0
    maximum = 0

    for correct in results:

        if correct is False:
            current += 1

            maximum = max(
                maximum,
                current,
            )

        else:
            current = 0

    return maximum


# ============================================================
# MARKET STATE
# ============================================================

def _normalize_no_vig(
    odds,
):
    if not isinstance(
        odds,
        dict,
    ):
        raise RuntimeError(
            "Market consensus odds missing"
        )

    prices = {}

    for outcome in (
        "H",
        "D",
        "A",
    ):
        price = _finite_float(
            odds.get(
                outcome
            )
        )

        if (
            price is None
            or price <= 1.0
        ):
            raise RuntimeError(
                "Incomplete 1X2 market consensus"
            )

        prices[
            outcome
        ] = price

    inverse = {
        outcome:
            1.0 / price
        for outcome, price
        in prices.items()
    }

    total = sum(
        inverse.values()
    )

    if total <= 0.0:
        raise RuntimeError(
            "Invalid market consensus"
        )

    return {
        outcome:
            value / total
        for outcome, value
        in inverse.items()
    }


def current_market_support(
    *,
    market,
    pick,
):
    from predictions.services.official_picks import (
        extract_match_winner_consensus,
    )

    odds_snapshot = market.get(
        "odds_snapshot"
    )

    if odds_snapshot is None:
        raise RuntimeError(
            "telegram_market returned no odds_snapshot"
        )

    odds_snapshot_id = (
        _object_value(
            odds_snapshot,
            "pk",
        )
        or _object_value(
            odds_snapshot,
            "id",
        )
    )

    if odds_snapshot_id is None:
        raise RuntimeError(
            "Current odds snapshot has no stable id"
        )

    captured_at = _object_value(
        odds_snapshot,
        "captured_at",
    )

    if captured_at is None:
        raise RuntimeError(
            "Current odds snapshot has no captured_at"
        )

    consensus = (
        extract_match_winner_consensus(
            odds_snapshot
        )
    )

    if not isinstance(
        consensus,
        dict,
    ):
        raise RuntimeError(
            "Current complete market has no "
            "1X2 consensus payload"
        )

    probabilities = (
        _normalize_no_vig(
            consensus.get(
                "odds"
            )
        )
    )

    if pick not in probabilities:
        raise RuntimeError(
            f"Unsupported 1X2 pick {pick!r}"
        )

    selected_probability = (
        probabilities[
            pick
        ]
    )

    strongest_other = max(
        probability
        for outcome, probability
        in probabilities.items()
        if outcome != pick
    )

    support_margin = (
        selected_probability
        - strongest_other
    )

    support_rank = (
        1
        + sum(
            probability
            > selected_probability
            for probability
            in probabilities.values()
        )
    )

    return {
        "odds_snapshot_id":
            int(
                odds_snapshot_id
            ),

        "captured_at":
            _iso(
                captured_at
            ),

        "selected_odds":
            float(
                market[
                    "odds"
                ]
            ),

        "selected_no_vig_probability":
            selected_probability,

        "support_margin":
            support_margin,

        "support_rank":
            support_rank,

        "aligned":
            support_rank
            == 1,

        "ha_separation":
            abs(
                probabilities[
                    "H"
                ]
                - probabilities[
                    "A"
                ]
            ),

        "probabilities":
            probabilities,
    }


# ============================================================
# FROZEN POLICIES
# ============================================================

def policy_flags(
    *,
    confidence,
    historical_rank,
    current_rank,
):
    confidence = float(
        confidence
    )

    current_aligned = (
        current_rank
        == 1
    )

    historical_aligned = (
        historical_rank
        == 1
    )

    high_confidence = (
        confidence
        >= HC_THRESHOLD
    )

    return {
        "R0_CURRENT":
            True,

        "R1_CURRENT_ALIGNED":
            current_aligned,

        "R2_PERSISTENT_ALIGNED":
            (
                historical_aligned
                and current_aligned
            ),

        "R3_HC_CURRENT_ALIGNED":
            (
                high_confidence
                and current_aligned
            ),

        "R4_HC_PERSISTENT_ALIGNED":
            (
                high_confidence
                and historical_aligned
                and current_aligned
            ),
    }


# ============================================================
# EVALUATION STATE IDENTITY
# ============================================================

def evaluation_state_identity(
    *,
    snapshot_id,
    current_market,
    market_support,
):
    """
    Deterministic identity of every state that can affect a
    frozen v0.1 routing decision.

    Important:
    M16G availability is part of the identity. Therefore a
    candidate evaluated while M16G is missing is eligible for
    a new evaluation if M16G later becomes available even when
    the current odds snapshot itself has not changed.
    """

    historical_available = (
        market_support
        .availability
        .value
        == "AVAILABLE"
    )

    historical = {
        "available":
            historical_available,

        "reference_frame":
            (
                market_support.reference_frame
                if historical_available
                else None
            ),

        "observed_at":
            (
                market_support.observed_at
                if historical_available
                else None
            ),

        "decision_ready_at":
            (
                market_support.decision_ready_at
                if historical_available
                else None
            ),

        "market_pick_probability":
            (
                market_support.market_pick_probability
                if historical_available
                else None
            ),

        "support_margin":
            (
                market_support.support_margin
                if historical_available
                else None
            ),

        "support_rank":
            (
                market_support.support_rank
                if historical_available
                else None
            ),

        "aligned":
            (
                market_support.aligned
                if historical_available
                else None
            ),

        "ha_separation":
            (
                market_support.ha_separation
                if historical_available
                else None
            ),
    }

    current = {
        "odds_snapshot_id":
            current_market[
                "odds_snapshot_id"
            ],

        "captured_at":
            current_market[
                "captured_at"
            ],

        "selected_odds":
            current_market[
                "selected_odds"
            ],

        "selected_no_vig_probability":
            current_market[
                "selected_no_vig_probability"
            ],

        "support_margin":
            current_market[
                "support_margin"
            ],

        "support_rank":
            current_market[
                "support_rank"
            ],

        "aligned":
            current_market[
                "aligned"
            ],

        "ha_separation":
            current_market[
                "ha_separation"
            ],

        "probabilities":
            current_market[
                "probabilities"
            ],
    }

    state = {
        "snapshot_id":
            int(
                snapshot_id
            ),

        "current_market":
            current,

        "m16g_t24":
            historical,
    }

    state_sha256 = _sha256(
        state
    )

    return (
        f"{int(snapshot_id)}:"
        f"{state_sha256}"
    )


# ============================================================
# FREEZE
# ============================================================

def freeze_router():
    if FREEZE.exists():
        raise RuntimeError(
            "Predictability Shadow Router v0 "
            "already frozen"
        )

    from predictions.management.commands.notify_magicscore_telegram import (
        MODEL_VERSION,
        TELEGRAM_MIN_CONFIDENCE,
        TELEGRAM_MIN_ODDS,
    )

    from predictions.services.evidence_registry import (
        default_registry,
    )

    registry = (
        default_registry()
    )

    m16g = registry.runtime(
        "M16G"
    )

    if (
        not m16g.freeze_available
        or not m16g.contract_hash
    ):
        raise RuntimeError(
            "M16G frozen contract unavailable"
        )

    now = timezone.now()

    payload = {
        "schema_version":
            SCHEMA_VERSION,

        "scientific_status":
            "PROSPECTIVE_SCREENING_ONLY",

        "frozen_at":
            now.isoformat(),

        "source_commit":
            _git_head(),

        "product_baseline": {
            "model_version":
                MODEL_VERSION,

            "snapshot_label":
                "PROSPECTIVE",

            "telegram_min_confidence":
                float(
                    TELEGRAM_MIN_CONFIDENCE
                ),

            "telegram_min_odds":
                float(
                    TELEGRAM_MIN_ODDS
                ),
        },

        "predictability_contract": {
            "profile_schema":
                "predictability_profile_v0.2",

            "required_reference_frame":
                "M16G_T24",

            "market_support_provenance":
                (
                    "observed_at/"
                    "source_updated_at/"
                    "decision_ready_at/"
                    "candidate_recorded_at"
                ),
        },

        "m16g_contract": {
            "contract_hash":
                m16g.contract_hash,

            "contract_hash_origin":
                m16g.contract_hash_origin,

            "scientific_status":
                m16g.scientific_status.value,
        },

        "hc_threshold":
            HC_THRESHOLD,

        "policies": {
            "R0_CURRENT": {
                "rule":
                    "current Telegram-qualified"
            },

            "R1_CURRENT_ALIGNED": {
                "rule":
                    (
                        "current market support_rank == 1"
                    )
            },

            "R2_PERSISTENT_ALIGNED": {
                "rule":
                    (
                        "M16G_T24 support_rank == 1 "
                        "AND current support_rank == 1"
                    )
            },

            "R3_HC_CURRENT_ALIGNED": {
                "rule":
                    (
                        "confidence >= 0.745 "
                        "AND current support_rank == 1"
                    )
            },

            "R4_HC_PERSISTENT_ALIGNED": {
                "rule":
                    (
                        "confidence >= 0.745 "
                        "AND M16G_T24 support_rank == 1 "
                        "AND current support_rank == 1"
                    )
            },
        },

        "temporal_contract": {
            "M16L":
                (
                    "RECORDED_IF_AVAILABLE_"
                    "NOT_USED_FOR_ROUTING"
                ),

            "market_evolution":
                (
                    "RECORDED_DIAGNOSTIC_ONLY_"
                    "NOT_USED_FOR_ROUTING"
                ),
        },

        "supersedes": {
            "experiment_id":
                "PREDICTABILITY_SHADOW_ROUTER_V0",

            "freeze_sha256":
                "b3f69ea8ee7eb3be322b91691a8793a5"
                "be3d7dcc8204c9c4ab08e6620ff2bdb2",

            "reason":
                (
                    "v0 evaluation identity omitted M16G "
                    "routing-feature state; superseded "
                    "before any settlement was observed"
                ),
        },

        "evaluation_contract": {
            "unit":
                (
                    "prediction snapshot + current market "
                    "state + routing feature state"
                ),

            "evaluation_identity":
                (
                    "sha256(snapshot + current market "
                    "+ M16G_T24 routing state)"
                ),

            "selection_contract":
                (
                    "first qualifying evaluation "
                    "per policy + snapshot"
                ),

            "selection_identity":
                (
                    "policy:snapshot_id"
                ),

            "append_only":
                True,
        },

        "checkpoints":
            list(
                CHECKPOINTS
            ),

        "scientific_guard": {
            "outcomes_read_at_freeze":
                False,

            "settlements_read_at_freeze":
                False,

            "no_product_use":
                True,

            "no_auto_promotion":
                True,

            "no_fitted_thresholds":
                True,

            "no_aggregate_score":
                True,

            "m16g_separation_not_a_route":
                True,

            "support_margin_delta_not_a_route":
                True,

            "m16l_not_a_route":
                True,

            "promotion_requires_independent_confirmatory_freeze":
                True,
        },
    }

    payload[
        "sha256"
    ] = _sha256(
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
            "Predictability Shadow Router v0 "
            "freeze missing"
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

    actual = _sha256(
        unsigned
    )

    if expected != actual:
        raise RuntimeError(
            "Router freeze SHA mismatch"
        )

    return freeze


# ============================================================
# QUALIFIED UNIVERSE
# ============================================================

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


# ============================================================
# EVENT -> FIRST SELECTION
# ============================================================

def derive_first_selections(
    *,
    events,
    freeze,
    existing_selection_ids=(),
):
    existing = set(
        existing_selection_ids
    )

    output = []

    ordered = sorted(
        events,
        key=lambda row: (
            _parse_dt(
                row[
                    "evaluated_at"
                ]
            ),
            row[
                "evaluation_id"
            ],
        ),
    )

    for event in ordered:

        if (
            event[
                "freeze_sha256"
            ]
            != freeze[
                "sha256"
            ]
        ):
            raise RuntimeError(
                "Evaluation belongs to another freeze"
            )

        for policy in POLICIES:

            selection_id = (
                f"{policy}:"
                f"{event['snapshot_id']}"
            )

            if selection_id in existing:
                continue

            if not event[
                "policy_eligible"
            ][
                policy
            ]:
                continue

            kickoff = _parse_dt(
                event[
                    "kickoff"
                ]
            )

            evaluated_at = _parse_dt(
                event[
                    "evaluated_at"
                ]
            )

            hours_before_kickoff = (
                (
                    kickoff
                    - evaluated_at
                ).total_seconds()
                / 3600.0
            )

            row = {
                "schema_version":
                    SCHEMA_VERSION,

                "freeze_sha256":
                    freeze[
                        "sha256"
                    ],

                "selection_id":
                    selection_id,

                "policy":
                    policy,

                "snapshot_id":
                    event[
                        "snapshot_id"
                    ],

                "match_id":
                    event[
                        "match_id"
                    ],

                "pick":
                    event[
                        "pick"
                    ],

                "kickoff":
                    event[
                        "kickoff"
                    ],

                "local_match_day":
                    event[
                        "local_match_day"
                    ],

                "selected_at":
                    event[
                        "evaluated_at"
                    ],

                "hours_before_kickoff":
                    hours_before_kickoff,

                "first_qualifying_evaluation_id":
                    event[
                        "evaluation_id"
                    ],

                "confidence":
                    event[
                        "confidence"
                    ],

                "selected_odds":
                    event[
                        "current_market"
                    ][
                        "selected_odds"
                    ],

                "current_odds_snapshot_id":
                    event[
                        "current_market"
                    ][
                        "odds_snapshot_id"
                    ],

                "current_market_captured_at":
                    event[
                        "current_market"
                    ][
                        "captured_at"
                    ],

                "current_market_support_rank":
                    event[
                        "current_market"
                    ][
                        "support_rank"
                    ],

                "current_market_aligned":
                    event[
                        "current_market"
                    ][
                        "aligned"
                    ],

                "current_support_margin":
                    event[
                        "current_market"
                    ][
                        "support_margin"
                    ],

                "m16g_available":
                    event[
                        "m16g_t24"
                    ][
                        "available"
                    ],

                "m16g_support_rank":
                    event[
                        "m16g_t24"
                    ][
                        "support_rank"
                    ],

                "m16g_aligned":
                    event[
                        "m16g_t24"
                    ][
                        "aligned"
                    ],

                "m16g_support_margin":
                    event[
                        "m16g_t24"
                    ][
                        "support_margin"
                    ],

                "m16g_observed_at":
                    event[
                        "m16g_t24"
                    ][
                        "observed_at"
                    ],

                "m16l_available":
                    event[
                        "m16l"
                    ][
                        "available"
                    ],

                "outcome_access":
                    "PRE_OUTCOME",
            }

            output.append(
                row
            )

            existing.add(
                selection_id
            )

    return output


def _materialize_missing_selections(
    freeze,
):
    events = _read_jsonl(
        EVALUATIONS
    )

    selections = _read_jsonl(
        SELECTIONS
    )

    existing = {
        row[
            "selection_id"
        ]
        for row in selections
    }

    rows = derive_first_selections(
        events=events,
        freeze=freeze,
        existing_selection_ids=existing,
    )

    return _append_unique(
        SELECTIONS,
        rows,
        key="selection_id",
    )


# ============================================================
# COLLECT / EVALUATE
# ============================================================

def collect_router():
    from predictions.services.predictability_profile_builder import (
        build_predictability_profile,
    )

    freeze = load_freeze()

    now = timezone.now()

    existing = {
        row[
            "evaluation_id"
        ]
        for row in _read_jsonl(
            EVALUATIONS
        )
    }

    qualified = (
        _qualified_universe(
            now
        )
    )

    new_events = []

    reasons = Counter()

    for snapshot, market in qualified:

        current = (
            current_market_support(
                market=market,
                pick=(
                    snapshot.predicted_outcome
                ),
            )
        )

        _, profile = (
            build_predictability_profile(
                snapshot_id=(
                    snapshot.pk
                ),
                decision_at=now,
            )
        )

        if (
            profile.trace.disposition.value
            != "RESEARCH_ONLY"
        ):
            raise RuntimeError(
                "Router received non-research profile"
            )

        if (
            profile.feature_families
            is None
        ):
            raise RuntimeError(
                "PredictabilityProfile has no "
                "feature_families"
            )

        market_support = (
            profile
            .feature_families
            .market_support
        )

        temporal = (
            profile
            .feature_families
            .temporal
        )

        historical_available = (
            market_support
            .availability
            .value
            == "AVAILABLE"
        )

        evaluation_id = (
            evaluation_state_identity(
                snapshot_id=(
                    snapshot.pk
                ),
                current_market=(
                    current
                ),
                market_support=(
                    market_support
                ),
            )
        )

        if evaluation_id in existing:
            reasons[
                "already_evaluated"
            ] += 1
            continue

        if (
            historical_available
            and market_support.reference_frame
            != freeze[
                "predictability_contract"
            ][
                "required_reference_frame"
            ]
        ):
            raise RuntimeError(
                "Unexpected historical market "
                "reference frame"
            )

        historical_rank = (
            market_support.support_rank
            if historical_available
            else None
        )

        flags = policy_flags(
            confidence=(
                snapshot.confidence
            ),
            historical_rank=(
                historical_rank
            ),
            current_rank=(
                current[
                    "support_rank"
                ]
            ),
        )

        current_captured_at = (
            _parse_dt(
                current[
                    "captured_at"
                ]
            )
        )

        if (
            current_captured_at
            is None
            or current_captured_at
            > now
        ):
            raise RuntimeError(
                "Current market timestamp "
                "violates evaluation time"
            )

        historical_observed_at = (
            _parse_dt(
                market_support.observed_at
            )
            if historical_available
            else None
        )

        support_delta = None

        probability_delta = None

        if historical_available:

            support_delta = (
                current[
                    "support_margin"
                ]
                - float(
                    market_support.support_margin
                )
            )

            probability_delta = (
                current[
                    "selected_no_vig_probability"
                ]
                - float(
                    market_support.market_pick_probability
                )
            )

        event = {
            "schema_version":
                SCHEMA_VERSION,

            "freeze_sha256":
                freeze[
                    "sha256"
                ],

            "evaluation_id":
                evaluation_id,

            "evaluated_at":
                now.isoformat(),

            "snapshot_id":
                int(
                    snapshot.pk
                ),

            "match_id":
                int(
                    snapshot.match_id
                ),

            "pick":
                snapshot.predicted_outcome,

            "kickoff":
                snapshot.kickoff.isoformat(),

            "local_match_day":
                str(
                    timezone.localtime(
                        snapshot.kickoff
                    ).date()
                ),

            "generated_at":
                snapshot.generated_at.isoformat(),

            "confidence":
                float(
                    snapshot.confidence
                ),

            "current_market":
                current,

            "m16g_t24": {
                "available":
                    historical_available,

                "reference_frame":
                    (
                        market_support.reference_frame
                        if historical_available
                        else None
                    ),

                "market_pick_probability":
                    (
                        market_support.market_pick_probability
                        if historical_available
                        else None
                    ),

                "support_margin":
                    (
                        market_support.support_margin
                        if historical_available
                        else None
                    ),

                "support_rank":
                    (
                        historical_rank
                    ),

                "aligned":
                    (
                        market_support.aligned
                        if historical_available
                        else None
                    ),

                "ha_separation":
                    (
                        market_support.ha_separation
                        if historical_available
                        else None
                    ),

                "observed_at":
                    (
                        market_support.observed_at
                        if historical_available
                        else None
                    ),

                "source_updated_at":
                    (
                        market_support.source_updated_at
                        if historical_available
                        else None
                    ),

                "decision_ready_at":
                    (
                        market_support.decision_ready_at
                        if historical_available
                        else None
                    ),

                "candidate_recorded_at":
                    (
                        market_support.candidate_recorded_at
                        if historical_available
                        else None
                    ),

                "age_to_current_hours":
                    (
                        (
                            current_captured_at
                            - historical_observed_at
                        ).total_seconds()
                        / 3600.0
                        if (
                            historical_observed_at
                            is not None
                        )
                        else None
                    ),
            },

            "market_evolution": {
                "selected_probability_delta":
                    probability_delta,

                "support_margin_delta":
                    support_delta,

                "diagnostic_only":
                    True,
            },

            "m16l": {
                "available":
                    (
                        temporal
                        .availability
                        .value
                        == "AVAILABLE"
                    ),

                "adverse_move_t24_t6":
                    temporal.adverse_move_t24_t6,

                "routing_enabled":
                    False,
            },

            "policy_eligible":
                flags,

            "outcome_access":
                "PRE_OUTCOME",
        }

        new_events.append(
            event
        )

        reasons[
            "new_evaluation"
        ] += 1

    added_events = _append_unique(
        EVALUATIONS,
        new_events,
        key="evaluation_id",
    )

    added_selections = (
        _materialize_missing_selections(
            freeze
        )
    )

    return {
        "qualified":
            len(
                qualified
            ),

        "new_evaluations":
            added_events,

        "evaluation_total":
            len(
                _read_jsonl(
                    EVALUATIONS
                )
            ),

        "new_selections":
            added_selections,

        "selection_total":
            len(
                _read_jsonl(
                    SELECTIONS
                )
            ),

        "reasons":
            dict(
                sorted(
                    reasons.items()
                )
            ),
    }


# ============================================================
# SETTLEMENT
# ============================================================

def settle_router():
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    selections = (
        _read_jsonl(
            SELECTIONS
        )
    )

    unique_snapshot_ids = sorted({
        int(
            row[
                "snapshot_id"
            ]
        )
        for row in selections
    })

    already = {
        int(
            row[
                "snapshot_id"
            ]
        )
        for row in _read_jsonl(
            SETTLEMENTS
        )
    }

    pending_ids = [
        snapshot_id
        for snapshot_id
        in unique_snapshot_ids
        if snapshot_id
        not in already
    ]

    snapshots = {
        int(
            snapshot.pk
        ): snapshot
        for snapshot in (
            MagicscorePredictionSnapshot.objects
            .filter(
                pk__in=pending_ids
            )
        )
    }

    new_rows = []

    pending = 0

    for snapshot_id in pending_ids:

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
                snapshot.kickoff.isoformat(),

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
        "selected_unique_snapshots":
            len(
                unique_snapshot_ids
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


# ============================================================
# REPORT
# ============================================================

def build_report():
    freeze = load_freeze()

    evaluations = (
        _read_jsonl(
            EVALUATIONS
        )
    )

    selections = (
        _read_jsonl(
            SELECTIONS
        )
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

    by_policy = {
        policy: []
        for policy in POLICIES
    }

    for row in selections:
        by_policy[
            row[
                "policy"
            ]
        ].append(
            row
        )

    baseline = {
        int(
            row[
                "snapshot_id"
            ]
        ): row
        for row in by_policy[
            "R0_CURRENT"
        ]
    }

    baseline_days = {
        row[
            "local_match_day"
        ]
        for row in baseline.values()
    }

    policy_report = {}

    for policy in POLICIES:

        selected = sorted(
            by_policy[
                policy
            ],
            key=lambda row: (
                row[
                    "selected_at"
                ],
                row[
                    "snapshot_id"
                ],
            ),
        )

        selected_ids = {
            int(
                row[
                    "snapshot_id"
                ]
            )
            for row in selected
        }

        settled_pairs = [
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

        settled_pairs.sort(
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
            )
        )

        wins = sum(
            result[
                "correct"
            ]
            is True
            for _, result
            in settled_pairs
        )

        n = len(
            settled_pairs
        )

        losses = (
            n - wins
        )

        accuracy = (
            wins / n
            if n
            else None
        )

        wilson_low, wilson_high = (
            wilson_interval(
                wins,
                n,
            )
        )

        odds = [
            float(
                selection[
                    "selected_odds"
                ]
            )
            for selection, _
            in settled_pairs
        ]

        flat_profit = sum(
            (
                float(
                    selection[
                        "selected_odds"
                    ]
                )
                - 1.0
            )
            if result[
                "correct"
            ]
            else -1.0
            for selection, result
            in settled_pairs
        )

        losing_streak = (
            _longest_losing_streak(
                [
                    result[
                        "correct"
                    ]
                    for _, result
                    in settled_pairs
                ]
            )
        )

        rejected = [
            settlements[
                snapshot_id
            ]
            for snapshot_id
            in baseline
            if (
                snapshot_id
                not in selected_ids
                and snapshot_id
                in settlements
            )
        ]

        rejected_wins = sum(
            row[
                "correct"
            ]
            is True
            for row in rejected
        )

        rejected_losses = sum(
            row[
                "correct"
            ]
            is False
            for row in rejected
        )

        delays = []

        for row in selected:

            snapshot_id = int(
                row[
                    "snapshot_id"
                ]
            )

            baseline_row = baseline.get(
                snapshot_id
            )

            if baseline_row is None:
                continue

            delay = (
                _parse_dt(
                    row[
                        "selected_at"
                    ]
                )
                - _parse_dt(
                    baseline_row[
                        "selected_at"
                    ]
                )
            ).total_seconds() / 3600.0

            delays.append(
                delay
            )

        hours_before = [
            float(
                row[
                    "hours_before_kickoff"
                ]
            )
            for row in selected
        ]

        aligned_at_selection = sum(
            row[
                "current_market_aligned"
            ]
            is True
            for row in selected
        )

        m16l_available = sum(
            row[
                "m16l_available"
            ]
            is True
            for row in selected
        )

        active_days = {
            row[
                "local_match_day"
            ]
            for row in selected
        }

        next_checkpoint = next(
            (
                checkpoint
                for checkpoint
                in CHECKPOINTS
                if n
                < checkpoint
            ),
            None,
        )

        policy_report[
            policy
        ] = {
            "selected":
                len(
                    selected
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
                wilson_low,

            "wilson95_high":
                wilson_high,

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

            "flat_profit_1u":
                (
                    flat_profit
                    if odds
                    else None
                ),

            "roi_flat_1u":
                (
                    flat_profit
                    / len(
                        odds
                    )
                    if odds
                    else None
                ),

            "longest_losing_streak":
                losing_streak,

            "baseline_candidate_days":
                len(
                    baseline_days
                ),

            "active_days":
                len(
                    active_days
                ),

            "picks_per_baseline_day":
                (
                    len(
                        selected
                    )
                    / len(
                        baseline_days
                    )
                    if baseline_days
                    else None
                ),

            "rejected_wins":
                rejected_wins,

            "rejected_losses":
                rejected_losses,

            "median_selection_delay_hours":
                _median(
                    delays
                ),

            "median_hours_before_kickoff":
                _median(
                    hours_before
                ),

            "aligned_at_selection":
                aligned_at_selection,

            "m16l_available_at_selection":
                m16l_available,

            "next_checkpoint":
                next_checkpoint,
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

            "source_commit":
                freeze[
                    "source_commit"
                ],
        },

        "evaluation_events":
            len(
                evaluations
            ),

        "selection_events":
            len(
                selections
            ),

        "settled_unique_snapshots":
            len(
                settlements
            ),

        "baseline_unique_snapshots":
            len(
                baseline
            ),

        "baseline_candidate_days":
            len(
                baseline_days
            ),

        "policies":
            policy_report,

        "scientific_status":
            "PROSPECTIVE_SCREENING_ONLY",

        "product_use":
            False,
    }

    _atomic_json(
        REPORT_JSON,
        report,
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

        return (
            f"{value:.{digits}f}"
        )

    lines = [
        "=" * 154,
        (
            "MAGICSCORE 1X2 "
            "PREDICTABILITY SHADOW ROUTER v0.1"
        ),
        "=" * 154,
        (
            "PROSPECTIVE SCREENING ONLY / "
            "NO PRODUCT USE / "
            "NO AUTO PROMOTION / "
            "NO AGGREGATE SCORE"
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
            "Source: "
            + freeze[
                "source_commit"
            ]
        ),
        "",
        (
            f"Evaluation events: "
            f"{len(evaluations)}"
        ),
        (
            f"Selection events: "
            f"{len(selections)}"
        ),
        (
            f"Baseline snapshots: "
            f"{len(baseline)}"
        ),
        (
            f"Settled snapshots: "
            f"{len(settlements)}"
        ),
        (
            f"Baseline candidate days: "
            f"{len(baseline_days)}"
        ),
        "",
        (
            "POLICY                       "
            "SEL   SET   W/L       ACC       "
            "WILSON-LOW PICKS/DAY AVGODDS ROI       "
            "REJ-W/L  DELAYh  HRS-BKO  ALIGNED M16L NEXT"
        ),
        "-" * 154,
    ]

    for policy in POLICIES:

        row = policy_report[
            policy
        ]

        lines.append(
            f"{policy:<28} "
            f"{row['selected']:<5} "
            f"{row['settled']:<5} "
            f"{row['wins']}/{row['losses']:<7} "
            f"{pct(row['accuracy']):<9} "
            f"{pct(row['wilson95_low']):<10} "
            f"{number(row['picks_per_baseline_day']):<9} "
            f"{number(row['average_odds']):<7} "
            f"{pct(row['roi_flat_1u']):<9} "
            f"{row['rejected_wins']}/"
            f"{row['rejected_losses']:<6} "
            f"{number(row['median_selection_delay_hours']):<7} "
            f"{number(row['median_hours_before_kickoff']):<8} "
            f"{row['aligned_at_selection']:<7} "
            f"{row['m16l_available_at_selection']:<4} "
            f"{str(row['next_checkpoint']):<4}"
        )

    lines.extend([
        "",
        "FROZEN POLICY CONTRACT",
    ])

    for policy in POLICIES:
        lines.append(
            f"{policy}: "
            + freeze[
                "policies"
            ][
                policy
            ][
                "rule"
            ]
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        (
            "- support margin magnitude is "
            "recorded but not routed"
        ),
        (
            "- market drift is recorded but "
            "not routed"
        ),
        (
            "- M16G H/A separation is recorded "
            "but not routed"
        ),
        (
            "- M16L is recorded if available "
            "but not routed"
        ),
        (
            "- any winner requires a new "
            "independent confirmatory freeze"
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
