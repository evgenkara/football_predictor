from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    checked_candidates as checked_m17c_candidates,
)


EXPERIMENT = "m17d_goal_market_router_shadow_v1"
SCHEMA_VERSION = 1

ROOT = Path(
    "artifacts/model_arena/"
    "m17d_goal_market_router_shadow_v1"
)

FREEZE = "freeze.json"
CANDIDATES = "prospective_candidates.jsonl"
SETTLEMENTS = "prospective_settlements.jsonl"
REPORT_JSON = "prospective_report.json"
REPORT_TXT = "prospective_report.txt"

M16D_ROOT = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_shadow_v1"
)

M16D_FREEZE = (
    M16D_ROOT
    / "prospective_freeze.json"
)

M16D_FREEZE_SHA = (
    M16D_ROOT
    / "prospective_freeze.sha256"
)

M16D_CANDIDATES = (
    M16D_ROOT
    / "prospective_candidates.jsonl"
)

M16D_SETTLEMENTS = (
    M16D_ROOT
    / "prospective_settlements.jsonl"
)

M13_ROOT = Path(
    "artifacts/model_arena/"
    "btts_m13_v1"
)

M13_CANDIDATES = (
    M13_ROOT
    / "prospective_candidates.jsonl"
)

CHECKPOINTS = (
    100,
    250,
    500,
)

CONFIRMATORY_CHECKPOINT = 500

ROUTER_POLICY = {
    "name": "strict_pareto_v1",
    "totals": (
        "totals_gap > btts_gap AND "
        "totals_market_support >= btts_market_support AND "
        "totals_abs_disagreement <= btts_abs_disagreement"
    ),
    "btts": (
        "btts_gap > totals_gap AND "
        "btts_market_support >= totals_market_support AND "
        "btts_abs_disagreement <= totals_abs_disagreement"
    ),
    "otherwise": "NO_PICK",
    "logical_integrity_veto": True,
}

PRIMARY_ENDPOINT = (
    "selection_advantage = "
    "chosen_hit - alternative_hit"
)

CONFIRMATORY_GATE = {
    "checkpoint": CONFIRMATORY_CHECKPOINT,
    "net_selection_advantage_gt": 0.0,
    "one_sided_exact_sign_p_lt": 0.05,
}

EPS = 1e-12


# ============================================================
# GENERIC IO
# ============================================================

def utcnow():
    return datetime.now(
        timezone.utc
    )


def iso(value):
    return aware(
        value
    ).isoformat()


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


def canonical_bytes(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(
            ",",
            ":",
        ),
    ).encode(
        "utf-8"
    )


def sha256_payload(payload):
    return hashlib.sha256(
        canonical_bytes(
            payload
        )
    ).hexdigest()


def read_json(path):
    return json.loads(
        Path(path).read_text(
            encoding="utf-8"
        )
    )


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


def append_jsonl(
    path,
    rows,
):
    rows = list(
        rows
    )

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
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )

            handle.write(
                "\n"
            )


def current_git_commit():
    return subprocess.check_output(
        [
            "git",
            "rev-parse",
            "HEAD",
        ],
        text=True,
    ).strip()


def probability(
    value,
    name,
):
    result = float(
        value
    )

    if not math.isfinite(
        result
    ):
        raise RuntimeError(
            f"non-finite probability {name}"
        )

    if (
        result < -EPS
        or result > 1.0 + EPS
    ):
        raise RuntimeError(
            f"probability outside [0,1] {name}: {result}"
        )

    return result


# ============================================================
# FROZEN DEPENDENCIES
# ============================================================

def load_m16d_freeze():
    freeze = read_json(
        M16D_FREEZE
    )

    if (
        freeze.get(
            "experiment"
        )
        != "m16d_goal_distribution_shadow_v1"
    ):
        raise RuntimeError(
            "wrong M16D freeze experiment"
        )

    text = (
        M16D_FREEZE_SHA
        .read_text(
            encoding="utf-8"
        )
        .strip()
    )

    digest = (
        text.split()[0]
        if text
        else ""
    )

    if (
        len(digest) != 64
        or any(
            char not in "0123456789abcdef"
            for char in digest.lower()
        )
    ):
        raise RuntimeError(
            "invalid M16D freeze SHA256"
        )

    return (
        freeze,
        digest,
    )


def checked_m16d_candidates():
    freeze, digest = (
        load_m16d_freeze()
    )

    rows = read_jsonl(
        M16D_CANDIDATES
    )

    seen = set()

    for row in rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in seen:
            raise RuntimeError(
                f"duplicate M16D candidate {match_id}"
            )

        seen.add(
            match_id
        )

        if (
            row.get(
                "experiment"
            )
            != freeze[
                "experiment"
            ]
        ):
            raise RuntimeError(
                f"wrong M16D candidate experiment {match_id}"
            )

        if (
            row.get(
                "m16d_freeze_sha256"
            )
            != digest
        ):
            raise RuntimeError(
                f"wrong M16D candidate freeze {match_id}"
            )

        created = aware(
            row[
                "candidate_created_at"
            ]
        )

        kickoff = aware(
            row[
                "kickoff"
            ]
        )

        if created >= kickoff:
            raise RuntimeError(
                f"M16D candidate after kickoff {match_id}"
            )

    return (
        rows,
        freeze,
        digest,
    )


def checked_m13_candidates(
    expected_digest,
):
    rows = read_jsonl(
        M13_CANDIDATES
    )

    seen = set()

    for row in rows:
        key = (
            int(
                row[
                    "match_id"
                ]
            ),
            str(
                row[
                    "outcome"
                ]
            ),
        )

        if key in seen:
            raise RuntimeError(
                f"duplicate M13U candidate {key}"
            )

        seen.add(
            key
        )

        if (
            row.get(
                "m13_freeze_sha256"
            )
            != expected_digest
        ):
            raise RuntimeError(
                f"wrong M13U candidate freeze {key}"
            )

    return rows


# ============================================================
# MARKET PROFILE
# ============================================================

