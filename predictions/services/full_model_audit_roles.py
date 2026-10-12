from __future__ import annotations

import hashlib
import json

from collections import Counter
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_integrity import (
    build_integrity_inventory,
)


SCHEMA_VERSION = (
    "magicscore_full_model_audit_v1_4_roles"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_V1_4"
)

PASS_NAME = (
    "PASS_A_UNIT_ROLE_AND_DUPLICATE_HARDENING"
)

OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1_4/"
    "pass_a_roles"
)


# ============================================================
# UNIT ROLES
# ============================================================

PREDICTOR_BASELINE = "PREDICTOR_BASELINE"
PREDICTOR_BENCHMARK = "PREDICTOR_BENCHMARK"
STANDARD_PREDICTOR = "STANDARD_PREDICTOR"
MULTI_TARGET_PREDICTOR = "MULTI_TARGET_PREDICTOR"

SELECTION_POLICY = "SELECTION_POLICY"
PORTFOLIO_POLICY = "PORTFOLIO_POLICY"

ROUTER = "ROUTER"
RISK_SIGNAL = "RISK_SIGNAL"
RISK_TRANSFORMER = "RISK_TRANSFORMER"

META_MODEL = "META_MODEL"
MODEL_SUITE_REPORT = "MODEL_SUITE_REPORT"

EVIDENCE_DATASET = "EVIDENCE_DATASET"
DATA_AUDIT = "DATA_AUDIT"

ALIAS_ONLY = "ALIAS_ONLY"
NEEDS_ROLE_CLASSIFICATION = "NEEDS_ROLE_CLASSIFICATION"


# ============================================================
# DUPLICATE CONTRACT
# ============================================================

ALIAS_MAP = {
    "M10R_MARKET_RESIDUAL_SHADOW_V1":
        "MARKET_RESIDUAL_M10_V1",

    "M12_DAILY_RELIABILITY_PROSPECTIVE_SHADOW_V1":
        "DAILY_SELECTOR_M12_V1",

    "M13U_BTTS_SHADOW_V1":
        "BTTS_M13_V1",

    "M14_25_SHADOW":
        "TOTALS_M14_V1",

    "M15_DOUBLE_CHANCE_SHADOW":
        "DOUBLE_CHANCE_M15_V1",
}


# ============================================================
# EXPLICIT ROLE CONTRACT
#
# Current units are explicitly classified.
# Future unknown units remain visible as NEEDS_ROLE_CLASSIFICATION
# rather than inheriting a potentially wrong generic endpoint.
# ============================================================

ROLE_MEMBERS = {
    PREDICTOR_BASELINE: {
        "V091",
    },

    PREDICTOR_BENCHMARK: {
        "V092",
    },

    EVIDENCE_DATASET: {
        "CANDIDATE_OUTCOME_V1",
        "CANDIDATE_OUTCOME_V2",
    },

    DATA_AUDIT: {
        "ODDS_MICROSTRUCTURE_V1",
        "ODDS_MICROSTRUCTURE_V2",
    },

    SELECTION_POLICY: {
        "DAILY_SELECTOR_M12_V1",
        "MSX060",
        "MSX065",
        "MSX6570",
        "MSX6570D",
        "TELEGRAM_SELECTOR_ARENA_V1",
    },

    PORTFOLIO_POLICY: {
        "CROSS_MARKET_PORTFOLIO_V1",
        "CROSS_MARKET_PORTFOLIO_V2",
    },

    ROUTER: {
        "M16_GOAL_MARKET_ROUTER_V1",
        "M17D",
        "PREDICTABILITY_SHADOW_ROUTER_V0",
        "PREDICTABILITY_SHADOW_ROUTER_V01",
        "REGIME_ROUTER_M11",
    },

    RISK_SIGNAL: {
        "ERROR_GATE_M9",
        "M16G",
        "M16L",
        "M17C",
    },

    RISK_TRANSFORMER: {
        "DRAW_SHIELD_M16_V1",
        "DRAW_SHIELD_M16B_V1",
    },

    MULTI_TARGET_PREDICTOR: {
        "M16D",
    },

    META_MODEL: {
        "META_CONTROLLER_M17_V1",
        "META_CONTROLLER_M17_V2",
    },

    MODEL_SUITE_REPORT: {
        "FP4A_V2",
    },

    STANDARD_PREDICTOR: {
        "ASIAN_HANDICAP_M18",
        "BTTS_M13_V1",
        "CANDIDATE_SCORER_M7_V1",
        "COHERENT_TOTALS_M16",
        "COHERENT_TOTALS_M16_COMPACT",
        "COHERENT_TOTALS_M16_RICH",
        "COHERENT_TOTALS_M16_XG",
        "DOUBLE_CHANCE_M15_V1",
        "GOAL_DISTRIBUTION_M16F",
        "GOAL_SPLIT_M16E",
        "M0",
        "M1",
        "M2",
        "M2B",
        "M3",
        "M3B",
        "M4",
        "M5",
        "M6",
        "M8",
        "MARKET_RESIDUAL_M10_V1",
        "TEAM_TOTALS_M19",
        "TOTALS_M14_V1",
    },
}


