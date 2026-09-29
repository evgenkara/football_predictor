from __future__ import annotations

import hashlib
import json

from collections import Counter
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit import (
    build_inventory,
)


SCHEMA_VERSION = (
    "magicscore_full_model_audit_v1_2_resolution"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_V1_2"
)

PASS_NAME = (
    "PASS_A_ENTITY_RESOLUTION"
)


OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1_2/"
    "pass_a_resolution"
)


# ============================================================
# RESOLUTION CLASSES
# ============================================================

PRIMARY_REGISTERED_EXPERIMENT = (
    "PRIMARY_REGISTERED_EXPERIMENT"
)

ARTIFACT_EXPERIMENT = (
    "ARTIFACT_EXPERIMENT"
)

SOURCE_RESEARCH_UNIT = (
    "SOURCE_RESEARCH_UNIT"
)

EXPRESS_POLICY = (
    "EXPRESS_POLICY"
)

ALIAS_OF = (
    "ALIAS_OF"
)

MODEL_REFERENCE = (
    "MODEL_REFERENCE"
)

AUXILIARY_RESEARCH_UNIT = (
    "AUXILIARY_RESEARCH_UNIT"
)

NEEDS_MANUAL_RESOLUTION = (
    "NEEDS_MANUAL_RESOLUTION"
)


# ============================================================
# HIGH-CONFIDENCE SEMANTIC TOKENS
# ============================================================

AUXILIARY_TOKENS = (
    "AUDIT",
    "OBSERVATION",
)

