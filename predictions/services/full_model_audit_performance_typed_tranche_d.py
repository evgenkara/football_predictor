from __future__ import annotations

import gzip
import hashlib
import json

from collections import Counter
from datetime import datetime
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_performance_typed import (
    NEEDS_TYPED_ADAPTER,
    NON_PREDICTIVE_READY,
    TYPED_READY,
    ZERO_SETTLED,
)

SCHEMA_VERSION = (
    "magicscore_full_model_audit_pass_b2_typed_v4"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_PASS_B2"
)

PASS_NAME = (
    "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_D"
)

OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_d"
)

SOURCE_ROLE_PATH = Path(
    "artifacts/audits/"
    "full_model_audit_v1_4/"
    "pass_a_roles/"
    "unit_roles.json"
)

EVIDENCE_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_d/"
    "evidence"
)

EVIDENCE_MANIFEST_PATH = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_d/"
    "evidence_manifest.json"
)

EXPECTED_EVIDENCE_COUNT = 25
EVIDENCE_MANIFEST_SCHEMA = (
    "magicscore_tranche_d_evidence_manifest_v1"
)

TRANCHE_C_PATH = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_c/"
    "typed_performance.json"
)


TRANCHE_D_IDS = {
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
}


LINEAGE = {
    "M0": {
        "name":
            "League Prior",

        "architecture":
            "LEAGUE_PRIOR",
    },

    "M1": {
        "name":
            "Elo Logistic",

        "architecture":
            "ELO_LOGISTIC",
    },

    "M2": {
        "name":
            "Independent Poisson",

        "architecture":
            "POISSON",
    },

    "M2B": {
        "name":
            "Poisson Context",

        "architecture":
            "POISSON_CONTEXT",
    },

    "M3": {
        "name":
            "Direct HGB",

        "architecture":
            "DIRECT_HGB",
    },

    "M3B": {
        "name":
            "Direct HGB Context",

        "architecture":
            "DIRECT_HGB_CONTEXT",
    },

    "M4": {
        "name":
            "Two Stage",

        "architecture":
            "TWO_STAGE",
    },

    "M5": {
        "name":
            "Direct HGB Rich Stats",

        "architecture":
            "DIRECT_HGB_RICH_STATS",
    },

    "M6": {
        "name":
            "Poisson Rich Stats",

        "architecture":
            "POISSON_RICH_STATS",
    },

    "M8": {
        "name":
            "Specialist Probability Stacker",

        "architecture":
            "LOGISTIC_STACKER",
    },
}


PRIMARY_REPORTS = {
    "M0":
        "artifacts/model_arena/v1/"
        "development_m0_league_prior.json",

    "M1":
        "artifacts/model_arena/v1/"
        "development_m1_elo_logistic.json",

    "M2":
        "artifacts/model_arena/v1/"
        "development_m2_poisson.json",

    "M2B":
        "artifacts/model_arena/v1/"
        "development_m2b_poisson_context.json",

    "M3":
        "artifacts/model_arena/v1/"
        "development_m3_direct_hgb.json",

    "M3B":
        "artifacts/model_arena/v1/"
        "development_m3b_direct_hgb_context.json",

    "M4":
        "artifacts/model_arena/v1/"
        "development_m4_two_stage.json",

    "M5":
        "artifacts/model_arena/fp4a_v2/"
        "development_m5_rich_stats.json",

    "M6":
        "artifacts/model_arena/fp4a_v2/"
        "development_m6_poisson_rich_stats.json",

    "M8":
        "artifacts/model_arena/fp4a_v2/"
        "m8_stacker_time_validation.json",
}


PRIMARY_PREDICTIONS = {
    "M0":
        "artifacts/model_arena/v1/"
        "development_m0_league_prior_predictions.jsonl.gz",

    "M1":
        "artifacts/model_arena/v1/"
        "development_m1_elo_logistic_predictions.jsonl.gz",

    "M2":
        "artifacts/model_arena/v1/"
        "development_m2_poisson_predictions.jsonl.gz",

    "M2B":
        "artifacts/model_arena/v1/"
        "development_m2b_poisson_context_predictions.jsonl.gz",

    "M3":
        "artifacts/model_arena/v1/"
        "development_m3_direct_hgb_predictions.jsonl.gz",

    "M3B":
        "artifacts/model_arena/v1/"
        "development_m3b_direct_hgb_context_predictions.jsonl.gz",

    "M4":
        "artifacts/model_arena/v1/"
        "development_m4_two_stage_predictions.jsonl.gz",

    "M5":
        "artifacts/model_arena/fp4a_v2/"
        "development_m5_rich_stats_predictions.jsonl.gz",

    "M6":
        "artifacts/model_arena/fp4a_v2/"
        "development_m6_poisson_rich_stats_predictions.jsonl.gz",

    "M8":
        "artifacts/model_arena/fp4a_v2/"
        "m8_stacker_time_validation_predictions.jsonl.gz",
}