def derive_market_profile(
    raw,
):
    t_o15 = probability(
        raw[
            "totals_model_over_15"
        ],
        "totals_model_over_15",
    )

    t_u15 = probability(
        raw[
            "totals_model_under_15"
        ],
        "totals_model_under_15",
    )

    t_o25 = probability(
        raw[
            "totals_model_over_25"
        ],
        "totals_model_over_25",
    )

    t_u25 = probability(
        raw[
            "totals_model_under_25"
        ],
        "totals_model_under_25",
    )

    tm_o15 = probability(
        raw[
            "totals_market_over_15"
        ],
        "totals_market_over_15",
    )

    tm_u15 = probability(
        raw[
            "totals_market_under_15"
        ],
        "totals_market_under_15",
    )

    tm_o25 = probability(
        raw[
            "totals_market_over_25"
        ],
        "totals_market_over_25",
    )

    tm_u25 = probability(
        raw[
            "totals_market_under_25"
        ],
        "totals_market_under_25",
    )

    b_yes = probability(
        raw[
            "btts_model_yes"
        ],
        "btts_model_yes",
    )

    b_no = probability(
        raw[
            "btts_model_no"
        ],
        "btts_model_no",
    )

    bm_yes = probability(
        raw[
            "btts_market_yes"
        ],
        "btts_market_yes",
    )

    bm_no = probability(
        raw[
            "btts_market_no"
        ],
        "btts_market_no",
    )

    if t_o25 == t_u25:
        raise RuntimeError(
            "M16D exact O/U2.5 tie"
        )

    totals_side = (
        "OVER"
        if t_o25 > t_u25
        else "UNDER"
    )

    totals_model_support = (
        t_o25
        if totals_side == "OVER"
        else t_u25
    )

    totals_market_support = (
        tm_o25
        if totals_side == "OVER"
        else tm_u25
    )

    totals_gap = abs(
        t_o25
        - t_u25
    )

    totals_disagreement = (
        totals_model_support
        - totals_market_support
    )

    if b_yes == b_no:
        raise RuntimeError(
            "M17C exact BTTS tie"
        )

    btts_side = (
        "YES"
        if b_yes > b_no
        else "NO"
    )

    btts_model_support = (
        b_yes
        if btts_side == "YES"
        else b_no
    )

    btts_market_support = (
        bm_yes
        if btts_side == "YES"
        else bm_no
    )

    btts_gap = abs(
        b_yes
        - b_no
    )

    btts_disagreement = (
        btts_model_support
        - btts_market_support
    )

    model_logic_violation = max(
        0.0,
        b_yes - t_o15,
        t_u15 - b_no,
    )

    market_logic_violation = max(
        0.0,
        bm_yes - tm_o15,
        tm_u15 - bm_no,
    )

    cross_residual = (
        (
            t_o15
            - b_yes
        )
        -
        (
            tm_o15
            - bm_yes
        )
    )

    return {
        "totals_selected_side": (
            totals_side
        ),
        "totals_model_support": (
            totals_model_support
        ),
        "totals_gap": (
            totals_gap
        ),
        "totals_market_support": (
            totals_market_support
        ),
        "totals_model_market_disagreement": (
            totals_disagreement
        ),
        "totals_abs_disagreement": abs(
            totals_disagreement
        ),

        "btts_selected_side": (
            btts_side
        ),
        "btts_model_support": (
            btts_model_support
        ),
        "btts_gap": (
            btts_gap
        ),
        "btts_market_support": (
            btts_market_support
        ),
        "btts_model_market_disagreement": (
            btts_disagreement
        ),
        "btts_abs_disagreement": abs(
            btts_disagreement
        ),

        "model_logic_violation": (
            model_logic_violation
        ),
        "market_logic_violation": (
            market_logic_violation
        ),
        "cross_market_coherence_residual": (
            cross_residual
        ),
    }


def route_market_profile(
    profile,
):
    if (
        float(
            profile[
                "model_logic_violation"
            ]
        ) > EPS
        or float(
            profile[
                "market_logic_violation"
            ]
        ) > EPS
    ):
        return (
            "NO_PICK",
            "LOGICAL_INTEGRITY_VETO",
        )

    totals_dominates = (
        float(
            profile[
                "totals_gap"
            ]
        )
        > float(
            profile[
                "btts_gap"
            ]
        )
        and float(
            profile[
                "totals_market_support"
            ]
        )
        >= float(
            profile[
                "btts_market_support"
            ]
        )
        and float(
            profile[
                "totals_abs_disagreement"
            ]
        )
        <= float(
            profile[
                "btts_abs_disagreement"
            ]
        )
    )

    btts_dominates = (
        float(
            profile[
                "btts_gap"
            ]
        )
        > float(
            profile[
                "totals_gap"
            ]
        )
        and float(
            profile[
                "btts_market_support"
            ]
        )
        >= float(
            profile[
                "totals_market_support"
            ]
        )
        and float(
            profile[
                "btts_abs_disagreement"
            ]
        )
        <= float(
            profile[
                "totals_abs_disagreement"
            ]
        )
    )

    if (
        totals_dominates
        and btts_dominates
    ):
        raise RuntimeError(
            "impossible double Pareto dominance"
        )

    if totals_dominates:
        return (
            "TOTALS",
            "STRICT_PARETO_TOTALS",
        )

    if btts_dominates:
        return (
            "BTTS",
            "STRICT_PARETO_BTTS",
        )

    return (
        "NO_PICK",
        "AMBIGUOUS",
    )