# ============================================================
# PERFORMANCE SEMANTICS
# ============================================================

ROLE_CONTRACTS = {
    PREDICTOR_BASELINE: {
        "performance_semantics":
            "ACCURACY_CALIBRATION_SELECTIVITY",

        "typed_adapter_family":
            "BASELINE_PREDICTOR",

        "predictive_performance_applicable":
            True,
    },

    PREDICTOR_BENCHMARK: {
        "performance_semantics":
            "ACCURACY_CALIBRATION",

        "typed_adapter_family":
            "BENCHMARK_PREDICTOR",

        "predictive_performance_applicable":
            True,
    },

    STANDARD_PREDICTOR: {
        "performance_semantics":
            "PREDICTIVE_PERFORMANCE",

        "typed_adapter_family":
            "MODEL_PREDICTOR",

        "predictive_performance_applicable":
            True,
    },

    MULTI_TARGET_PREDICTOR: {
        "performance_semantics":
            "MULTI_TARGET_PROBABILITY_QUALITY",

        "typed_adapter_family":
            "MULTI_TARGET_PROBABILITY",

        "predictive_performance_applicable":
            True,
    },

    SELECTION_POLICY: {
        "performance_semantics":
            "SELECTION_ACCURACY_ODDS_ROI",

        "typed_adapter_family":
            "SELECTION_POLICY",

        "predictive_performance_applicable":
            True,
    },

    PORTFOLIO_POLICY: {
        "performance_semantics":
            "CROSS_MARKET_SELECTION_PERFORMANCE",

        "typed_adapter_family":
            "PORTFOLIO_SELECTION",

        "predictive_performance_applicable":
            True,
    },

    ROUTER: {
        "performance_semantics":
            "ROUTING_ADVANTAGE_AND_COVERAGE",

        "typed_adapter_family":
            "ROUTING_ADVANTAGE",

        "predictive_performance_applicable":
            True,
    },

    RISK_SIGNAL: {
        "performance_semantics":
            "RISK_STRATIFICATION_NOT_RAW_ACCURACY",

        "typed_adapter_family":
            "RISK_STRATIFICATION",

        "predictive_performance_applicable":
            True,
    },

    RISK_TRANSFORMER: {
        "performance_semantics":
            "COMPARATIVE_RISK_RESCUE",

        "typed_adapter_family":
            "RISK_TRANSFORMER",

        "predictive_performance_applicable":
            True,
    },

    META_MODEL: {
        "performance_semantics":
            "META_MODEL_REPLACEMENT_AND_ABSTENTION",

        "typed_adapter_family":
            "META_MODEL_REPORT",

        "predictive_performance_applicable":
            True,
    },

    MODEL_SUITE_REPORT: {
        "performance_semantics":
            "MULTI_MODEL_RESEARCH_COMPARISON",

        "typed_adapter_family":
            "MODEL_SUITE_REPORT",

        "predictive_performance_applicable":
            True,
    },

    EVIDENCE_DATASET: {
        "performance_semantics":
            "DATASET_CHARACTERIZATION",

        "typed_adapter_family":
            "EVIDENCE_DATASET",

        "predictive_performance_applicable":
            False,
    },

    DATA_AUDIT: {
        "performance_semantics":
            "NON_PREDICTIVE_DATA_AUDIT",

        "typed_adapter_family":
            "NON_PERFORMANCE",

        "predictive_performance_applicable":
            False,
    },

    ALIAS_ONLY: {
        "performance_semantics":
            "NONE",

        "typed_adapter_family":
            "NONE",

        "predictive_performance_applicable":
            False,
    },

    NEEDS_ROLE_CLASSIFICATION: {
        "performance_semantics":
            "UNRESOLVED",

        "typed_adapter_family":
            "NONE",

        "predictive_performance_applicable":
            False,
    },
}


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


