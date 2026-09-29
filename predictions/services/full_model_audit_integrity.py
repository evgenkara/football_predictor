from __future__ import annotations

import hashlib
import json
import re

from collections import Counter, defaultdict
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_resolution import (
    ALIAS_OF,
    AUXILIARY_RESEARCH_UNIT,
    MODEL_REFERENCE,
    build_resolution_inventory,
)


SCHEMA_VERSION = (
    "magicscore_full_model_audit_v1_3_integrity"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_V1_3"
)

PASS_NAME = (
    "PASS_A_ANALYSIS_UNIT_INTEGRITY"
)


OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1_3/"
    "pass_a_integrity"
)


# ============================================================
# INTEGRITY CLASSES
# ============================================================

KEEP_ANALYSIS_UNIT = (
    "KEEP_ANALYSIS_UNIT"
)

RECOVERED_BASELINE_MODEL = (
    "RECOVERED_BASELINE_MODEL"
)

RECOVERED_BENCHMARK_MODEL = (
    "RECOVERED_BENCHMARK_MODEL"
)

RECOVERED_MODEL_IMPLEMENTATION = (
    "RECOVERED_MODEL_IMPLEMENTATION"
)

ALIAS_TO_ANALYSIS_UNIT = (
    "ALIAS_TO_ANALYSIS_UNIT"
)

EXCLUDED_STRUCTURAL = (
    "EXCLUDED_STRUCTURAL"
)

MANUAL_INTEGRITY_REVIEW = (
    "MANUAL_INTEGRITY_REVIEW"
)


# ============================================================
# HIGH-CONFIDENCE DUPLICATE CONTRACTS
# ============================================================