def profile_from_sources(
    m16d,
    m17c,
    m13_yes,
    m13_no,
):
    match_id = int(
        m17c[
            "match_id"
        ]
    )

    for row in (
        m16d,
        m13_yes,
        m13_no,
    ):
        if int(
            row[
                "match_id"
            ]
        ) != match_id:
            raise RuntimeError(
                f"cross-source match mismatch {match_id}"
            )

    kickoff = aware(
        m17c[
            "kickoff"
        ]
    )

    if aware(
        m16d[
            "kickoff"
        ]
    ) != kickoff:
        raise RuntimeError(
            f"M16D/M17C kickoff mismatch {match_id}"
        )

    if (
        aware(
            m13_yes[
                "kickoff"
            ]
        )
        != kickoff
        or aware(
            m13_no[
                "kickoff"
            ]
        )
        != kickoff
    ):
        raise RuntimeError(
            f"M13U/M17C kickoff mismatch {match_id}"
        )

    if (
        m13_yes[
            "snapshot_id"
        ]
        != m13_no[
            "snapshot_id"
        ]
    ):
        raise RuntimeError(
            f"M13U YES/NO snapshot mismatch {match_id}"
        )

    if (
        m13_yes[
            "scoring_time"
        ]
        != m13_no[
            "scoring_time"
        ]
    ):
        raise RuntimeError(
            f"M13U YES/NO scoring mismatch {match_id}"
        )

    p_yes = float(
        m17c[
            "m13u_probability_yes"
        ]
    )

    p_no = float(
        m17c[
            "m13u_probability_no"
        ]
    )

    if abs(
        float(
            m13_yes[
                "m13u_probability"
            ]
        )
        - p_yes
    ) > EPS:
        raise RuntimeError(
            f"M17C/M13U YES probability mismatch {match_id}"
        )

    if abs(
        float(
            m13_no[
                "m13u_probability"
            ]
        )
        - p_no
    ) > EPS:
        raise RuntimeError(
            f"M17C/M13U NO probability mismatch {match_id}"
        )

    raw = {
        "totals_model_over_15": float(
            m16d[
                "m16d_over_15"
            ]
        ),
        "totals_model_under_15": float(
            m16d[
                "m16d_under_15"
            ]
        ),
        "totals_model_over_25": float(
            m16d[
                "m16d_over_25"
            ]
        ),
        "totals_model_under_25": float(
            m16d[
                "m16d_under_25"
            ]
        ),

        "totals_market_over_15": float(
            m16d[
                "market_over_15"
            ]
        ),
        "totals_market_under_15": float(
            m16d[
                "market_under_15"
            ]
        ),
        "totals_market_over_25": float(
            m16d[
                "market_over_25"
            ]
        ),
        "totals_market_under_25": float(
            m16d[
                "market_under_25"
            ]
        ),

        "btts_model_yes": (
            p_yes
        ),
        "btts_model_no": (
            p_no
        ),

        "btts_market_yes": float(
            m13_yes[
                "market_probability"
            ]
        ),
        "btts_market_no": float(
            m13_no[
                "market_probability"
            ]
        ),
    }

    derived = derive_market_profile(
        raw
    )

    if (
        derived[
            "btts_selected_side"
        ]
        != m17c[
            "selected_side"
        ]
    ):
        raise RuntimeError(
            f"M17C selected side mismatch {match_id}"
        )

    return {
        **raw,
        **derived,
    }


# ============================================================
# M17D FREEZE
# ============================================================

def create_freeze():
    path = (
        ROOT
        / FREEZE
    )

    if path.exists():
        raise RuntimeError(
            "M17D freeze already exists"
        )

    (
        m16d_rows,
        m16d_freeze,
        m16d_digest,
    ) = checked_m16d_candidates()

    (
        m17c_rows,
        m17c_freeze,
        m17c_digest,
    ) = checked_m17c_candidates()

    if not m16d_rows:
        raise RuntimeError(
            "M16D candidate ledger is empty"
        )

    if not m17c_rows:
        raise RuntimeError(
            "M17C candidate ledger is empty"
        )

    m13_digest = (
        m17c_freeze[
            "m13_freeze_sha256"
        ]
    )

    checked_m13_candidates(
        m13_digest
    )

    freeze = {
        "experiment": (
            EXPERIMENT
        ),
        "schema_version": (
            SCHEMA_VERSION
        ),
        "frozen_at": (
            utcnow().isoformat()
        ),
        "source_commit": (
            current_git_commit()
        ),

        "m16d_freeze_sha256": (
            m16d_digest
        ),
        "m16d_source_commit": (
            m16d_freeze[
                "source_commit"
            ]
        ),

        "m17c_freeze_sha256": (
            m17c_digest
        ),
        "m17c_source_commit": (
            m17c_freeze[
                "source_commit"
            ]
        ),

        "m13_freeze_sha256": (
            m13_digest
        ),

        "router_policy": (
            ROUTER_POLICY
        ),

        "primary_endpoint": (
            PRIMARY_ENDPOINT
        ),

        "checkpoints": list(
            CHECKPOINTS
        ),

        "checkpoint_population": (
            "ROUTED_ONLY"
        ),

        "confirmatory_checkpoint": (
            CONFIRMATORY_CHECKPOINT
        ),

        "confirmatory_gate": (
            CONFIRMATORY_GATE
        ),

        "no_historical_backfill": (
            True
        ),
        "auto_promotion": (
            False
        ),
        "product_use": (
            False
        ),
    }

    write_json_atomic(
        path,
        freeze,
    )

    return (
        freeze,
        sha256_payload(
            freeze
        ),
    )


def load_freeze():
    freeze = read_json(
        ROOT
        / FREEZE
    )

    if (
        freeze.get(
            "experiment"
        )
        != EXPERIMENT
    ):
        raise RuntimeError(
            "wrong M17D experiment"
        )

    if tuple(
        freeze.get(
            "checkpoints",
            (),
        )
    ) != CHECKPOINTS:
        raise RuntimeError(
            "wrong M17D checkpoints"
        )

    if (
        freeze.get(
            "checkpoint_population"
        )
        != "ROUTED_ONLY"
    ):
        raise RuntimeError(
            "wrong checkpoint population"
        )

    if (
        freeze.get(
            "router_policy"
        )
        != ROUTER_POLICY
    ):
        raise RuntimeError(
            "wrong M17D router policy"
        )

    if (
        freeze.get(
            "primary_endpoint"
        )
        != PRIMARY_ENDPOINT
    ):
        raise RuntimeError(
            "wrong M17D primary endpoint"
        )

    if (
        freeze.get(
            "confirmatory_gate"
        )
        != CONFIRMATORY_GATE
    ):
        raise RuntimeError(
            "wrong M17D confirmatory gate"
        )

    if freeze.get(
        "auto_promotion"
    ) is not False:
        raise RuntimeError(
            "M17D auto promotion must be false"
        )

    if freeze.get(
        "product_use"
    ) is not False:
        raise RuntimeError(
            "M17D product use must be false"
        )

    return (
        freeze,
        sha256_payload(
            freeze
        ),
    )


# ============================================================
# CANDIDATE INTEGRITY
# ============================================================

RAW_FIELDS = (
    "totals_model_over_15",
    "totals_model_under_15",
    "totals_model_over_25",
    "totals_model_under_25",
    "totals_market_over_15",
    "totals_market_under_15",
    "totals_market_over_25",
    "totals_market_under_25",
    "btts_model_yes",
    "btts_model_no",
    "btts_market_yes",
    "btts_market_no",
)

DERIVED_FLOAT_FIELDS = (
    "totals_model_support",
    "totals_gap",
    "totals_market_support",
    "totals_model_market_disagreement",
    "totals_abs_disagreement",
    "btts_model_support",
    "btts_gap",
    "btts_market_support",
    "btts_model_market_disagreement",
    "btts_abs_disagreement",
    "model_logic_violation",
    "market_logic_violation",
    "cross_market_coherence_residual",
)