def explicit_role_index() -> dict[str, str]:
    result = {}

    for role, members in (
        ROLE_MEMBERS.items()
    ):

        for identifier in members:

            if identifier in result:
                raise RuntimeError(
                    "Duplicate role assignment: "
                    f"{identifier}"
                )

            result[
                identifier
            ] = role

    return result


def build_role_audit() -> dict:
    source = (
        build_integrity_inventory()
    )

    units = source[
        "final_analysis_units"
    ]

    source_ids = {
        row[
            "analysis_unit_id"
        ]
        for row in units
    }

    role_index = (
        explicit_role_index()
    )

    # --------------------------------------------------------
    # Alias invariants.
    # --------------------------------------------------------

    for alias, target in (
        ALIAS_MAP.items()
    ):

        if alias not in source_ids:
            raise RuntimeError(
                f"Alias missing from v1.3: {alias}"
            )

        if target not in source_ids:
            raise RuntimeError(
                f"Alias target missing from v1.3: {target}"
            )

        if alias == target:
            raise RuntimeError(
                f"Self alias: {alias}"
            )

    # --------------------------------------------------------
    # Role rows.
    # --------------------------------------------------------

    rows = []

    for unit in units:

        identifier = unit[
            "analysis_unit_id"
        ]

        if identifier in ALIAS_MAP:

            role = (
                ALIAS_ONLY
            )

            target = (
                ALIAS_MAP[
                    identifier
                ]
            )

        else:

            role = role_index.get(
                identifier,
                NEEDS_ROLE_CLASSIFICATION,
            )

            target = (
                identifier
            )

        contract = ROLE_CONTRACTS[
            role
        ]

        rows.append({
            **unit,

            "unit_role":
                role,

            "role_target":
                target,

            "performance_semantics":
                contract[
                    "performance_semantics"
                ],

            "typed_adapter_family":
                contract[
                    "typed_adapter_family"
                ],

            "predictive_performance_applicable":
                contract[
                    "predictive_performance_applicable"
                ],
        })

    # --------------------------------------------------------
    # Hardened independent unit set.
    # --------------------------------------------------------

    hardened = [
        row
        for row in rows
        if row[
            "unit_role"
        ]
        != ALIAS_ONLY
    ]

    unresolved = [
        row
        for row in rows
        if row[
            "unit_role"
        ]
        == NEEDS_ROLE_CLASSIFICATION
    ]

    role_counts = Counter(
        row[
            "unit_role"
        ]
        for row in rows
    )

    hardened_role_counts = Counter(
        row[
            "unit_role"
        ]
        for row in hardened
    )

    adapter_counts = Counter(
        row[
            "typed_adapter_family"
        ]
        for row in hardened
    )

    predictive_units = [
        row
        for row in hardened
        if row[
            "predictive_performance_applicable"
        ]
    ]

    non_predictive_units = [
        row
        for row in hardened
        if not row[
            "predictive_performance_applicable"
        ]
    ]

    # --------------------------------------------------------
    # Strong current-contract invariants.
    # --------------------------------------------------------

    if len(
        units
    ) != 57:
        raise RuntimeError(
            "Unexpected v1.3 unit count: "
            f"{len(units)}"
        )

    if len(
        ALIAS_MAP
    ) != 5:
        raise RuntimeError(
            "Unexpected v1.4 alias count"
        )

    if len(
        hardened
    ) != 52:
        raise RuntimeError(
            "Unexpected hardened unit count: "
            f"{len(hardened)}"
        )

    hardened_ids = {
        row[
            "analysis_unit_id"
        ]
        for row in hardened
    }

    for alias, target in (
        ALIAS_MAP.items()
    ):

        if alias in hardened_ids:
            raise RuntimeError(
                f"Alias leaked into hardened set: {alias}"
            )

        if target not in hardened_ids:
            raise RuntimeError(
                f"Alias target absent: {target}"
            )

    # --------------------------------------------------------
    # Provenance.
    # --------------------------------------------------------

    official_source = (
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

        "source_contract": {
            "official_v1_3_path":
                str(
                    official_source.relative_to(
                        repo_root()
                    )
                ),

            "official_v1_3_sha256":
                (
                    sha256_file(
                        official_source
                    )
                    if official_source.exists()
                    else None
                ),

            "live_v1_3_integrity_sha256":
                source[
                    "integrity_sha256"
                ],
        },

        "duplicate_contract": {
            "aliases":
                ALIAS_MAP,

            "identity_semantics":
                (
                    "alias identity is retained for provenance "
                    "but excluded from independent analysis units"
                ),
        },

        "role_contract": {
            "unknown_future_behavior":
                "NEEDS_ROLE_CLASSIFICATION",

            "default_predictor_role":
                False,

            "raw_accuracy_for_risk_signals":
                False,

            "cross_market_pooling":
                False,

            "predictive_performance_required_for_data_audit":
                False,

            "predictive_performance_required_for_evidence_dataset":
                False,
        },

        "summary": {
            "v1_3_analysis_units":
                len(
                    units
                ),

            "duplicate_aliases":
                len(
                    ALIAS_MAP
                ),

            "hardened_analysis_units":
                len(
                    hardened
                ),

            "predictive_performance_units":
                len(
                    predictive_units
                ),

            "non_predictive_units":
                len(
                    non_predictive_units
                ),

            "role_classification_backlog":
                len(
                    unresolved
                ),

            "role_counts_all":
                dict(
                    sorted(
                        role_counts.items()
                    )
                ),

            "role_counts_hardened":
                dict(
                    sorted(
                        hardened_role_counts.items()
                    )
                ),

            "typed_adapter_family_counts":
                dict(
                    sorted(
                        adapter_counts.items()
                    )
                ),
        },

        "role_catalog":
            rows,

        "hardened_analysis_units":
            hardened,

        "predictive_performance_units": [
            row[
                "analysis_unit_id"
            ]
            for row in predictive_units
        ],

        "non_predictive_units": [
            row[
                "analysis_unit_id"
            ]
            for row in non_predictive_units
        ],

        "role_classification_backlog": [
            row[
                "analysis_unit_id"
            ]
            for row in unresolved
        ],

        "scientific_guard": {
            "outcome_payload_read":
                False,

            "settlement_payload_read":
                False,

            "performance_recalculated":
                False,

            "thresholds_fitted":
                False,

            "scientific_status_changed":
                False,

            "evidence_registry_changed":
                False,

            "product_policy_changed":
                False,
        },
    }

    unsigned = dict(
        payload
    )

    payload[
        "role_contract_sha256"
    ] = sha256_payload(
        unsigned
    )

    return payload