HIGH_CONFIDENCE_ALIASES = {
    # Express strategy naming:
    #
    # EXPRESS_1X2_SHADOW_* is the long-form frozen policy
    # identity while MSX* is the compact strategy identity.
    #
    # Both identity forms are discovered from the same
    # express_shadow implementation.
    "EXPRESS_1X2_SHADOW_060_V1":
        "MSX060",

    "EXPRESS_1X2_SHADOW_065_V1":
        "MSX065",

    "EXPRESS_1X2_SHADOW_065_070_V1":
        "MSX6570",

    "EXPRESS_1X2_SHADOW_065_070_DRAW027_V1":
        "MSX6570D",

    # Source identity vs artifact identity.
    "CROSS_MARKET_DAILY_PORTFOLIO_V1":
        "CROSS_MARKET_PORTFOLIO_V1",

    "CROSS_MARKET_DAILY_PORTFOLIO_V2":
        "CROSS_MARKET_PORTFOLIO_V2",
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
            block = handle.read(
                1024 * 1024
            )

            if not block:
                break

            digest.update(
                block
            )

    return digest.hexdigest()


def normalize_path(
    value,
) -> str:
    return str(
        value
    ).replace(
        "\\",
        "/",
    )


def source_identity_paths(
    row,
) -> set[str]:
    return {
        normalize_path(
            path
        )
        for path in (
            list(
                row.get(
                    "source_files",
                    []
                )
            )
            + list(
                row.get(
                    "command_files",
                    []
                )
            )
        )
    }


def reference_paths(
    row,
) -> set[str]:
    return {
        normalize_path(
            path
        )
        for path in row.get(
            "reference_files",
            []
        )
    }


# ============================================================
# PRODUCT BASELINE
# ============================================================

def normalize_model_identity(
    value,
) -> str:
    """
    Normalize product-facing version strings to the canonical
    Full Audit model identity.

    Examples:
        v0.9.1          -> V091
        V0.9.1          -> V091
        V0_9_1          -> V091
        V091            -> V091
        magicscore_v091 -> V091

    This is identity normalization only. It does not change
    model semantics or scientific status.
    """

    if value is None:
        raise ValueError(
            "Model identity cannot be None"
        )

    raw = str(
        value
    ).strip().upper()

    if not raw:
        raise ValueError(
            "Model identity cannot be empty"
        )

    compact = re.sub(
        r"[^A-Z0-9]+",
        "",
        raw,
    )

    # Canonical Vxxx token embedded in a longer product label.
    matches = re.findall(
        r"V\d{3,4}",
        compact,
    )

    if matches:
        return matches[
            -1
        ]

    # Bare semantic version such as 0.9.1.
    digits = re.sub(
        r"\D+",
        "",
        raw,
    )

    if (
        raw[:1].isdigit()
        and 3 <= len(
            digits
        ) <= 4
    ):
        return (
            "V"
            + digits
        )

    return compact


def discover_product_baseline_model() -> str:
    """
    Prefer immutable Router v0.1 freeze provenance.

    Fallback to current Telegram MODEL_VERSION only when the
    frozen product baseline is unavailable.

    Returned identity is always normalized into the canonical
    Full Audit namespace.
    """

    freeze_path = (
        repo_root()
        / "artifacts/product/"
        "predictability_shadow_router_v01/"
        "freeze.json"
    )

    if freeze_path.exists():

        try:
            payload = json.loads(
                freeze_path.read_text(
                    encoding="utf-8"
                )
            )

            value = (
                payload.get(
                    "product_baseline",
                    {}
                ).get(
                    "model_version"
                )
            )

            if value:
                return normalize_model_identity(
                    value
                )

        except (
            OSError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
        ):
            pass

    from predictions.management.commands.notify_magicscore_telegram import (
        MODEL_VERSION,
    )

    return normalize_model_identity(
        MODEL_VERSION
    )


# ============================================================
# IMPLEMENTATION EVIDENCE
# ============================================================

NON_IMPLEMENTATION_BASENAME_TOKENS = (
    "audit",
    "report",
    "collect",
    "freeze",
    "settle",
    "full_model_audit",
)


def exact_model_token_in_name(
    model_id: str,
    path: str,
) -> bool:
    stem = Path(
        path
    ).stem.upper()

    pattern = (
        r"(?:^|_)"
        + re.escape(
            model_id.upper()
        )
        + r"(?:_|$)"
    )

    return bool(
        re.search(
            pattern,
            stem,
        )
    )


def strong_model_implementation_evidence(
    row,
) -> list[str]:
    """
    Only strong implementation evidence is accepted.

    We intentionally do NOT promote an arbitrary model-family
    reference just because a report/audit mentioned it.
    """

    model_id = row[
        "canonical_id"
    ]

    evidence = []

    for path in row.get(
        "reference_files",
        []
    ):
        normalized = normalize_path(
            path
        )

        lower = normalized.lower()

        basename = Path(
            normalized
        ).stem.lower()

        # Dedicated model implementation directory.
        if (
            "/model_arena/models/"
            in lower
        ):
            evidence.append(
                normalized
            )
            continue

        # Explicit model runner.
        if (
            "/management/commands/run_"
            in lower
            and exact_model_token_in_name(
                model_id,
                normalized,
            )
        ):
            evidence.append(
                normalized
            )
            continue

        # Dedicated model_arena implementation carrying exact
        # model token in the filename.
        if (
            "/services/model_arena/"
            in lower
            and exact_model_token_in_name(
                model_id,
                normalized,
            )
            and not any(
                token in basename
                for token
                in NON_IMPLEMENTATION_BASENAME_TOKENS
            )
        ):
            evidence.append(
                normalized
            )
            continue

    return sorted(
        set(
            evidence
        )
    )


def v092_benchmark_evidence(
    row,
) -> list[str]:
    if (
        row[
            "canonical_id"
        ]
        != "V092"
    ):
        return []

    evidence = []

    for path in row.get(
        "reference_files",
        []
    ):
        normalized = normalize_path(
            path
        )

        if (
            "/services/magicscore_v092/"
            in normalized.lower()
        ):
            evidence.append(
                normalized
            )

    return sorted(
        set(
            evidence
        )
    )


# ============================================================
# EXISTING ANALYSIS FAMILY INDEX
# ============================================================

def family_analysis_index(
    resolved_rows,
):
    result = defaultdict(
        list
    )

    for row in resolved_rows:

        if not row[
            "pass_b_eligible"
        ]:
            continue

        family = row.get(
            "family_id"
        )

        if not family:
            continue

        result[
            family
        ].append(
            row
        )

    return result


def overlapping_family_target(
    model_reference,
    family_candidates,
):
    """
    If a structural model reference and exactly one existing
    analysis unit share an implementation/source path, the
    reference is lineage for that unit, not a second model.
    """

    refs = reference_paths(
        model_reference
    )

    matches = []

    for candidate in family_candidates:

        identity_paths = source_identity_paths(
            candidate
        )

        overlap = sorted(
            refs
            & identity_paths
        )

        if not overlap:
            continue

        matches.append(
            (
                candidate[
                    "canonical_id"
                ],
                overlap,
            )
        )

    if len(
        matches
    ) != 1:
        return (
            None,
            [],
        )

    return matches[
        0
    ]


# ============================================================
# HIGH-CONFIDENCE ALIAS VERIFICATION
# ============================================================

def verify_explicit_aliases(
    rows_by_id,
):
    verified = {}

    for alias, target in (
        HIGH_CONFIDENCE_ALIASES.items()
    ):

        if alias not in rows_by_id:
            raise RuntimeError(
                f"Missing explicit alias entity: {alias}"
            )

        if target not in rows_by_id:
            raise RuntimeError(
                f"Missing explicit alias target: {target}"
            )

        alias_row = rows_by_id[
            alias
        ]

        target_row = rows_by_id[
            target
        ]

        alias_paths = source_identity_paths(
            alias_row
        )

        target_paths = source_identity_paths(
            target_row
        )

        overlap = sorted(
            alias_paths
            & target_paths
        )

        if not overlap:
            raise RuntimeError(
                "Explicit alias pair has no common "
                f"implementation provenance: {alias} -> {target}"
            )

        verified[
            alias
        ] = {
            "target":
                target,

            "shared_implementation_paths":
                overlap,
        }

    return verified


# ============================================================
# INTEGRITY RESOLUTION
# ============================================================

def build_integrity_inventory() -> dict:
    source = (
        build_resolution_inventory()
    )

    rows = source[
        "resolved_catalog"
    ]

    rows_by_id = {
        row[
            "canonical_id"
        ]:
            row
        for row in rows
    }

    baseline_model = (
        discover_product_baseline_model()
    )

    explicit_aliases = (
        verify_explicit_aliases(
            rows_by_id
        )
    )

    family_index = (
        family_analysis_index(
            rows
        )
    )

    integrity_rows = []


    for row in rows:

        canonical_id = row[
            "canonical_id"
        ]

        integrity_class = None
        integrity_target = None
        final_analysis_eligible = False
        evidence = []
        reason = None


        # ----------------------------------------------------
        # A. Explicit high-confidence duplicate aliases.
        # ----------------------------------------------------

        if canonical_id in explicit_aliases:

            contract = explicit_aliases[
                canonical_id
            ]

            integrity_class = (
                ALIAS_TO_ANALYSIS_UNIT
            )

            integrity_target = (
                contract[
                    "target"
                ]
            )

            final_analysis_eligible = False

            evidence = (
                contract[
                    "shared_implementation_paths"
                ]
            )

            reason = (
                "High-confidence duplicate identity with "
                "shared implementation provenance."
            )


        # ----------------------------------------------------
        # B. Existing v1.2 performance units remain units.
        # ----------------------------------------------------

        elif row[
            "pass_b_eligible"
        ]:

            integrity_class = (
                KEEP_ANALYSIS_UNIT
            )

            integrity_target = (
                canonical_id
            )

            final_analysis_eligible = True

            reason = (
                "v1.2 resolved this entity as a real "
                "analysis unit and no duplicate rule applies."
            )


        # ----------------------------------------------------
        # C. Structural MODEL_REFERENCE may still represent
        #    a real baseline/model implementation.
        # ----------------------------------------------------

        elif (
            row[
                "resolution_class"
            ]
            == MODEL_REFERENCE
        ):

            family = row.get(
                "family_id"
            )

            family_candidates = (
                family_index.get(
                    family,
                    []
                )
                if family
                else []
            )

            overlap_target, overlap_paths = (
                overlapping_family_target(
                    row,
                    family_candidates,
                )
            )


            # Product baseline is always retained as its own
            # baseline analysis unit.
            if canonical_id == baseline_model:

                integrity_class = (
                    RECOVERED_BASELINE_MODEL
                )

                integrity_target = (
                    canonical_id
                )

                final_analysis_eligible = True

                evidence = list(
                    row.get(
                        "reference_files",
                        []
                    )
                )

                reason = (
                    "Model is the frozen/current product "
                    "baseline and must anchor Pass B."
                )


            # V092 is not silently promoted as production.
            # It is retained explicitly as benchmark evidence.
            elif (
                canonical_id
                == "V092"
                and v092_benchmark_evidence(
                    row
                )
            ):

                integrity_class = (
                    RECOVERED_BENCHMARK_MODEL
                )

                integrity_target = (
                    canonical_id
                )

                final_analysis_eligible = True

                evidence = (
                    v092_benchmark_evidence(
                        row
                    )
                )

                reason = (
                    "Dedicated Magicscore V092 benchmark "
                    "implementation exists."
                )


            # If the model-family reference points to exactly
            # one already-retained implementation, it is
            # lineage/alias, not another analysis unit.
            elif overlap_target is not None:

                integrity_class = (
                    ALIAS_TO_ANALYSIS_UNIT
                )

                integrity_target = (
                    overlap_target
                )

                final_analysis_eligible = False

                evidence = (
                    overlap_paths
                )

                reason = (
                    "Model-family reference shares primary "
                    "implementation provenance with an "
                    "existing analysis unit."
                )


            else:

                implementation = (
                    strong_model_implementation_evidence(
                        row
                    )
                )

                # Do not auto-promote a broad family when one
                # or more separate family experiments already
                # exist. That would recreate double counting.
                if (
                    implementation
                    and not family_candidates
                ):

                    integrity_class = (
                        RECOVERED_MODEL_IMPLEMENTATION
                    )

                    integrity_target = (
                        canonical_id
                    )

                    final_analysis_eligible = True

                    evidence = (
                        implementation
                    )

                    reason = (
                        "Standalone model implementation or "
                        "dedicated runner exists and there is "
                        "no competing resolved analysis unit "
                        "for this family."
                    )

                else:

                    integrity_class = (
                        EXCLUDED_STRUCTURAL
                    )

                    integrity_target = None

                    final_analysis_eligible = False

                    evidence = (
                        implementation
                    )

                    if family_candidates:

                        reason = (
                            "Model-family lineage reference "
                            "has existing resolved family "
                            "experiment(s); kept as provenance "
                            "to avoid double counting."
                        )

                    else:

                        reason = (
                            "No sufficiently strong standalone "
                            "implementation evidence."
                        )


        # ----------------------------------------------------
        # D. Existing v1.2 aliases/auxiliary entities remain
        #    structural provenance only.
        # ----------------------------------------------------

        elif row[
            "resolution_class"
        ] in (
            ALIAS_OF,
            AUXILIARY_RESEARCH_UNIT,
        ):

            integrity_class = (
                EXCLUDED_STRUCTURAL
            )

            integrity_target = (
                row.get(
                    "resolution_target"
                )
            )

            final_analysis_eligible = False

            reason = (
                "v1.2 already resolved entity as alias/"
                "auxiliary provenance."
            )


        # ----------------------------------------------------
        # E. Unknown structural state.
        # ----------------------------------------------------

        else:

            integrity_class = (
                MANUAL_INTEGRITY_REVIEW
            )

            integrity_target = None

            final_analysis_eligible = False

            reason = (
                "Entity does not match a high-confidence "
                "analysis-unit integrity rule."
            )


        integrity_rows.append({
            **row,

            "integrity_class":
                integrity_class,

            "integrity_target":
                integrity_target,

            "final_analysis_eligible":
                final_analysis_eligible,

            "integrity_evidence":
                sorted(
                    set(
                        evidence
                    )
                ),

            "integrity_reason":
                reason,
        })


    # ========================================================
    # FINAL ANALYSIS UNIT SET
    # ========================================================

    final_rows = [
        row
        for row in integrity_rows
        if row[
            "final_analysis_eligible"
        ]
    ]

    final_ids = {
        row[
            "canonical_id"
        ]
        for row in final_rows
    }

    aliases_by_target = defaultdict(
        list
    )

    for row in integrity_rows:

        if (
            row[
                "integrity_class"
            ]
            != ALIAS_TO_ANALYSIS_UNIT
        ):
            continue

        target = row[
            "integrity_target"
        ]

        if target:
            aliases_by_target[
                target
            ].append(
                row[
                    "canonical_id"
                ]
            )


    final_analysis_units = []

    for row in sorted(
        final_rows,
        key=lambda value: (
            value[
                "canonical_id"
            ]
        ),
    ):

        canonical_id = row[
            "canonical_id"
        ]

        final_analysis_units.append({
            "analysis_unit_id":
                canonical_id,

            "family_id":
                row.get(
                    "family_id"
                ),

            "integrity_class":
                row[
                    "integrity_class"
                ],

            "v1_2_resolution_class":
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

            "aliases":
                sorted(
                    aliases_by_target.get(
                        canonical_id,
                        []
                    )
                ),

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

            "reference_files":
                row[
                    "reference_files"
                ],

            "integrity_evidence":
                row[
                    "integrity_evidence"
                ],
        })


    # ========================================================
    # INVARIANTS
    # ========================================================

    for alias, contract in (
        explicit_aliases.items()
    ):

        target = contract[
            "target"
        ]

        if target not in final_ids:
            raise RuntimeError(
                "Explicit duplicate alias target is not "
                f"in final analysis set: {alias} -> {target}"
            )

        if alias in final_ids:
            raise RuntimeError(
                f"Duplicate alias leaked into final set: {alias}"
            )


    analysis_ids = [
        row[
            "analysis_unit_id"
        ]
        for row in final_analysis_units
    ]

    if len(
        analysis_ids
    ) != len(
        set(
            analysis_ids
        )
    ):
        raise RuntimeError(
            "Duplicate final analysis_unit_id"
        )


    manual = [
        row
        for row in integrity_rows
        if (
            row[
                "integrity_class"
            ]
            == MANUAL_INTEGRITY_REVIEW
        )
    ]


    class_counts = Counter(
        row[
            "integrity_class"
        ]
        for row in integrity_rows
    )


    # ========================================================
    # SOURCE ARTIFACT PROVENANCE
    # ========================================================

    source_resolution_path = (
        repo_root()
        / "artifacts/audits/"
        "full_model_audit_v1_2/"
        "pass_a_resolution/"
        "resolution_catalog.json"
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

        "source_resolution": {
            "official_v1_2_path":
                str(
                    source_resolution_path.relative_to(
                        repo_root()
                    )
                ),

            "official_v1_2_sha256":
                (
                    sha256_file(
                        source_resolution_path
                    )
                    if source_resolution_path.exists()
                    else None
                ),

            "live_resolution_sha256":
                source[
                    "resolution_sha256"
                ],
        },

        "product_baseline": {
            "model_id":
                baseline_model,

            "source":
                (
                    "predictability_router_v01_freeze_"
                    "with_notifier_fallback"
                ),
        },

        "integrity_contract": {
            "v1_2_analysis_units_preserved_by_default":
                True,

            "high_confidence_aliases":
                HIGH_CONFIDENCE_ALIASES,

            "explicit_aliases_require_source_overlap":
                True,

            "baseline_model_always_included":
                True,

            "benchmark_v092_included_as_benchmark":
                True,

            "model_reference_promotion_requires":
                (
                    "standalone implementation evidence "
                    "and no competing resolved family unit"
                ),

            "performance_outcomes_used":
                False,

            "settlements_used":
                False,
        },

        "summary": {
            "v1_2_analysis_units":
                source[
                    "summary"
                ][
                    "pass_b_analysis_units"
                ],

            "final_analysis_units":
                len(
                    final_analysis_units
                ),

            "explicit_duplicate_aliases":
                len(
                    explicit_aliases
                ),

            "recovered_baseline_models":
                sum(
                    row[
                        "integrity_class"
                    ]
                    == RECOVERED_BASELINE_MODEL
                    for row in integrity_rows
                ),

            "recovered_benchmark_models":
                sum(
                    row[
                        "integrity_class"
                    ]
                    == RECOVERED_BENCHMARK_MODEL
                    for row in integrity_rows
                ),

            "recovered_model_implementations":
                sum(
                    row[
                        "integrity_class"
                    ]
                    == RECOVERED_MODEL_IMPLEMENTATION
                    for row in integrity_rows
                ),

            "analysis_aliases":
                sum(
                    row[
                        "integrity_class"
                    ]
                    == ALIAS_TO_ANALYSIS_UNIT
                    for row in integrity_rows
                ),

            "excluded_structural":
                sum(
                    row[
                        "integrity_class"
                    ]
                    == EXCLUDED_STRUCTURAL
                    for row in integrity_rows
                ),

            "manual_integrity_review":
                len(
                    manual
                ),

            "integrity_class_counts":
                dict(
                    sorted(
                        class_counts.items()
                    )
                ),
        },

        "integrity_catalog":
            integrity_rows,

        "final_analysis_units":
            final_analysis_units,

        "manual_integrity_backlog": [
            row[
                "canonical_id"
            ]
            for row in manual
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

            "evidence_registry_changed":
                False,

            "scientific_status_changed":
                False,

            "product_policy_changed":
                False,
        },
    }


    unsigned = dict(
        payload
    )

    payload[
        "integrity_sha256"
    ] = sha256_payload(
        unsigned
    )

    return payload


# ============================================================
# TEXT REPORT
# ============================================================

def text_report(
    payload,
) -> str:
    summary = payload[
        "summary"
    ]

    lines = [
        "=" * 150,
        "MAGICSCORE FULL MODEL AUDIT v1.3",
        "ANALYSIS UNIT INTEGRITY AUDIT",
        "=" * 150,
        (
            "OUTCOME-BLIND / BASELINE RECOVERY / "
            "DUPLICATE RESOLUTION / PASS-B INPUT CONTRACT"
        ),
        "",
        (
            "Integrity SHA256: "
            + payload[
                "integrity_sha256"
            ]
        ),
        (
            "Product baseline: "
            + payload[
                "product_baseline"
            ][
                "model_id"
            ]
        ),
        (
            "v1.2 analysis units: "
            f"{summary['v1_2_analysis_units']}"
        ),
        (
            "FINAL analysis units: "
            f"{summary['final_analysis_units']}"
        ),
        (
            "Explicit duplicate aliases: "
            f"{summary['explicit_duplicate_aliases']}"
        ),
        (
            "Recovered baseline models: "
            f"{summary['recovered_baseline_models']}"
        ),
        (
            "Recovered benchmark models: "
            f"{summary['recovered_benchmark_models']}"
        ),
        (
            "Recovered model implementations: "
            f"{summary['recovered_model_implementations']}"
        ),
        (
            "Manual integrity review: "
            f"{summary['manual_integrity_review']}"
        ),
        "",
        "INTEGRITY CLASSES",
        "-" * 150,
    ]

    for key, value in (
        summary[
            "integrity_class_counts"
        ].items()
    ):
        lines.append(
            f"{key:<42} {value}"
        )

    lines.extend([
        "",
        "FINAL PASS B ANALYSIS UNITS",
        "-" * 150,
        (
            "ID                                             "
            "FAMILY      INTEGRITY CLASS                    "
            "STATUS                     ALIASES"
        ),
    ])

    for row in payload[
        "final_analysis_units"
    ]:

        aliases = ",".join(
            row[
                "aliases"
            ]
        )

        lines.append(
            f"{row['analysis_unit_id']:<47}"
            f"{str(row['family_id'] or '-'):<12}"
            f"{row['integrity_class']:<35}"
            f"{str(row['scientific_status'] or '-'):<27}"
            f"{aliases or '-'}"
        )

    lines.extend([
        "",
        "ALIASES / DUPLICATES",
        "-" * 150,
    ])

    aliases = [
        row
        for row in payload[
            "integrity_catalog"
        ]
        if row[
            "integrity_class"
        ]
        == ALIAS_TO_ANALYSIS_UNIT
    ]

    for row in aliases:
        lines.append(
            f"{row['canonical_id']:<50}"
            f" -> {row['integrity_target']}"
        )

    lines.extend([
        "",
        "MANUAL INTEGRITY BACKLOG",
        "-" * 150,
    ])

    if payload[
        "manual_integrity_backlog"
    ]:

        lines.extend(
            payload[
                "manual_integrity_backlog"
            ]
        )

    else:
        lines.append(
            "NONE"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 150,
        "NO settlement payload read.",
        "NO outcome payload read.",
        "NO accuracy calculated.",
        "NO ROI calculated.",
        "NO thresholds fitted.",
        "NO Registry status changed.",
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

def write_integrity_report(
    payload,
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
        / "analysis_units.json"
    )

    text_path = (
        root
        / "analysis_units.txt"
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