def validate_candidate(
    row,
    freeze,
    digest,
):
    match_id = int(
        row[
            "match_id"
        ]
    )

    if (
        row.get(
            "experiment"
        )
        != EXPERIMENT
    ):
        raise RuntimeError(
            f"wrong M17D candidate experiment {match_id}"
        )

    if (
        row.get(
            "m17d_freeze_sha256"
        )
        != digest
    ):
        raise RuntimeError(
            f"wrong M17D candidate freeze {match_id}"
        )

    for key in (
        "m16d_freeze_sha256",
        "m17c_freeze_sha256",
        "m13_freeze_sha256",
    ):
        if (
            row.get(
                key
            )
            != freeze[
                key
            ]
        ):
            raise RuntimeError(
                f"candidate dependency mismatch {key} {match_id}"
            )

    created = aware(
        row[
            "candidate_created_at"
        ]
    )

    frozen_at = aware(
        freeze[
            "frozen_at"
        ]
    )

    kickoff = aware(
        row[
            "kickoff"
        ]
    )

    if created < frozen_at:
        raise RuntimeError(
            f"M17D candidate before freeze {match_id}"
        )

    if created >= kickoff:
        raise RuntimeError(
            f"M17D candidate after kickoff {match_id}"
        )

    raw = {
        key: row[
            key
        ]
        for key in RAW_FIELDS
    }

    expected = derive_market_profile(
        raw
    )

    if (
        row[
            "totals_selected_side"
        ]
        != expected[
            "totals_selected_side"
        ]
    ):
        raise RuntimeError(
            f"totals side mismatch {match_id}"
        )

    if (
        row[
            "btts_selected_side"
        ]
        != expected[
            "btts_selected_side"
        ]
    ):
        raise RuntimeError(
            f"BTTS side mismatch {match_id}"
        )

    for key in DERIVED_FLOAT_FIELDS:
        if abs(
            float(
                row[
                    key
                ]
            )
            - float(
                expected[
                    key
                ]
            )
        ) > EPS:
            raise RuntimeError(
                f"derived profile mismatch {key} {match_id}"
            )

    route, reason = (
        route_market_profile(
            expected
        )
    )

    if (
        row[
            "route"
        ]
        != route
    ):
        raise RuntimeError(
            f"route mismatch {match_id}"
        )

    if (
        row[
            "route_reason"
        ]
        != reason
    ):
        raise RuntimeError(
            f"route reason mismatch {match_id}"
        )


def checked_candidates():
    freeze, digest = (
        load_freeze()
    )

    rows = read_jsonl(
        ROOT
        / CANDIDATES
    )

    seen = set()

    for row in rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in seen:
            raise RuntimeError(
                f"duplicate M17D candidate {match_id}"
            )

        validate_candidate(
            row,
            freeze,
            digest,
        )

        seen.add(
            match_id
        )

    return (
        rows,
        freeze,
        digest,
    )


# ============================================================
# PROSPECTIVE COLLECTION
# ============================================================