SPECIALIST_REPORT = (
    "artifacts/model_arena/fp4a_v2/"
    "specialist_arena_development.json"
)

SPECIALIST_PREDICTIONS = (
    "artifacts/model_arena/fp4a_v2/"
    "specialist_arena_development_predictions.jsonl.gz"
)

ARCHIVE_HOLDOUT_REPORT = (
    "artifacts/model_arena/v1/"
    "archive_holdout_summary.json"
)

POST_HOLDOUT_REPORT = (
    "artifacts/model_arena/v1/"
    "post_holdout_validation_first.json"
)


def expected_evidence_provenance():
    return {
        str(
            SOURCE_ROLE_PATH
        ),
        *PRIMARY_REPORTS.values(),
        *PRIMARY_PREDICTIONS.values(),
        SPECIALIST_REPORT,
        SPECIALIST_PREDICTIONS,
        ARCHIVE_HOLDOUT_REPORT,
        POST_HOLDOUT_REPORT,
    }


METRIC_KEYS = {
    "accuracy",
    "coverage",
    "multiclass_logloss",
    "multiclass_brier",
    "logloss",
    "log_loss",
    "brier",
    "draw_auc",
    "home_away_auc",
    "macro_auc",
    "mean_confidence",
    "ece",
    "calibration_error",
    "target_count",
    "development_n",
    "n",
}