def text_report(
    payload,
) -> str:
    summary = payload[
        "summary"
    ]

    lines = [
        "=" * 158,
        "MAGICSCORE FULL MODEL AUDIT v1.4",
        "UNIT ROLE & DUPLICATE HARDENING",
        "=" * 158,
        (
            "OUTCOME-BLIND / ROLE-AWARE / "
            "DUPLICATE-SAFE / PASS-B.2 INPUT CONTRACT"
        ),
        "",
        (
            "Role contract SHA256: "
            + payload[
                "role_contract_sha256"
            ]
        ),
        (
            "v1.3 analysis units: "
            f"{summary['v1_3_analysis_units']}"
        ),
        (
            "Duplicate aliases: "
            f"{summary['duplicate_aliases']}"
        ),
        (
            "Hardened analysis units: "
            f"{summary['hardened_analysis_units']}"
        ),
        (
            "Predictive-performance units: "
            f"{summary['predictive_performance_units']}"
        ),
        (
            "Non-predictive units: "
            f"{summary['non_predictive_units']}"
        ),
        (
            "Role backlog: "
            f"{summary['role_classification_backlog']}"
        ),
        "",
        "HARDENED UNIT ROLE MATRIX",
        "-" * 158,
        (
            "UNIT                                             "
            "ROLE                              "
            "ADAPTER FAMILY                    "
            "PERFORMANCE SEMANTICS"
        ),
    ]

    for row in payload[
        "hardened_analysis_units"
    ]:

        lines.append(
            f"{row['analysis_unit_id']:<49}"
            f"{row['unit_role']:<34}"
            f"{row['typed_adapter_family']:<34}"
            f"{row['performance_semantics']}"
        )

    lines.extend([
        "",
        "ALIASES EXCLUDED FROM INDEPENDENT PERFORMANCE COUNT",
        "-" * 158,
    ])

    for alias, target in (
        payload[
            "duplicate_contract"
        ][
            "aliases"
        ].items()
    ):

        lines.append(
            f"{alias:<56} -> {target}"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 158,
        "NO outcomes read.",
        "NO settlements read.",
        "NO performance metrics recalculated.",
        "NO thresholds fitted.",
        "NO scientific status changed.",
        "NO Evidence Registry changed.",
        "NO product policy changed.",
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


def write_role_report(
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
        / "unit_roles.json"
    )

    text_path = (
        root
        / "unit_roles.txt"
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

    return (
        json_path,
        text_path,
    )