ARTIFACT_AUXILIARY_IDS = {
    "CANDIDATE_OUTCOME_V2_BACKTEST",
    "MODEL_ARENA_V1",
    "TELEGRAM_SELECTOR_OBSERVATION_V1",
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


def entity_counts(
    row,
) -> dict:
    return {
        "artifacts":
            len(
                row[
                    "artifact_dirs"
                ]
            ),

        "sources":
            len(
                row[
                    "source_files"
                ]
            ),

        "commands":
            len(
                row[
                    "command_files"
                ]
            ),

        "references":
            len(
                row[
                    "reference_files"
                ]
            ),
    }


def has_auxiliary_token(
    canonical_id,
) -> bool:
    return any(
        token in canonical_id
        for token in AUXILIARY_TOKENS
    )


def is_pure_model_reference(
    row,
) -> bool:
    if row[
        "registered"
    ]:
        return False

    family = row[
        "family_id"
    ]

    if family is None:
        return False

    if (
        row[
            "canonical_id"
        ]
        != family
    ):
        return False

    counts = entity_counts(
        row
    )

    return (
        counts[
            "artifacts"
        ]
        == 0
        and counts[
            "sources"
        ]
        == 0
        and counts[
            "commands"
        ]
        == 0
        and counts[
            "references"
        ]
        > 0
    )


def is_registered_shadow_alias(
    row,
    registered_ids,
) -> bool:
    if row[
        "registered"
    ]:
        return False

    family = row[
        "family_id"
    ]

    if family not in registered_ids:
        return False

    return (
        "SHADOW"
        in row[
            "canonical_id"
        ]
    )


def is_auxiliary(
    row,
    registered_ids,
) -> bool:
    canonical_id = row[
        "canonical_id"
    ]

    if (
        canonical_id
        in ARTIFACT_AUXILIARY_IDS
    ):
        return True

    if has_auxiliary_token(
        canonical_id
    ):
        return True

    return False


# ============================================================
# ENTITY RESOLUTION
# ============================================================

def resolve_entity(
    row,
    *,
    registered_ids,
) -> dict:
    canonical_id = row[
        "canonical_id"
    ]

    resolution_class = None

    resolution_target = None

    pass_b_eligible = False

    reason = None


    # --------------------------------------------------------
    # 1. Registered experiment is authoritative primary unit.
    # --------------------------------------------------------

    if row[
        "registered"
    ]:

        resolution_class = (
            PRIMARY_REGISTERED_EXPERIMENT
        )

        resolution_target = (
            canonical_id
        )

        pass_b_eligible = True

        reason = (
            "Evidence Registry is the highest-authority "
            "experiment identity."
        )


    # --------------------------------------------------------
    # 2. Auxiliary research/audit/observation units.
    #
    # This precedes alias detection so something like
    # M16G_CROSS_MODEL_AUDIT does not become a model alias.
    # --------------------------------------------------------

    elif is_auxiliary(
        row,
        registered_ids,
    ):

        resolution_class = (
            AUXILIARY_RESEARCH_UNIT
        )

        resolution_target = (
            row[
                "family_id"
            ]
            if row[
                "family_id"
            ]
            in registered_ids
            else None
        )

        pass_b_eligible = False

        reason = (
            "Audit/observation/backtest/container unit; "
            "kept for provenance but excluded from model "
            "performance counting."
        )


    # --------------------------------------------------------
    # 3. Registered shadow implementation aliases.
    # --------------------------------------------------------

    elif is_registered_shadow_alias(
        row,
        registered_ids,
    ):

        resolution_class = (
            ALIAS_OF
        )

        resolution_target = (
            row[
                "family_id"
            ]
        )

        pass_b_eligible = False

        reason = (
            "Source shadow identity belongs to an already "
            "registered frozen experiment."
        )


    # --------------------------------------------------------
    # 4. Pure family/model references.
    # --------------------------------------------------------

    elif is_pure_model_reference(
        row
    ):

        resolution_class = (
            MODEL_REFERENCE
        )

        resolution_target = None

        pass_b_eligible = False

        reason = (
            "Family/model identifier has references but "
            "no primary source, command, or artifact unit."
        )


    # --------------------------------------------------------
    # 5. Express policy.
    # --------------------------------------------------------

    elif (
        row[
            "enrollment_class"
        ]
        == "EXPRESS_POLICY"
    ):

        resolution_class = (
            EXPRESS_POLICY
        )

        resolution_target = (
            canonical_id
        )

        pass_b_eligible = True

        reason = (
            "First-class express selection policy."
        )


    # --------------------------------------------------------
    # 6. Artifact-backed experiment.
    # --------------------------------------------------------

    elif (
        row[
            "enrollment_class"
        ]
        == "ARTIFACT_BACKED"
    ):

        resolution_class = (
            ARTIFACT_EXPERIMENT
        )

        resolution_target = (
            canonical_id
        )

        pass_b_eligible = True

        reason = (
            "Independent artifact-backed experiment unit."
        )


    # --------------------------------------------------------
    # 7. Source research unit.
    # --------------------------------------------------------

    elif (
        row[
            "enrollment_class"
        ]
        == "SOURCE_ONLY"
        and row[
            "source_files"
        ]
    ):

        resolution_class = (
            SOURCE_RESEARCH_UNIT
        )

        resolution_target = (
            canonical_id
        )

        pass_b_eligible = True

        reason = (
            "Primary research implementation exists but "
            "no stronger registered/artifact identity was "
            "resolved."
        )


    # --------------------------------------------------------
    # 8. Unknown.
    # --------------------------------------------------------

    else:

        resolution_class = (
            NEEDS_MANUAL_RESOLUTION
        )

        resolution_target = None

        pass_b_eligible = False

        reason = (
            "Entity does not match a high-confidence "
            "automatic resolution rule."
        )


    return {
        **row,

        "resolution_class":
            resolution_class,

        "resolution_target":
            resolution_target,

        "pass_b_eligible":
            pass_b_eligible,

        "resolution_reason":
            reason,
    }


def build_resolution_inventory() -> dict:
    source = build_inventory()

    catalog = source[
        "canonical_catalog"
    ]

    registered_ids = {
        row[
            "canonical_id"
        ]
        for row in catalog
        if row[
            "registered"
        ]
    }

    resolved = [
        resolve_entity(
            row,
            registered_ids=(
                registered_ids
            ),
        )
        for row in catalog
    ]


    # ========================================================
    # SUMMARY
    # ========================================================

    class_counts = Counter(
        row[
            "resolution_class"
        ]
        for row in resolved
    )

    pass_b_units = [
        row
        for row in resolved
        if row[
            "pass_b_eligible"
        ]
    ]

    excluded = [
        row
        for row in resolved
        if not row[
            "pass_b_eligible"
        ]
    ]

    unresolved = [
        row
        for row in resolved
        if row[
            "resolution_class"
        ]
        == NEEDS_MANUAL_RESOLUTION
    ]

    aliases = [
        row
        for row in resolved
        if row[
            "resolution_class"
        ]
        == ALIAS_OF
    ]

    references = [
        row
        for row in resolved
        if row[
            "resolution_class"
        ]
        == MODEL_REFERENCE
    ]

    auxiliaries = [
        row
        for row in resolved
        if row[
            "resolution_class"
        ]
        == AUXILIARY_RESEARCH_UNIT
    ]


    # ========================================================
    # INVARIANTS
    # ========================================================

    alias_targets = {
        row[
            "resolution_target"
        ]
        for row in aliases
    }

    unknown_alias_targets = (
        alias_targets
        - registered_ids
    )

    if unknown_alias_targets:
        raise RuntimeError(
            "Alias targets are not registered: "
            f"{sorted(unknown_alias_targets)}"
        )

    if len(
        resolved
    ) != len(
        catalog
    ):
        raise RuntimeError(
            "Resolution row count differs from canonical catalog"
        )

    canonical_ids = [
        row[
            "canonical_id"
        ]
        for row in resolved
    ]

    if len(
        canonical_ids
    ) != len(
        set(
            canonical_ids
        )
    ):
        raise RuntimeError(
            "Duplicate canonical IDs in resolution layer"
        )


    # ========================================================
    # PASS B ANALYSIS UNITS
    # ========================================================

    analysis_units = [
        {
            "analysis_unit_id":
                row[
                    "resolution_target"
                ]
                or row[
                    "canonical_id"
                ],

            "canonical_id":
                row[
                    "canonical_id"
                ],

            "family_id":
                row[
                    "family_id"
                ],

            "resolution_class":
                row[
                    "resolution_class"
                ],

            "scientific_status":
                row[
                    "scientific_status"
                ],

            "registered":
                row[
                    "registered"
                ],

            "artifact_dirs":
                row[
                    "artifact_dirs"
                ],

            "source_files":
                row[
                    "source_files"
                ],

            "command_files":
                row[
                    "command_files"
                ],
        }
        for row in pass_b_units
    ]


    # ========================================================
    # PROVENANCE
    # ========================================================

    source_catalog_path = (
        repo_root()
        / "artifacts/audits/"
        "full_model_audit_v1_1/"
        "pass_a/"
        "canonical_catalog.json"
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

        "source_catalog": {
            "schema_version":
                source[
                    "schema_version"
                ],

            "audit_version":
                source[
                    "audit_version"
                ],

            "generated_from_live_inventory":
                True,

            "official_v1_1_catalog_path":
                str(
                    source_catalog_path.relative_to(
                        repo_root()
                    )
                ),

            "official_v1_1_catalog_sha256":
                (
                    sha256_file(
                        source_catalog_path
                    )
                    if source_catalog_path.exists()
                    else None
                ),
        },

        "resolution_contract": {
            "priority": [
                PRIMARY_REGISTERED_EXPERIMENT,
                AUXILIARY_RESEARCH_UNIT,
                ALIAS_OF,
                MODEL_REFERENCE,
                EXPRESS_POLICY,
                ARTIFACT_EXPERIMENT,
                SOURCE_RESEARCH_UNIT,
                NEEDS_MANUAL_RESOLUTION,
            ],

            "registered_shadow_alias_rule":
                (
                    "non-registered SHADOW entity with "
                    "registered family_id -> ALIAS_OF family"
                ),

            "pure_model_reference_rule":
                (
                    "canonical_id == family_id and "
                    "artifacts=0 sources=0 commands=0 "
                    "references>0 -> MODEL_REFERENCE"
                ),

            "auxiliary_rule":
                (
                    "AUDIT/OBSERVATION semantic units and "
                    "explicit artifact containers remain "
                    "visible but are excluded from Pass B"
                ),

            "future_entities":
                (
                    "automatic resolution is re-evaluated on "
                    "every Full Audit run"
                ),

            "evidence_registry_mutated":
                False,

            "scientific_status_mutated":
                False,
        },

        "summary": {
            "input_canonical_entities":
                len(
                    catalog
                ),

            "resolved_entities":
                len(
                    resolved
                ),

            "pass_b_analysis_units":
                len(
                    pass_b_units
                ),

            "excluded_from_pass_b":
                len(
                    excluded
                ),

            "aliases":
                len(
                    aliases
                ),

            "model_references":
                len(
                    references
                ),

            "auxiliary_units":
                len(
                    auxiliaries
                ),

            "manual_resolution_needed":
                len(
                    unresolved
                ),

            "resolution_class_counts":
                dict(
                    sorted(
                        class_counts.items()
                    )
                ),
        },

        "resolved_catalog":
            resolved,

        "pass_b_analysis_units":
            analysis_units,

        "excluded_entities": [
            {
                "canonical_id":
                    row[
                        "canonical_id"
                    ],

                "family_id":
                    row[
                        "family_id"
                    ],

                "resolution_class":
                    row[
                        "resolution_class"
                    ],

                "resolution_target":
                    row[
                        "resolution_target"
                    ],

                "reason":
                    row[
                        "resolution_reason"
                    ],
            }
            for row in excluded
        ],

        "manual_resolution_backlog": [
            row[
                "canonical_id"
            ]
            for row in unresolved
        ],

        "scientific_guard": {
            "settlement_payload_read":
                False,

            "outcome_payload_read":
                False,

            "accuracy_calculated":
                False,

            "roi_calculated":
                False,

            "threshold_fitted":
                False,

            "catalog_entity_deleted":
                False,

            "registry_changed":
                False,

            "product_policy_changed":
                False,
        },
    }

    unsigned = dict(
        payload
    )

    payload[
        "resolution_sha256"
    ] = sha256_payload(
        unsigned
    )

    return payload


# ============================================================
# TEXT REPORT
# ============================================================

def text_report(
    payload: dict,
) -> str:
    summary = payload[
        "summary"
    ]

    lines = [
        "=" * 142,
        "MAGICSCORE FULL MODEL AUDIT v1.2",
        "PERMANENT ENTITY RESOLUTION LAYER",
        "=" * 142,
        (
            "OUTCOME-BLIND / "
            "NO PERFORMANCE INTERPRETATION / "
            "NO REGISTRY MUTATION"
        ),
        "",
        (
            "Resolution SHA256: "
            + payload[
                "resolution_sha256"
            ]
        ),
        (
            "Input canonical entities: "
            f"{summary['input_canonical_entities']}"
        ),
        (
            "Pass B analysis units: "
            f"{summary['pass_b_analysis_units']}"
        ),
        (
            "Excluded from Pass B: "
            f"{summary['excluded_from_pass_b']}"
        ),
        (
            "Manual resolution needed: "
            f"{summary['manual_resolution_needed']}"
        ),
        "",
        "RESOLUTION CLASSES",
        "-" * 142,
    ]

    for key, value in (
        summary[
            "resolution_class_counts"
        ].items()
    ):
        lines.append(
            f"{key:<38} {value}"
        )

    lines.extend([
        "",
        "PASS B ANALYSIS UNITS",
        "-" * 142,
        (
            "ID                                            "
            "FAMILY      CLASS                           STATUS"
        ),
    ])

    for row in payload[
        "pass_b_analysis_units"
    ]:

        lines.append(
            f"{row['analysis_unit_id']:<46}"
            f"{str(row['family_id'] or '-'):<12}"
            f"{row['resolution_class']:<32}"
            f"{str(row['scientific_status'] or '-')}"
        )

    lines.extend([
        "",
        "EXCLUDED / RESOLVED STRUCTURAL ENTITIES",
        "-" * 142,
    ])

    for row in payload[
        "excluded_entities"
    ]:

        lines.append(
            f"{row['canonical_id']:<48}"
            f"{row['resolution_class']:<28}"
            f"target={row['resolution_target'] or '-'}"
        )

    lines.extend([
        "",
        "MANUAL RESOLUTION BACKLOG",
        "-" * 142,
    ])

    if payload[
        "manual_resolution_backlog"
    ]:

        for value in payload[
            "manual_resolution_backlog"
        ]:
            lines.append(
                value
            )

    else:
        lines.append(
            "NONE"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 142,
        "NO settlements read.",
        "NO outcomes read.",
        "NO accuracy calculated.",
        "NO ROI calculated.",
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


# ============================================================
# WRITE
# ============================================================

def write_resolution_report(
    payload: dict,
) -> tuple[
    Path,
    Path,
]:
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
        / "resolution_catalog.json"
    )

    text_path = (
        root
        / "resolution_catalog.txt"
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