MODEL_ALIASES = {
    "M0": {
        "m0",
        "m0_league_prior",
    },

    "M1": {
        "m1",
        "m1_elo_logistic",
    },

    "M2": {
        "m2",
        "m2_poisson",
    },

    "M2B": {
        "m2b",
        "m2b_poisson_context",
    },

    "M3": {
        "m3",
        "m3_direct_hgb",
    },

    "M3B": {
        "m3b",
        "m3b_direct_hgb_context",
    },

    "M4": {
        "m4",
        "m4_two_stage",
    },

    "M5": {
        "m5",
        "m5_direct_hgb_rich_stats",
    },

    "M6": {
        "m6",
        "m6_poisson_rich_stats",
    },

    "M8": {
        "m8",
        "m8_specialist_stacker",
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
            block = handle.read(
                1024 * 1024
            )

            if not block:
                break

            digest.update(
                block
            )

    return digest.hexdigest()


def verify_evidence_bundle():
    manifest_path = (
        repo_root()
        / EVIDENCE_MANIFEST_PATH
    )

    if not manifest_path.is_file():
        raise RuntimeError(
            "Tranche D evidence manifest is missing: "
            f"{EVIDENCE_MANIFEST_PATH}"
        )

    try:
        manifest = json.loads(
            manifest_path.read_text(
                encoding="utf-8"
            )
        )
    except (
        OSError,
        json.JSONDecodeError,
    ) as exc:
        raise RuntimeError(
            "Tranche D evidence manifest is unreadable"
        ) from exc

    if manifest.get(
        "schema_version"
    ) != EVIDENCE_MANIFEST_SCHEMA:
        raise RuntimeError(
            "Unexpected Tranche D evidence manifest schema"
        )

    if manifest.get(
        "pass_name"
    ) != PASS_NAME:
        raise RuntimeError(
            "Unexpected Tranche D evidence manifest pass"
        )

    entries = manifest.get(
        "files"
    )

    if not isinstance(
        entries,
        list,
    ):
        raise RuntimeError(
            "Tranche D evidence manifest files must be a list"
        )

    if (
        manifest.get(
            "evidence_count"
        )
        != EXPECTED_EVIDENCE_COUNT
        or len(
            entries
        )
        != EXPECTED_EVIDENCE_COUNT
    ):
        raise RuntimeError(
            "Tranche D evidence count mismatch"
        )

    canonical_paths = [
        entry.get(
            "canonical_bundle_path"
        )
        for entry in entries
        if isinstance(
            entry,
            dict,
        )
    ]

    if (
        len(
            canonical_paths
        )
        != len(
            entries
        )
        or canonical_paths
        != sorted(
            canonical_paths
        )
    ):
        raise RuntimeError(
            "Tranche D evidence manifest paths are not canonical"
        )

    evidence_root = (
        repo_root()
        / EVIDENCE_ROOT
    ).resolve()

    index = {}
    total_bytes = 0

    for entry in entries:
        provenance = entry.get(
            "original_provenance_path"
        )
        canonical = entry.get(
            "canonical_bundle_path"
        )
        expected_size = entry.get(
            "size_bytes"
        )
        expected_sha256 = entry.get(
            "sha256"
        )

        if (
            not isinstance(
                provenance,
                str,
            )
            or provenance in index
            or not isinstance(
                canonical,
                str,
            )
            or not isinstance(
                expected_size,
                int,
            )
            or expected_size < 0
            or not isinstance(
                expected_sha256,
                str,
            )
            or len(
                expected_sha256
            )
            != 64
        ):
            raise RuntimeError(
                "Invalid Tranche D evidence manifest entry"
            )

        path = (
            repo_root()
            / canonical
        ).resolve()

        try:
            path.relative_to(
                evidence_root
            )
        except ValueError as exc:
            raise RuntimeError(
                "Tranche D evidence path escapes bundle: "
                f"{canonical}"
            ) from exc

        if not path.is_file():
            raise RuntimeError(
                "Tranche D evidence file is missing: "
                f"{canonical}"
            )

        actual_size = path.stat().st_size

        if actual_size != expected_size:
            raise RuntimeError(
                "Tranche D evidence size mismatch: "
                f"{canonical}"
            )

        if sha256_file(
            path
        ) != expected_sha256:
            raise RuntimeError(
                "Tranche D evidence SHA-256 mismatch: "
                f"{canonical}"
            )

        total_bytes += actual_size
        index[
            provenance
        ] = {
            **entry,
            "physical_path":
                path,
        }

    if set(
        index
    ) != expected_evidence_provenance():
        raise RuntimeError(
            "Tranche D evidence provenance set mismatch"
        )

    if manifest.get(
        "total_bytes"
    ) != total_bytes:
        raise RuntimeError(
            "Tranche D evidence total byte count mismatch"
        )

    canonical_generated_at = manifest.get(
        "canonical_generated_at"
    )

    if not isinstance(
        canonical_generated_at,
        str,
    ) or not canonical_generated_at:
        raise RuntimeError(
            "Tranche D canonical generated_at is missing"
        )

    return (
        manifest,
        index,
    )


def evidence_path(
    provenance_path,
    evidence_index=None,
):
    if evidence_index is None:
        _, evidence_index = (
            verify_evidence_bundle()
        )

    try:
        return evidence_index[
            str(
                provenance_path
            )
        ][
            "physical_path"
        ]
    except KeyError as exc:
        raise RuntimeError(
            "Unregistered Tranche D evidence provenance: "
            f"{provenance_path}"
        ) from exc


def load_evidence_json(
    provenance_path,
    evidence_index,
):
    return json.loads(
        evidence_path(
            provenance_path,
            evidence_index,
        ).read_text(
            encoding="utf-8"
        )
    )


def load_bundled_role_contract(
    evidence_index,
):
    payload = load_evidence_json(
        SOURCE_ROLE_PATH,
        evidence_index,
    )

    units = payload[
        "hardened_analysis_units"
    ]

    if len(
        units
    ) != 52:
        raise RuntimeError(
            "Expected 52 hardened units, got "
            f"{len(units)}"
        )

    return payload


def normalize(
    value,
) -> str:
    return (
        str(
            value
        )
        .strip()
        .lower()
        .replace(
            "-",
            "_",
        )
        .replace(
            " ",
            "_",
        )
    )


def load_json(
    relative_path,
):
    return json.loads(
        (
            repo_root()
            / relative_path
        ).read_text(
            encoding="utf-8"
        )
    )


def load_tranche_c_predecessors():
    payload = load_json(
        TRANCHE_C_PATH
    )

    claimed_sha256 = payload.get(
        "pass_b2_sha256"
    )

    unsigned = dict(
        payload
    )
    unsigned.pop(
        "pass_b2_sha256",
        None,
    )

    actual_sha256 = sha256_payload(
        unsigned
    )

    if claimed_sha256 != actual_sha256:
        raise RuntimeError(
            "Frozen Tranche C artifact checksum mismatch"
        )

    if payload.get(
        "pass"
    ) != "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_C":
        raise RuntimeError(
            "Unexpected frozen Tranche C artifact"
        )

    rows = payload.get(
        "units"
    )

    if not isinstance(
        rows,
        list,
    ) or len(
        rows
    ) != 52:
        raise RuntimeError(
            "Expected 52 frozen Tranche C units"
        )

    by_id = {
        row[
            "analysis_unit_id"
        ]:
            row
        for row in rows
    }

    if len(
        by_id
    ) != len(
        rows
    ):
        raise RuntimeError(
            "Duplicate unit in frozen Tranche C artifact"
        )

    return (
        payload,
        by_id,
    )


def report_contract(
    report,
):
    if not isinstance(
        report,
        dict,
    ):
        return {}

    result = {
        "top_level_keys":
            sorted(
                report.keys()
            ),
    }

    for key in (
        "arena_version",
        "stage",
        "model_key",
        "model_name",
        "cutoff",
        "warning",
        "status",
        "verdict",
        "decision",
        "development_end_exclusive",
        "post_cutoff_scored",
        "archive_2026_evaluated",
    ):

        value = report.get(
            key
        )

        if isinstance(
            value,
            (
                str,
                int,
                float,
                bool,
            ),
        ) or value is None:

            result[
                key
            ] = value

    return result


def metric_occurrences(
    value,
    *,
    prefix="",
    output=None,
):
    if output is None:
        output = []

    if len(
        output
    ) >= 250:
        return output

    if isinstance(
        value,
        dict,
    ):

        for key, item in (
            value.items()
        ):

            path = (
                f"{prefix}.{key}"
                if prefix
                else str(
                    key
                )
            )

            normalized = normalize(
                key
            )

            if (
                normalized
                in METRIC_KEYS
                and isinstance(
                    item,
                    (
                        int,
                        float,
                    ),
                )
                and not isinstance(
                    item,
                    bool,
                )
            ):

                output.append({
                    "path":
                        path,

                    "metric":
                        normalized,

                    "value":
                        float(
                            item
                        ),
                })

            metric_occurrences(
                item,
                prefix=path,
                output=output,
            )

    elif isinstance(
        value,
        list,
    ):

        for index, item in enumerate(
            value
        ):

            metric_occurrences(
                item,
                prefix=(
                    f"{prefix}[{index}]"
                ),
                output=output,
            )

    return output


def find_named_model_block(
    value,
    aliases,
):
    aliases = {
        normalize(
            item
        )
        for item in aliases
    }

    if isinstance(
        value,
        dict,
    ):

        for key, item in (
            value.items()
        ):

            if (
                normalize(
                    key
                )
                in aliases
                and isinstance(
                    item,
                    dict,
                )
            ):
                return item

        model_label = (
            value.get(
                "model"
            )
            or value.get(
                "model_id"
            )
            or value.get(
                "model_key"
            )
            or value.get(
                "name"
            )
        )

        if (
            model_label is not None
            and normalize(
                model_label
            )
            in aliases
        ):
            return value

        for item in value.values():

            result = (
                find_named_model_block(
                    item,
                    aliases,
                )
            )

            if result is not None:
                return result

    elif isinstance(
        value,
        list,
    ):

        for item in value:

            result = (
                find_named_model_block(
                    item,
                    aliases,
                )
            )

            if result is not None:
                return result

    return None


ID_FIELD_CANDIDATES = (
    "match_id",
    "fixture_id",
    "target_id",
    "prediction_snapshot_id",
)


def prediction_universe_fingerprint(
    relative_path,
    evidence_index,
):
    path = evidence_path(
        relative_path,
        evidence_index,
    )

    row_count = 0
    identifiers = []
    id_field = None

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as handle:

        for line in handle:

            line = line.strip()

            if not line:
                continue

            row = json.loads(
                line
            )

            if not isinstance(
                row,
                dict,
            ):
                continue

            row_count += 1

            if id_field is None:

                for candidate in (
                    ID_FIELD_CANDIDATES
                ):

                    if (
                        candidate
                        in row
                        and row[
                            candidate
                        ]
                        is not None
                    ):

                        id_field = (
                            candidate
                        )

                        break

            if (
                id_field is not None
                and row.get(
                    id_field
                )
                is not None
            ):

                identifiers.append(
                    str(
                        row[
                            id_field
                        ]
                    )
                )

    digest = None

    if identifiers:

        digest = hashlib.sha256(
            "\n".join(
                sorted(
                    identifiers
                )
            ).encode(
                "utf-8"
            )
        ).hexdigest()

    return {
        "row_count":
            row_count,

        "id_field":
            id_field,

        "identified_rows":
            len(
                identifiers
            ),

        "identity_sha256":
            digest,

        "file_sha256":
            sha256_file(
                path
            ),
    }


def epoch_evidence(
    *,
    report_path,
    prediction_path=None,
    label,
    evidence_index,
):
    report = load_evidence_json(
        report_path,
        evidence_index,
    )

    result = {
        "epoch":
            label,

        "report_path":
            report_path,

            "report_sha256":
                sha256_file(
                    evidence_path(
                        report_path,
                        evidence_index,
                    )
                ),

        "report_contract":
            report_contract(
                report
            ),

        "metric_occurrences":
            metric_occurrences(
                report
            ),
    }

    if prediction_path:

        result[
            "prediction_path"
        ] = prediction_path

        result[
            "prediction_universe"
        ] = (
            prediction_universe_fingerprint(
                prediction_path,
                evidence_index,
            )
        )

    return result


def common_model_evidence(
    report,
    identifier,
):
    block = find_named_model_block(
        report,
        MODEL_ALIASES[
            identifier
        ],
    )

    if block is None:
        return {
            "found":
                False,

            "metrics":
                [],
        }

    return {
        "found":
            True,

        "metrics":
            metric_occurrences(
                block
            ),

        "block":
            block,
    }


def primary_epoch_label(
    identifier,
):
    if identifier in {
        "M0",
        "M1",
        "M2",
        "M2B",
        "M3",
        "M3B",
        "M4",
    }:
        return (
            "ARENA_V1_DEVELOPMENT"
        )

    if identifier in {
        "M5",
        "M6",
    }:
        return (
            "FP4A_DEVELOPMENT_2025_ONLY"
        )

    if identifier == "M8":
        return (
            "M8_STACKER_TIME_VALIDATION"
        )

    raise RuntimeError(
        identifier
    )


def adapt_historical_model(
    identifier,
    *,
    evidence_index=None,
):
    if evidence_index is None:
        _, evidence_index = (
            verify_evidence_bundle()
        )

    primary = epoch_evidence(
        report_path=(
            PRIMARY_REPORTS[
                identifier
            ]
        ),
        prediction_path=(
            PRIMARY_PREDICTIONS[
                identifier
            ]
        ),
        label=(
            primary_epoch_label(
                identifier
            )
        ),
        evidence_index=evidence_index,
    )

    specialist_report = None
    archive_report = None
    post_report = None

    if identifier in {
        "M2B",
        "M3B",
        "M4",
        "M5",
        "M6",
    }:
        specialist_report = (
            load_evidence_json(
                SPECIALIST_REPORT,
                evidence_index,
            )
        )

    if identifier in {
        "M2B",
        "M3B",
        "M4",
    }:
        archive_report = (
            load_evidence_json(
                ARCHIVE_HOLDOUT_REPORT,
                evidence_index,
            )
        )

        post_report = (
            load_evidence_json(
                POST_HOLDOUT_REPORT,
                evidence_index,
            )
        )

    comparisons = {}

    if specialist_report is not None:

        comparisons[
            "SPECIALIST_FP4A_DEVELOPMENT_2025"
        ] = common_model_evidence(
            specialist_report,
            identifier,
        )

    if archive_report is not None:

        comparisons[
            "ARCHIVE_HOLDOUT_2026"
        ] = common_model_evidence(
            archive_report,
            identifier,
        )

    if post_report is not None:

        comparisons[
            "FIRST_FROZEN_POST_HOLDOUT"
        ] = common_model_evidence(
            post_report,
            identifier,
        )

    return {
        "state":
            TYPED_READY,

        "adapter":
            "HISTORICAL_1X2_LINEAGE",

        "metric_family":
            "HISTORICAL_1X2_PREDICTIVE_LINEAGE",

        "metrics": {
            "lineage":
                LINEAGE[
                    identifier
                ],

            "primary_epoch":
                primary,

            "common_comparisons":
                comparisons,

            "cross_epoch_ranking_allowed":
                False,

            "roi_required":
                False,

            "proper_scoring_primary":
                True,
        },

        "evidence": {
            "primary_report":
                PRIMARY_REPORTS[
                    identifier
                ],

            "primary_predictions":
                PRIMARY_PREDICTIONS[
                    identifier
                ],

            "specialist_report":
                (
                    SPECIALIST_REPORT
                    if (
                        identifier
                        in {
                            "M2B",
                            "M3B",
                            "M4",
                            "M5",
                            "M6",
                        }
                    )
                    else None
                ),

            "archive_holdout_report":
                (
                    ARCHIVE_HOLDOUT_REPORT
                    if (
                        identifier
                        in {
                            "M2B",
                            "M3B",
                            "M4",
                        }
                    )
                    else None
                ),

            "post_holdout_report":
                (
                    POST_HOLDOUT_REPORT
                    if (
                        identifier
                        in {
                            "M2B",
                            "M3B",
                            "M4",
                        }
                    )
                    else None
                ),
        },

        "notes": [
            (
                "Historical evidence epochs are preserved."
            ),
            (
                "Metrics from different universes are not "
                "ranked as if they came from one holdout."
            ),
            (
                "ROI is not invented when frozen odds are "
                "not part of the historical model contract."
            ),
        ],
    }


def adapt_m0(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M0",
        evidence_index=evidence_index,
    )


def adapt_m1(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M1",
        evidence_index=evidence_index,
    )


def adapt_m2(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M2",
        evidence_index=evidence_index,
    )


def adapt_m2b(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M2B",
        evidence_index=evidence_index,
    )


def adapt_m3(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M3",
        evidence_index=evidence_index,
    )


def adapt_m3b(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M3B",
        evidence_index=evidence_index,
    )


def adapt_m4(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M4",
        evidence_index=evidence_index,
    )


def adapt_m5(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M5",
        evidence_index=evidence_index,
    )


def adapt_m6(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M6",
        evidence_index=evidence_index,
    )


def adapt_m8(
    *,
    evidence_index=None,
):
    return adapt_historical_model(
        "M8",
        evidence_index=evidence_index,
    )


TRANCHE_D_ADAPTERS = {
    "M0":
        adapt_m0,

    "M1":
        adapt_m1,

    "M2":
        adapt_m2,

    "M2B":
        adapt_m2b,

    "M3":
        adapt_m3,

    "M3B":
        adapt_m3b,

    "M4":
        adapt_m4,

    "M5":
        adapt_m5,

    "M6":
        adapt_m6,

    "M8":
        adapt_m8,
}


def wrap_result(
    unit,
    result,
):
    return {
        "analysis_unit_id":
            unit[
                "analysis_unit_id"
            ],

        "unit_role":
            unit[
                "unit_role"
            ],

        "typed_adapter_family":
            unit[
                "typed_adapter_family"
            ],

        "scientific_status":
            unit.get(
                "scientific_status"
            ),

        **result,
    }


def audit_unit(
    unit,
    *,
    evidence_index,
):
    identifier = unit[
        "analysis_unit_id"
    ]

    adapter = (
        TRANCHE_D_ADAPTERS.get(
            identifier
        )
    )

    if adapter is None:
        raise RuntimeError(
            "Tranche D may audit only its ten lineage units: "
            f"{identifier}"
        )

    return wrap_result(
        unit,
        adapter(
            evidence_index=evidence_index,
        ),
    )


def arena_v1_comparability(
    reports,
):
    members = (
        "M0",
        "M1",
        "M2",
        "M2B",
        "M3",
        "M3B",
        "M4",
    )

    fingerprints = {}

    for identifier in members:

        fingerprint = reports[
            identifier
        ][
            "metrics"
        ][
            "primary_epoch"
        ][
            "prediction_universe"
        ]

        fingerprints[
            identifier
        ] = fingerprint

    digests = {
        value[
            "identity_sha256"
        ]
        for value in (
            fingerprints.values()
        )
        if value[
            "identity_sha256"
        ]
        is not None
    }

    counts = {
        value[
            "row_count"
        ]
        for value in (
            fingerprints.values()
        )
    }

    identified_complete = all(
        value[
            "identified_rows"
        ]
        == value[
            "row_count"
        ]
        and value[
            "identity_sha256"
        ]
        is not None
        for value in (
            fingerprints.values()
        )
    )

    identical = (
        identified_complete
        and len(
            digests
        )
        == 1
        and len(
            counts
        )
        == 1
    )

    return {
        "members":
            list(
                members
            ),

        "fingerprints":
            fingerprints,

        "identical_prediction_universe":
            identical,

        "comparison_status":
            (
                "IDENTICAL_DEVELOPMENT_UNIVERSE"
                if identical
                else "DO_NOT_ASSUME_IDENTICAL"
            ),
    }


def build_tranche_d_audit():
    (
        evidence_manifest,
        evidence_index,
    ) = verify_evidence_bundle()

    role_contract = (
        load_bundled_role_contract(
            evidence_index
        )
    )

    units = role_contract[
        "hardened_analysis_units"
    ]

    if len(
        units
    ) != 52:
        raise RuntimeError(
            "Expected 52 hardened units"
        )

    (
        tranche_c_payload,
        predecessor_by_id,
    ) = load_tranche_c_predecessors()

    role_ids = {
        unit[
            "analysis_unit_id"
        ]
        for unit in units
    }

    if set(
        predecessor_by_id
    ) != role_ids:
        raise RuntimeError(
            "Frozen Tranche C catalog does not match role contract"
        )

    reports = []

    for unit in units:
        identifier = unit[
            "analysis_unit_id"
        ]

        if identifier in TRANCHE_D_IDS:
            reports.append(
                audit_unit(
                    unit,
                    evidence_index=evidence_index,
                )
            )
            continue

        predecessor = predecessor_by_id[
            identifier
        ]

        for field in (
            "analysis_unit_id",
            "unit_role",
            "typed_adapter_family",
            "scientific_status",
        ):
            if predecessor.get(
                field
            ) != unit.get(
                field
            ):
                raise RuntimeError(
                    "Frozen Tranche C predecessor contract mismatch: "
                    f"{identifier}.{field}"
                )

        reports.append(
            predecessor
        )

    by_id = {
        row[
            "analysis_unit_id"
        ]:
            row
        for row in reports
    }

    missing = (
        TRANCHE_D_IDS
        - set(
            by_id
        )
    )

    if missing:
        raise RuntimeError(
            f"Missing Tranche D units: {sorted(missing)}"
        )

    for identifier in (
        TRANCHE_D_IDS
    ):

        if (
            by_id[
                identifier
            ][
                "state"
            ]
            != TYPED_READY
        ):
            raise RuntimeError(
                "Historical lineage adapter unresolved: "
                f"{identifier}"
            )

    state_counts = Counter(
        row[
            "state"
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

    typed = [
        row
        for row in reports
        if row[
            "state"
        ]
        == TYPED_READY
    ]

    non_predictive = [
        row
        for row in reports
        if row[
            "state"
        ]
        == NON_PREDICTIVE_READY
    ]

    backlog = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "state"
        ]
        == NEEDS_TYPED_ADAPTER
    ]

    zero = [
        row[
            "analysis_unit_id"
        ]
        for row in reports
        if row[
            "state"
        ]
        == ZERO_SETTLED
    ]

    d_reports = {
        identifier:
            by_id[
                identifier
            ]
        for identifier in (
            TRANCHE_D_IDS
        )
    }

    arena_comparison = (
        arena_v1_comparability(
            d_reports
        )
    )

    specialist = load_evidence_json(
        SPECIALIST_REPORT,
        evidence_index,
    )

    archive = load_evidence_json(
        ARCHIVE_HOLDOUT_REPORT,
        evidence_index,
    )

    specialist_matrix = {
        identifier:
            common_model_evidence(
                specialist,
                identifier,
            )
        for identifier in (
            "M2B",
            "M3B",
            "M4",
            "M5",
            "M6",
        )
    }

    archive_matrix = {
        identifier:
            common_model_evidence(
                archive,
                identifier,
            )
        for identifier in (
            "M2B",
            "M3B",
            "M4",
        )
    }

    payload = {
        "schema_version":
            SCHEMA_VERSION,

        "audit_version":
            AUDIT_VERSION,

        "pass":
            PASS_NAME,

        "generated_at":
            evidence_manifest[
                "canonical_generated_at"
            ],

        "input_contract": {
            "analysis_units":
                len(
                    units
                ),

            "official_v1_4_path":
                str(
                    SOURCE_ROLE_PATH
                ),

            "official_v1_4_sha256":
                sha256_file(
                    evidence_path(
                        SOURCE_ROLE_PATH,
                        evidence_index,
                    )
                ),

            "evidence_manifest_path":
                str(
                    EVIDENCE_MANIFEST_PATH
                ),

            "evidence_manifest_sha256":
                sha256_file(
                    repo_root()
                    / EVIDENCE_MANIFEST_PATH
                ),

            "evidence_count":
                evidence_manifest[
                    "evidence_count"
                ],

            "tranche_c_path":
                str(
                    TRANCHE_C_PATH
                ),

            "tranche_c_sha256":
                sha256_file(
                    repo_root()
                    / TRANCHE_C_PATH
                ),

            "tranche_c_pass_b2_sha256":
                tranche_c_payload[
                    "pass_b2_sha256"
                ],

            "role_contract_sha256":
                role_contract[
                    "role_contract_sha256"
                ],
        },

        "tranche_d_contract": {
            "requested_units":
                sorted(
                    TRANCHE_D_IDS
                ),

            "resolved_units":
                sorted(
                    TRANCHE_D_IDS
                ),

            "historical_epoch_preserved":
                True,

            "cross_epoch_ranking":
                False,

            "model_refit":
                False,

            "threshold_fitting":
                False,

            "settlement_recalculation":
                False,

            "predecessor_source":
                "FROZEN_TRANCHE_C_ARTIFACT",

            "predecessor_units_carried_forward":
                len(
                    reports
                )
                - len(
                    TRANCHE_D_IDS
                ),

            "predecessor_adapters_executed":
                False,
        },

        "comparability": {
            "arena_v1_development":
                arena_comparison,

            "specialist_fp4a_development_2025": {
                "members": [
                    "M2B",
                    "M3B",
                    "M4",
                    "M5",
                    "M6",
                ],

                "comparison_status":
                    "AUTHORITATIVE_IDENTICAL_SEGMENT",

                "report_path":
                    SPECIALIST_REPORT,

                "report_sha256":
                    sha256_file(
                        evidence_path(
                            SPECIALIST_REPORT,
                            evidence_index,
                        )
                    ),

                "prediction_path":
                    SPECIALIST_PREDICTIONS,

                "prediction_sha256":
                    sha256_file(
                        evidence_path(
                            SPECIALIST_PREDICTIONS,
                            evidence_index,
                        )
                    ),

                "models":
                    specialist_matrix,
            },

            "archive_holdout_2026": {
                "members": [
                    "M2B",
                    "M3B",
                    "M4",
                ],

                "comparison_status":
                    "AUTHORITATIVE_FROZEN_HOLDOUT",

                "final_prospective_validation":
                    False,

                "report_path":
                    ARCHIVE_HOLDOUT_REPORT,

                "report_sha256":
                    sha256_file(
                        evidence_path(
                            ARCHIVE_HOLDOUT_REPORT,
                            evidence_index,
                        )
                    ),

                "models":
                    archive_matrix,
            },

            "m8_time_validation": {
                "members": [
                    "M8",
                ],

                "comparison_status":
                    "SEPARATE_META_MODEL_EPOCH",

                "cross_epoch_ranking_allowed":
                    False,
            },
        },

        "summary": {
            "analysis_units":
                len(
                    reports
                ),

            "typed_ready":
                len(
                    typed
                ),

            "non_predictive_ready":
                len(
                    non_predictive
                ),

            "zero_settled":
                len(
                    zero
                ),

            "needs_typed_adapter":
                len(
                    backlog
                ),

            "tranche_d_requested":
                len(
                    TRANCHE_D_IDS
                ),

            "tranche_d_resolved":
                len(
                    TRANCHE_D_IDS
                ),

            "state_counts":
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
        },

        "units":
            reports,

        "adapter_backlog":
            sorted(
                backlog
            ),

        "zero_settled":
            sorted(
                zero
            ),

        "scientific_guard": {
            "roles_respected":
                True,

            "historical_epochs_preserved":
                True,

            "cross_epoch_ranking_performed":
                False,

            "model_training":
                False,

            "predecessor_rows_recomputed":
                False,

            "predecessor_adapters_executed":
                False,

            "model_fitting":
                False,

            "settlement_recalculation":
                False,

            "thresholds_fitted":
                False,

            "roi_invented_without_odds":
                False,

            "scientific_status_changed":
                False,

            "evidence_registry_changed":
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
        "pass_b2_sha256"
    ] = sha256_payload(
        unsigned
    )

    return payload


def text_report(
    payload,
):
    summary = payload[
        "summary"
    ]

    by_id = {
        row[
            "analysis_unit_id"
        ]:
            row
        for row in payload[
            "units"
        ]
    }

    lines = [
        "=" * 154,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TRANCHE D / HISTORICAL 1X2 MODEL LINEAGE",
        "=" * 154,
        (
            "NO REFIT / HISTORICAL EPOCH PRESERVATION / "
            "NO CROSS-EPOCH RANKING"
        ),
        "",
        (
            "Pass B.2 SHA256: "
            + payload[
                "pass_b2_sha256"
            ]
        ),
        (
            "Analysis units: "
            f"{summary['analysis_units']}"
        ),
        (
            "Typed ready: "
            f"{summary['typed_ready']}"
        ),
        (
            "Non-predictive: "
            f"{summary['non_predictive_ready']}"
        ),
        (
            "Needs adapter: "
            f"{summary['needs_typed_adapter']}"
        ),
        "",
        "LINEAGE",
        "-" * 154,
    ]

    for identifier in (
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
    ):

        row = by_id[
            identifier
        ]

        lineage = row[
            "metrics"
        ][
            "lineage"
        ]

        epoch = row[
            "metrics"
        ][
            "primary_epoch"
        ]

        universe = epoch[
            "prediction_universe"
        ]

        lines.append(
            f"{identifier:<5}"
            f"{lineage['architecture']:<28}"
            f"{epoch['epoch']:<34}"
            f"N={universe['row_count']:<7}"
            f" ID_SHA={str(universe['identity_sha256'])[:12]}"
        )

    arena = payload[
        "comparability"
    ][
        "arena_v1_development"
    ]

    lines.extend([
        "",
        "COMPARABILITY",
        "-" * 154,
        (
            "Arena v1 development: "
            + arena[
                "comparison_status"
            ]
        ),
        (
            "Specialist FP4A Development: "
            "AUTHORITATIVE_IDENTICAL_SEGMENT"
        ),
        (
            "Archive Holdout M2B/M3B/M4: "
            "AUTHORITATIVE_FROZEN_HOLDOUT"
        ),
        (
            "M8: SEPARATE_META_MODEL_EPOCH"
        ),
        "",
        "SCIENTIFIC GUARD",
        "-" * 154,
        "NO training.",
        "NO refit.",
        "NO threshold fitting.",
        "NO settlement recalculation.",
        "NO cross-epoch ranking.",
        "NO invented ROI.",
        "NO scientific status changes.",
        "NO product changes.",
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


def write_tranche_d_report(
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
        / "typed_performance.json"
    )

    text_path = (
        root
        / "typed_performance.txt"
    )

    backlog_path = (
        root
        / "typed_adapter_backlog.json"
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
            {
                "needs_typed_adapter":
                    payload[
                        "adapter_backlog"
                    ],

                "zero_settled":
                    payload[
                        "zero_settled"
                    ],
            },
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