def collect_candidates():
    existing, freeze, digest = (
        checked_candidates()
    )

    existing_ids = {
        int(
            row[
                "match_id"
            ]
        )
        for row in existing
    }

    (
        m16d_rows,
        _,
        m16d_digest,
    ) = checked_m16d_candidates()

    (
        m17c_rows,
        m17c_freeze,
        m17c_digest,
    ) = checked_m17c_candidates()

    if (
        m16d_digest
        != freeze[
            "m16d_freeze_sha256"
        ]
    ):
        raise RuntimeError(
            "M16D freeze changed after M17D freeze"
        )

    if (
        m17c_digest
        != freeze[
            "m17c_freeze_sha256"
        ]
    ):
        raise RuntimeError(
            "M17C freeze changed after M17D freeze"
        )

    if (
        m17c_freeze[
            "m13_freeze_sha256"
        ]
        != freeze[
            "m13_freeze_sha256"
        ]
    ):
        raise RuntimeError(
            "M13U dependency changed after M17D freeze"
        )

    m13_rows = checked_m13_candidates(
        freeze[
            "m13_freeze_sha256"
        ]
    )

    m16d_by_match = {
        int(
            row[
                "match_id"
            ]
        ): row
        for row in m16d_rows
    }

    m13_by_key = {
        (
            int(
                row[
                    "match_id"
                ]
            ),
            str(
                row[
                    "outcome"
                ]
            ),
        ): row
        for row in m13_rows
    }

    now = utcnow()

    frozen_at = aware(
        freeze[
            "frozen_at"
        ]
    )

    reasons = Counter()
    new_rows = []

    for m17c in sorted(
        m17c_rows,
        key=lambda row: (
            aware(
                row[
                    "kickoff"
                ]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    ):
        match_id = int(
            m17c[
                "match_id"
            ]
        )

        if match_id in existing_ids:
            reasons[
                "already_candidate"
            ] += 1
            continue

        kickoff = aware(
            m17c[
                "kickoff"
            ]
        )

        if kickoff <= frozen_at:
            reasons[
                "kickoff_not_after_m17d_freeze"
            ] += 1
            continue

        if kickoff <= now:
            reasons[
                "already_started"
            ] += 1
            continue

        m16d = (
            m16d_by_match.get(
                match_id
            )
        )

        if m16d is None:
            reasons[
                "missing_m16d"
            ] += 1
            continue

        m13_yes = (
            m13_by_key.get(
                (
                    match_id,
                    "YES",
                )
            )
        )

        m13_no = (
            m13_by_key.get(
                (
                    match_id,
                    "NO",
                )
            )
        )

        if (
            m13_yes is None
            or m13_no is None
        ):
            reasons[
                "missing_m13_yes_no"
            ] += 1
            continue

        profile = (
            profile_from_sources(
                m16d,
                m17c,
                m13_yes,
                m13_no,
            )
        )

        route, route_reason = (
            route_market_profile(
                profile
            )
        )

        row = {
            "experiment": (
                EXPERIMENT
            ),
            "schema_version": (
                SCHEMA_VERSION
            ),

            "m17d_freeze_sha256": (
                digest
            ),
            "m16d_freeze_sha256": (
                freeze[
                    "m16d_freeze_sha256"
                ]
            ),
            "m17c_freeze_sha256": (
                freeze[
                    "m17c_freeze_sha256"
                ]
            ),
            "m13_freeze_sha256": (
                freeze[
                    "m13_freeze_sha256"
                ]
            ),

            "candidate_created_at": (
                now.isoformat()
            ),

            "match_id": (
                match_id
            ),

            "kickoff": (
                kickoff.isoformat()
            ),

            "m16d_snapshot_id": (
                m16d[
                    "snapshot_id"
                ]
            ),
            "m16d_scoring_time": (
                m16d[
                    "scoring_time"
                ]
            ),

            "m17c_candidate_created_at": (
                m17c[
                    "candidate_created_at"
                ]
            ),

            "m13_snapshot_id": (
                m13_yes[
                    "snapshot_id"
                ]
            ),
            "m13_scoring_time": (
                m13_yes[
                    "scoring_time"
                ]
            ),

            **profile,

            "route": (
                route
            ),
            "route_reason": (
                route_reason
            ),
        }

        validate_candidate(
            row,
            freeze,
            digest,
        )

        new_rows.append(
            row
        )

        existing_ids.add(
            match_id
        )

        reasons[
            f"new_{route.lower()}"
        ] += 1

    append_jsonl(
        ROOT
        / CANDIDATES,
        new_rows,
    )

    total, _, _ = (
        checked_candidates()
    )

    routes = Counter(
        row[
            "route"
        ]
        for row in total
    )

    return {
        "new": len(
            new_rows
        ),
        "total": len(
            total
        ),
        "routes": dict(
            sorted(
                routes.items()
            )
        ),
        "reasons": dict(
            sorted(
                reasons.items()
            )
        ),
    }


# ============================================================
# SETTLEMENT
# ============================================================

def validate_settlement(
    row,
    candidate,
    freeze,
    digest,
):
    match_id = int(
        candidate[
            "match_id"
        ]
    )

    if int(
        row[
            "match_id"
        ]
    ) != match_id:
        raise RuntimeError(
            f"M17D settlement match mismatch {match_id}"
        )

    if (
        row.get(
            "experiment"
        )
        != EXPERIMENT
    ):
        raise RuntimeError(
            f"wrong M17D settlement experiment {match_id}"
        )

    if (
        row.get(
            "m17d_freeze_sha256"
        )
        != digest
    ):
        raise RuntimeError(
            f"wrong M17D settlement freeze {match_id}"
        )

    for key in (
        "m16d_freeze_sha256",
        "m17c_freeze_sha256",
        "m13_freeze_sha256",
    ):
        if (
            row.get(
                key
            )
            != freeze[
                key
            ]
        ):
            raise RuntimeError(
                f"settlement dependency mismatch {key} {match_id}"
            )

    home_goals = row[
        "home_goals"
    ]

    away_goals = row[
        "away_goals"
    ]

    if (
        type(
            home_goals
        )
        is not int
        or home_goals < 0
        or type(
            away_goals
        )
        is not int
        or away_goals < 0
    ):
        raise RuntimeError(
            f"invalid M17D score {match_id}"
        )

    total_goals = (
        home_goals
        + away_goals
    )

    if int(
        row[
            "total_goals"
        ]
    ) != total_goals:
        raise RuntimeError(
            f"M17D total score mismatch {match_id}"
        )

    actual_totals = (
        "OVER"
        if total_goals > 2
        else "UNDER"
    )

    actual_btts = (
        "YES"
        if (
            home_goals > 0
            and away_goals > 0
        )
        else "NO"
    )

    totals_hit = (
        candidate[
            "totals_selected_side"
        ]
        == actual_totals
    )

    btts_hit = (
        candidate[
            "btts_selected_side"
        ]
        == actual_btts
    )

    if bool(
        row[
            "totals_hit"
        ]
    ) != totals_hit:
        raise RuntimeError(
            f"M17D totals hit mismatch {match_id}"
        )

    if bool(
        row[
            "btts_hit"
        ]
    ) != btts_hit:
        raise RuntimeError(
            f"M17D BTTS hit mismatch {match_id}"
        )

    if (
        row[
            "route"
        ]
        != candidate[
            "route"
        ]
    ):
        raise RuntimeError(
            f"M17D settlement route mismatch {match_id}"
        )

    route = candidate[
        "route"
    ]

    if route == "TOTALS":
        chosen = totals_hit
        alternative = btts_hit

    elif route == "BTTS":
        chosen = btts_hit
        alternative = totals_hit

    else:
        chosen = None
        alternative = None

    if route == "NO_PICK":
        if (
            row.get(
                "chosen_hit"
            )
            is not None
            or row.get(
                "alternative_hit"
            )
            is not None
            or row.get(
                "selection_advantage"
            )
            is not None
        ):
            raise RuntimeError(
                f"NO_PICK settlement leakage {match_id}"
            )

    else:
        if bool(
            row[
                "chosen_hit"
            ]
        ) != chosen:
            raise RuntimeError(
                f"chosen hit mismatch {match_id}"
            )

        if bool(
            row[
                "alternative_hit"
            ]
        ) != alternative:
            raise RuntimeError(
                f"alternative hit mismatch {match_id}"
            )

        expected_advantage = (
            int(
                chosen
            )
            - int(
                alternative
            )
        )

        if int(
            row[
                "selection_advantage"
            ]
        ) != expected_advantage:
            raise RuntimeError(
                f"selection advantage mismatch {match_id}"
            )


def checked_settlements(
    candidates=None,
    freeze=None,
    digest=None,
):
    if (
        candidates is None
        or freeze is None
        or digest is None
    ):
        (
            candidates,
            freeze,
            digest,
        ) = checked_candidates()

    candidates_by_match = {
        int(
            row[
                "match_id"
            ]
        ): row
        for row in candidates
    }

    rows = read_jsonl(
        ROOT
        / SETTLEMENTS
    )

    seen = set()

    for row in rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in seen:
            raise RuntimeError(
                f"duplicate M17D settlement {match_id}"
            )

        candidate = (
            candidates_by_match.get(
                match_id
            )
        )

        if candidate is None:
            raise RuntimeError(
                f"orphan M17D settlement {match_id}"
            )

        validate_settlement(
            row,
            candidate,
            freeze,
            digest,
        )

        seen.add(
            match_id
        )

    return rows


def settle_candidates():
    (
        candidates,
        freeze,
        digest,
    ) = checked_candidates()

    existing = (
        checked_settlements(
            candidates,
            freeze,
            digest,
        )
    )

    settled_ids = {
        int(
            row[
                "match_id"
            ]
        )
        for row in existing
    }

    source_rows = read_jsonl(
        M16D_SETTLEMENTS
    )

    source_by_match = {}

    for row in source_rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in source_by_match:
            raise RuntimeError(
                f"duplicate M16D settlement {match_id}"
            )

        if (
            row.get(
                "m16d_freeze_sha256"
            )
            != freeze[
                "m16d_freeze_sha256"
            ]
        ):
            raise RuntimeError(
                f"wrong M16D settlement freeze {match_id}"
            )

        source_by_match[
            match_id
        ] = row

    now = utcnow()
    new_rows = []
    pending = 0

    for candidate in candidates:
        match_id = int(
            candidate[
                "match_id"
            ]
        )

        if match_id in settled_ids:
            continue

        source = (
            source_by_match.get(
                match_id
            )
        )

        if source is None:
            pending += 1
            continue

        if aware(
            source[
                "kickoff"
            ]
        ) != aware(
            candidate[
                "kickoff"
            ]
        ):
            raise RuntimeError(
                f"M16D/M17D settlement kickoff mismatch {match_id}"
            )

        home_goals = int(
            source[
                "home_goals"
            ]
        )

        away_goals = int(
            source[
                "away_goals"
            ]
        )

        total_goals = (
            home_goals
            + away_goals
        )

        if int(
            source[
                "total_goals"
            ]
        ) != total_goals:
            raise RuntimeError(
                f"M16D settlement score mismatch {match_id}"
            )

        actual_totals = (
            "OVER"
            if total_goals > 2
            else "UNDER"
        )

        actual_btts = (
            "YES"
            if (
                home_goals > 0
                and away_goals > 0
            )
            else "NO"
        )

        totals_hit = (
            candidate[
                "totals_selected_side"
            ]
            == actual_totals
        )

        btts_hit = (
            candidate[
                "btts_selected_side"
            ]
            == actual_btts
        )

        route = (
            candidate[
                "route"
            ]
        )

        if route == "TOTALS":
            chosen_hit = (
                totals_hit
            )
            alternative_hit = (
                btts_hit
            )

        elif route == "BTTS":
            chosen_hit = (
                btts_hit
            )
            alternative_hit = (
                totals_hit
            )

        else:
            chosen_hit = None
            alternative_hit = None

        selection_advantage = (
            None
            if chosen_hit is None
            else (
                int(
                    chosen_hit
                )
                - int(
                    alternative_hit
                )
            )
        )

        row = {
            "experiment": (
                EXPERIMENT
            ),
            "schema_version": (
                SCHEMA_VERSION
            ),

            "match_id": (
                match_id
            ),
            "kickoff": (
                candidate[
                    "kickoff"
                ]
            ),

            "route": (
                route
            ),

            "home_goals": (
                home_goals
            ),
            "away_goals": (
                away_goals
            ),
            "total_goals": (
                total_goals
            ),

            "actual_totals_side": (
                actual_totals
            ),
            "actual_btts_side": (
                actual_btts
            ),

            "totals_hit": (
                totals_hit
            ),
            "btts_hit": (
                btts_hit
            ),

            "chosen_hit": (
                chosen_hit
            ),
            "alternative_hit": (
                alternative_hit
            ),

            "selection_advantage": (
                selection_advantage
            ),

            "m17d_freeze_sha256": (
                digest
            ),
            "m16d_freeze_sha256": (
                freeze[
                    "m16d_freeze_sha256"
                ]
            ),
            "m17c_freeze_sha256": (
                freeze[
                    "m17c_freeze_sha256"
                ]
            ),
            "m13_freeze_sha256": (
                freeze[
                    "m13_freeze_sha256"
                ]
            ),

            "settled_at": (
                now.isoformat()
            ),
        }

        validate_settlement(
            row,
            candidate,
            freeze,
            digest,
        )

        new_rows.append(
            row
        )

        settled_ids.add(
            match_id
        )

    append_jsonl(
        ROOT
        / SETTLEMENTS,
        new_rows,
    )

    total = (
        checked_settlements(
            candidates,
            freeze,
            digest,
        )
    )

    return {
        "candidates": len(
            candidates
        ),
        "new": len(
            new_rows
        ),
        "settled": len(
            total
        ),
        "pending": (
            pending
        ),
    }


# ============================================================
# ROUTER EVALUATION
# ============================================================

def exact_sign_test_upper(
    wins,
    losses,
):
    wins = int(
        wins
    )

    losses = int(
        losses
    )

    n = (
        wins
        + losses
    )

    if n <= 0:
        return None

    numerator = sum(
        math.comb(
            n,
            k,
        )
        for k in range(
            wins,
            n + 1,
        )
    )

    return (
        numerator
        / (
            2 ** n
        )
    )


def evaluate_settlements(
    rows,
):
    rows = [
        row
        for row in rows
        if row[
            "route"
        ]
        in (
            "TOTALS",
            "BTTS",
        )
    ]

    n = len(
        rows
    )

    if not n:
        return {
            "n": 0,
            "router_accuracy": None,
            "always_totals_accuracy": None,
            "always_btts_accuracy": None,
            "wins": 0,
            "ties": 0,
            "losses": 0,
            "discordant": 0,
            "router_win_rate_discordant": None,
            "net_selection_advantage": None,
            "one_sided_exact_sign_p": None,
            "totals_routed_n": 0,
            "totals_routed_accuracy": None,
            "btts_routed_n": 0,
            "btts_routed_accuracy": None,
        }

    router_accuracy = sum(
        int(
            bool(
                row[
                    "chosen_hit"
                ]
            )
        )
        for row in rows
    ) / n

    totals_accuracy = sum(
        int(
            bool(
                row[
                    "totals_hit"
                ]
            )
        )
        for row in rows
    ) / n

    btts_accuracy = sum(
        int(
            bool(
                row[
                    "btts_hit"
                ]
            )
        )
        for row in rows
    ) / n

    advantages = [
        int(
            row[
                "selection_advantage"
            ]
        )
        for row in rows
    ]

    wins = sum(
        value > 0
        for value in advantages
    )

    ties = sum(
        value == 0
        for value in advantages
    )

    losses = sum(
        value < 0
        for value in advantages
    )

    discordant = (
        wins
        + losses
    )

    totals_routed = [
        row
        for row in rows
        if row[
            "route"
        ]
        == "TOTALS"
    ]

    btts_routed = [
        row
        for row in rows
        if row[
            "route"
        ]
        == "BTTS"
    ]

    return {
        "n": (
            n
        ),

        "router_accuracy": (
            router_accuracy
        ),

        "always_totals_accuracy": (
            totals_accuracy
        ),

        "always_btts_accuracy": (
            btts_accuracy
        ),

        "wins": (
            wins
        ),
        "ties": (
            ties
        ),
        "losses": (
            losses
        ),
        "discordant": (
            discordant
        ),

        "router_win_rate_discordant": (
            None
            if not discordant
            else wins
            / discordant
        ),

        "net_selection_advantage": (
            sum(
                advantages
            )
            / n
        ),

        "one_sided_exact_sign_p": (
            exact_sign_test_upper(
                wins,
                losses,
            )
        ),

        "totals_routed_n": len(
            totals_routed
        ),

        "totals_routed_accuracy": (
            None
            if not totals_routed
            else sum(
                int(
                    bool(
                        row[
                            "chosen_hit"
                        ]
                    )
                )
                for row in totals_routed
            )
            / len(
                totals_routed
            )
        ),

        "btts_routed_n": len(
            btts_routed
        ),

        "btts_routed_accuracy": (
            None
            if not btts_routed
            else sum(
                int(
                    bool(
                        row[
                            "chosen_hit"
                        ]
                    )
                )
                for row in btts_routed
            )
            / len(
                btts_routed
            )
        ),
    }


def checkpoint_result(
    candidates,
    settlements_by_match,
    checkpoint,
):
    routed = sorted(
        [
            row
            for row in candidates
            if row[
                "route"
            ]
            in (
                "TOTALS",
                "BTTS",
            )
        ],
        key=lambda row: (
            aware(
                row[
                    "candidate_created_at"
                ]
            ),
            aware(
                row[
                    "kickoff"
                ]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    )

    if len(
        routed
    ) < checkpoint:
        return {
            "checkpoint": (
                checkpoint
            ),
            "status": (
                "INSUFFICIENT_CANDIDATES"
            ),
            "routed_candidates": len(
                routed
            ),
            "settled_prefix": 0,
        }

    prefix = (
        routed[
            :checkpoint
        ]
    )

    joined = []

    for candidate in prefix:
        settlement = (
            settlements_by_match.get(
                int(
                    candidate[
                        "match_id"
                    ]
                )
            )
        )

        if settlement is not None:
            joined.append(
                settlement
            )

    if len(
        joined
    ) < checkpoint:
        return {
            "checkpoint": (
                checkpoint
            ),
            "status": (
                "PENDING_SETTLEMENTS"
            ),
            "routed_candidates": (
                checkpoint
            ),
            "settled_prefix": len(
                joined
            ),
        }

    metrics = (
        evaluate_settlements(
            joined
        )
    )

    result = {
        "checkpoint": (
            checkpoint
        ),
        "status": (
            "READY"
        ),
        "routed_candidates": (
            checkpoint
        ),
        "settled_prefix": (
            checkpoint
        ),
        **metrics,
    }

    if (
        checkpoint
        == CONFIRMATORY_CHECKPOINT
    ):
        p_value = (
            metrics[
                "one_sided_exact_sign_p"
            ]
        )

        result[
            "confirmatory_pass"
        ] = (
            metrics[
                "net_selection_advantage"
            ]
            is not None
            and metrics[
                "net_selection_advantage"
            ] > 0.0
            and p_value
            is not None
            and p_value < 0.05
        )

    return result


# ============================================================
# REPORT
# ============================================================

def build_report():
    (
        candidates,
        freeze,
        digest,
    ) = checked_candidates()

    settlements = (
        checked_settlements(
            candidates,
            freeze,
            digest,
        )
    )

    settlements_by_match = {
        int(
            row[
                "match_id"
            ]
        ): row
        for row in settlements
    }

    routes = Counter(
        row[
            "route"
        ]
        for row in candidates
    )

    routed_candidates = [
        row
        for row in candidates
        if row[
            "route"
        ]
        in (
            "TOTALS",
            "BTTS",
        )
    ]

    routed_settlements = [
        settlements_by_match[
            int(
                candidate[
                    "match_id"
                ]
            )
        ]
        for candidate in routed_candidates
        if int(
            candidate[
                "match_id"
            ]
        )
        in settlements_by_match
    ]

    checkpoint_rows = [
        checkpoint_result(
            candidates,
            settlements_by_match,
            checkpoint,
        )
        for checkpoint in CHECKPOINTS
    ]

    final_checkpoint = next(
        row
        for row in checkpoint_rows
        if row[
            "checkpoint"
        ]
        == CONFIRMATORY_CHECKPOINT
    )

    if (
        final_checkpoint[
            "status"
        ]
        != "READY"
    ):
        decision = (
            "EVIDENCE_COLLECTION"
        )

    elif final_checkpoint[
        "confirmatory_pass"
    ]:
        decision = (
            "CONFIRMATORY_PASS"
        )

    else:
        decision = (
            "CONFIRMATORY_FAIL"
        )

    total_candidates = len(
        candidates
    )

    routed_n = len(
        routed_candidates
    )

    return {
        "experiment": (
            EXPERIMENT
        ),
        "schema_version": (
            SCHEMA_VERSION
        ),

        "freeze": {
            "frozen_at": (
                freeze[
                    "frozen_at"
                ]
            ),
            "sha256": (
                digest
            ),
            "source_commit": (
                freeze[
                    "source_commit"
                ]
            ),
            "m16d_freeze_sha256": (
                freeze[
                    "m16d_freeze_sha256"
                ]
            ),
            "m17c_freeze_sha256": (
                freeze[
                    "m17c_freeze_sha256"
                ]
            ),
            "m13_freeze_sha256": (
                freeze[
                    "m13_freeze_sha256"
                ]
            ),
        },

        "counts": {
            "candidates": (
                total_candidates
            ),
            "settlements": len(
                settlements
            ),
            "routed_candidates": (
                routed_n
            ),
            "no_pick_candidates": (
                routes.get(
                    "NO_PICK",
                    0,
                )
            ),
            "routing_coverage": (
                None
                if not total_candidates
                else routed_n
                / total_candidates
            ),
            "no_pick_rate": (
                None
                if not total_candidates
                else routes.get(
                    "NO_PICK",
                    0,
                )
                / total_candidates
            ),
            "routes": dict(
                sorted(
                    routes.items()
                )
            ),
        },

        "all_settled_routed": (
            evaluate_settlements(
                routed_settlements
            )
        ),

        "checkpoints": (
            checkpoint_rows
        ),

        "confirmatory_gate": (
            CONFIRMATORY_GATE
        ),

        "decision": (
            decision
        ),

        "auto_promotion": (
            False
        ),

        "product_use": (
            False
        ),
    }


def fmt(
    value,
    digits=4,
):
    if value is None:
        return "n/a"

    return f"{value:.{digits}f}"


def report_text(
    report,
):
    counts = (
        report[
            "counts"
        ]
    )

    metrics = (
        report[
            "all_settled_routed"
        ]
    )

    lines = []

    lines.append(
        "=" * 96
    )

    lines.append(
        "MAGICSCORE M17D GOAL MARKET ROUTER SHADOW v1"
    )

    lines.append(
        "=" * 96
    )

    lines.append(
        ""
    )

    lines.append(
        "POLICY: strict Pareto TOTALS / BTTS / NO_PICK"
    )

    lines.append(
        "PRIMARY: selection_advantage = chosen_hit - alternative_hit"
    )

    lines.append(
        "PROSPECTIVE ONLY / ROUTED CHECKPOINTS / NO AUTO PROMOTION / NO PRODUCT USE"
    )

    lines.append(
        ""
    )

    lines.append(
        "FREEZE"
    )

    lines.append(
        f"Frozen at: {report['freeze']['frozen_at']}"
    )

    lines.append(
        f"SHA256: {report['freeze']['sha256']}"
    )

    lines.append(
        f"Source commit: {report['freeze']['source_commit']}"
    )

    lines.append(
        f"M16D SHA256: {report['freeze']['m16d_freeze_sha256']}"
    )

    lines.append(
        f"M17C SHA256: {report['freeze']['m17c_freeze_sha256']}"
    )

    lines.append(
        ""
    )

    lines.append(
        "ROUTING COUNTS"
    )

    lines.append(
        f"MarketProfiles: {counts['candidates']}"
    )

    lines.append(
        f"TOTALS: {counts['routes'].get('TOTALS', 0)}"
    )

    lines.append(
        f"BTTS: {counts['routes'].get('BTTS', 0)}"
    )

    lines.append(
        f"NO_PICK: {counts['routes'].get('NO_PICK', 0)}"
    )

    lines.append(
        "Routing coverage: "
        + (
            "n/a"
            if counts[
                "routing_coverage"
            ]
            is None
            else f"{100.0 * counts['routing_coverage']:.2f}%"
        )
    )

    lines.append(
        "NO_PICK rate: "
        + (
            "n/a"
            if counts[
                "no_pick_rate"
            ]
            is None
            else f"{100.0 * counts['no_pick_rate']:.2f}%"
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "ALL SETTLED ROUTED — DESCRIPTIVE"
    )

    lines.append(
        f"N={metrics['n']}"
    )

    lines.append(
        "Router ACC: "
        + fmt(
            metrics[
                "router_accuracy"
            ]
        )
    )

    lines.append(
        "Always-Totals ACC: "
        + fmt(
            metrics[
                "always_totals_accuracy"
            ]
        )
    )

    lines.append(
        "Always-BTTS ACC: "
        + fmt(
            metrics[
                "always_btts_accuracy"
            ]
        )
    )

    lines.append(
        "Router vs alternative W/T/L: "
        f"{metrics['wins']}/"
        f"{metrics['ties']}/"
        f"{metrics['losses']}"
    )

    lines.append(
        "Net selection advantage: "
        + fmt(
            metrics[
                "net_selection_advantage"
            ],
            6,
        )
    )

    lines.append(
        "Discordant router win rate: "
        + fmt(
            metrics[
                "router_win_rate_discordant"
            ]
        )
    )

    lines.append(
        "One-sided exact sign p: "
        + fmt(
            metrics[
                "one_sided_exact_sign_p"
            ],
            6,
        )
    )

    lines.append(
        "TOTALS routed: "
        f"N={metrics['totals_routed_n']} "
        "ACC="
        + fmt(
            metrics[
                "totals_routed_accuracy"
            ]
        )
    )

    lines.append(
        "BTTS routed: "
        f"N={metrics['btts_routed_n']} "
        "ACC="
        + fmt(
            metrics[
                "btts_routed_accuracy"
            ]
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "ROUTED CHECKPOINTS"
    )

    for checkpoint in report[
        "checkpoints"
    ]:
        line = (
            f"N={checkpoint['checkpoint']}: "
            f"{checkpoint['status']} "
            f"settled={checkpoint['settled_prefix']}/"
            f"{checkpoint['routed_candidates']}"
        )

        if (
            checkpoint[
                "status"
            ]
            == "READY"
        ):
            line += (
                " ROUTER_ACC="
                + fmt(
                    checkpoint[
                        "router_accuracy"
                    ]
                )
                + " W/T/L="
                + (
                    f"{checkpoint['wins']}/"
                    f"{checkpoint['ties']}/"
                    f"{checkpoint['losses']}"
                )
                + " ADV="
                + fmt(
                    checkpoint[
                        "net_selection_advantage"
                    ],
                    6,
                )
                + " P="
                + fmt(
                    checkpoint[
                        "one_sided_exact_sign_p"
                    ],
                    6,
                )
            )

            if (
                checkpoint[
                    "checkpoint"
                ]
                == CONFIRMATORY_CHECKPOINT
            ):
                line += (
                    " CONFIRMATORY_PASS="
                    + str(
                        checkpoint[
                            "confirmatory_pass"
                        ]
                    )
                )

        lines.append(
            line
        )

    lines.append(
        ""
    )

    lines.append(
        "FROZEN CONFIRMATORY CONTRACT"
    )

    lines.append(
        "Final checkpoint: N=500 ROUTED decisions"
    )

    lines.append(
        "Gate 1: net selection advantage > 0"
    )

    lines.append(
        "Gate 2: one-sided exact sign-test p < 0.05"
    )

    lines.append(
        ""
    )

    lines.append(
        f"DECISION: {report['decision']}"
    )

    lines.append(
        "No automatic product routing or promotion."
    )

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


def write_report():
    report = (
        build_report()
    )

    write_json_atomic(
        ROOT
        / REPORT_JSON,
        report,
    )

    text = report_text(
        report
    )

    path = (
        ROOT
        / REPORT_TXT
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        text,
        encoding="utf-8",
    )

    return (
        report,
        text,
    )
