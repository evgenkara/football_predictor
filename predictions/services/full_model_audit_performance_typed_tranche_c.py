from __future__ import annotations

import gzip
import hashlib
import io
import json
import math
import re

from collections import Counter
from datetime import datetime
from datetime import timezone as dt_timezone
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.core.management import call_command

from predictions.services.full_model_audit_performance_typed import (
    NEEDS_TYPED_ADAPTER,
    NON_PREDICTIVE_READY,
    TYPED_READY,
    ZERO_SETTLED,
    audit_unit as tranche_b_audit_unit,
    binary_probability_metrics,
    load_role_contract,
)


SCHEMA_VERSION = (
    "magicscore_full_model_audit_pass_b2_typed_v3"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_PASS_B2"
)

PASS_NAME = (
    "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_C"
)

OUTPUT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_c"
)

SOURCE_ROLE_PATH = Path(
    "artifacts/audits/"
    "full_model_audit_v1_4/"
    "pass_a_roles/"
    "unit_roles.json"
)

TRANCHE_B_PATH = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_b2_typed_tranche_b/"
    "typed_performance.json"
)


TRANCHE_C_IDS = {
    "MSX060",
    "MSX065",
    "MSX6570",
    "MSX6570D",
    "REGIME_ROUTER_M11",
    "ASIAN_HANDICAP_M18",
    "TEAM_TOTALS_M19",
    "V092",
}


EXPRESS_IDENTITIES = {
    "MSX060":
        "express_1x2_shadow_060_v1",

    "MSX065":
        "express_1x2_shadow_065_v1",

    "MSX6570":
        "express_1x2_shadow_065_070_v1",

    "MSX6570D":
        "express_1x2_shadow_065_070_draw027_v1",
}


V092_REPORT_PATH = (
    "artifacts/magicscore_v092_benchmark.json"
)

V092_TEXT_PATH = (
    "artifacts/magicscore_v092_benchmark.txt"
)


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


def read_jsonl_gz(
    relative_path,
):
    path = (
        repo_root()
        / relative_path
    )

    rows = []

    with gzip.open(
        path,
        "rt",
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
                row = json.loads(
                    line
                )

            except Exception as exc:
                raise RuntimeError(
                    f"Invalid JSONL {path}:{lineno}"
                ) from exc

            if isinstance(
                row,
                dict,
            ):
                rows.append(
                    row
                )

    return rows


def count_jsonl_gz(
    relative_path,
):
    path = (
        repo_root()
        / relative_path
    )

    count = 0

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as handle:

        for line in handle:

            if line.strip():
                count += 1

    return count


# ============================================================
# EXPRESS MSX
# ============================================================

@lru_cache(
    maxsize=1
)
def express_report_output():
    stream = io.StringIO()

    call_command(
        "report_magicscore_express_shadow",
        stdout=stream,
    )

    return stream.getvalue()


def percent_value(
    text,
):
    return float(
        text
    ) / 100.0


def extract_express_section(
    output,
    strategy,
    long_identity,
):
    lines = output.splitlines()

    header_pattern = re.compile(
        rf"^{re.escape(strategy)}\s*\|\s*"
        rf"{re.escape(long_identity)}\s*$"
    )

    any_strategy_pattern = re.compile(
        r"^MSX(?:060|065|6570|6570D)\s*\|"
    )

    start = None

    for index, line in enumerate(
        lines
    ):

        if header_pattern.match(
            line.strip()
        ):
            start = index
            break

    if start is None:
        return None

    end = len(
        lines
    )

    for index in range(
        start + 1,
        len(
            lines
        ),
    ):

        if any_strategy_pattern.match(
            lines[
                index
            ].strip()
        ):
            end = index
            break

    return lines[
        start:end
    ]


def parse_express_section(
    section,
):
    text = "\n".join(
        section
    )

    total_match = re.search(
        r"^total:\s*(\d+)\s*"
        r"\|\s*pending:\s*(\d+)\s*"
        r"\|\s*settled:\s*(\d+)\s*"
        r"\|\s*void:\s*(\d+)\s*"
        r"\|\s*invalid:\s*(\d+)\s*$",
        text,
        re.MULTILINE,
    )

    wins_match = re.search(
        r"^wins:\s*(\d+)\s*"
        r"\|\s*losses:\s*(\d+)\s*$",
        text,
        re.MULTILINE,
    )

    hit_match = re.search(
        r"^hit rate:\s*"
        r"([-+]?\d+(?:\.\d+)?)%\s*$",
        text,
        re.MULTILINE,
    )

    odds_match = re.search(
        r"^avg settled odds:\s*"
        r"([-+]?\d+(?:\.\d+)?)\s*$",
        text,
        re.MULTILINE,
    )

    profit_match = re.search(
        r"^profit:\s*"
        r"([-+]?\d+(?:\.\d+)?)u\s*$",
        text,
        re.MULTILINE,
    )

    roi_match = re.search(
        r"^ROI:\s*"
        r"([-+]?\d+(?:\.\d+)?)%\s*$",
        text,
        re.MULTILINE,
    )

    max_dd_match = re.search(
        r"^max drawdown:\s*"
        r"([-+]?\d+(?:\.\d+)?)u\s*$",
        text,
        re.MULTILINE,
    )

    streak_match = re.search(
        r"^longest losing streak:\s*(\d+)\s*$",
        text,
        re.MULTILINE,
    )

    all_odds_match = re.search(
        r"^avg odds all frozen picks:\s*"
        r"([-+]?\d+(?:\.\d+)?)\s*$",
        text,
        re.MULTILINE,
    )

    required = (
        total_match,
        wins_match,
        hit_match,
        odds_match,
        profit_match,
        roi_match,
    )

    if not all(
        required
    ):
        return None

    total_n = int(
        total_match.group(
            1
        )
    )

    pending_n = int(
        total_match.group(
            2
        )
    )

    settled_n = int(
        total_match.group(
            3
        )
    )

    void_n = int(
        total_match.group(
            4
        )
    )

    invalid_n = int(
        total_match.group(
            5
        )
    )

    wins = int(
        wins_match.group(
            1
        )
    )

    losses = int(
        wins_match.group(
            2
        )
    )

    if (
        wins
        + losses
        != settled_n
    ):
        raise RuntimeError(
            "Express report invariant failed: "
            f"wins+losses={wins + losses}, "
            f"settled={settled_n}"
        )

    if (
        pending_n
        + settled_n
        + void_n
        + invalid_n
        != total_n
    ):
        raise RuntimeError(
            "Express report total invariant failed"
        )

    hit_rate = percent_value(
        hit_match.group(
            1
        )
    )

    if settled_n:

        calculated = (
            wins
            / settled_n
        )

        if abs(
            calculated
            - hit_rate
        ) > 0.001:

            raise RuntimeError(
                "Express displayed hit rate "
                "does not match wins/settled"
            )

    return {
        "total_n":
            total_n,

        "pending_n":
            pending_n,

        "settled_n":
            settled_n,

        "void_n":
            void_n,

        "invalid_n":
            invalid_n,

        "wins":
            wins,

        "losses":
            losses,

        "parlay_hit_rate":
            hit_rate,

        "average_combined_odds":
            float(
                odds_match.group(
                    1
                )
            ),

        "profit_units":
            float(
                profit_match.group(
                    1
                )
            ),

        "flat_stake_roi":
            percent_value(
                roi_match.group(
                    1
                )
            ),

        "max_drawdown_units":
            (
                float(
                    max_dd_match.group(
                        1
                    )
                )
                if max_dd_match
                else None
            ),

        "longest_losing_streak":
            (
                int(
                    streak_match.group(
                        1
                    )
                )
                if streak_match
                else None
            ),

        "average_odds_all_frozen":
            (
                float(
                    all_odds_match.group(
                        1
                    )
                )
                if all_odds_match
                else None
            ),
    }


def adapt_express_strategy(
    strategy,
):
    long_identity = (
        EXPRESS_IDENTITIES[
            strategy
        ]
    )

    output = (
        express_report_output()
    )

    section = (
        extract_express_section(
            output,
            strategy,
            long_identity,
        )
    )

    if section is None:

        return {
            "state":
                NEEDS_TYPED_ADAPTER,

            "adapter":
                "EXPRESS_SHADOW_CANONICAL_REPORT",

            "metric_family":
                "EXPRESS_PARLAY_PERFORMANCE",

            "metrics": {},

            "evidence": {
                "command":
                    "report_magicscore_express_shadow",

                "strategy_found":
                    False,

                "report_sha256":
                    hashlib.sha256(
                        output.encode(
                            "utf-8"
                        )
                    ).hexdigest(),
            },
        }

    parsed = (
        parse_express_section(
            section
        )
    )

    if parsed is None:

        return {
            "state":
                NEEDS_TYPED_ADAPTER,

            "adapter":
                "EXPRESS_SHADOW_CANONICAL_REPORT",

            "metric_family":
                "EXPRESS_PARLAY_PERFORMANCE",

            "metrics": {},

            "evidence": {
                "command":
                    "report_magicscore_express_shadow",

                "strategy_found":
                    True,

                "raw_section":
                    section,
            },

            "notes": [
                (
                    "Strategy exists, but canonical report "
                    "format could not be parsed safely."
                )
            ],
        }

    return {
        "state":
            (
                TYPED_READY
                if parsed[
                    "settled_n"
                ]
                > 0
                else ZERO_SETTLED
            ),

        "adapter":
            "EXPRESS_SHADOW_CANONICAL_REPORT",

        "metric_family":
            "EXPRESS_PARLAY_PERFORMANCE",

        "metrics": {
            "strategy":
                strategy,

            "long_identity":
                long_identity,

            **parsed,

            "observation_unit":
                "EXPRESS_BET",

            "single_leg_accuracy_used":
                False,

            "leg_dependency_available":
                False,

            "leg_dependency":
                None,
        },

        "evidence": {
            "command":
                "report_magicscore_express_shadow",

            "raw_section":
                section,

            "report_sha256":
                hashlib.sha256(
                    output.encode(
                        "utf-8"
                    )
                ).hexdigest(),
        },

        "notes": [
            (
                "N, hit rate and ROI are defined at "
                "whole-express level."
            ),
            (
                "No leg-dependency statistic is inferred "
                "from unavailable paired-leg evidence."
            ),
        ],
    }


def adapt_msx060():
    return adapt_express_strategy(
        "MSX060"
    )


def adapt_msx065():
    return adapt_express_strategy(
        "MSX065"
    )


def adapt_msx6570():
    return adapt_express_strategy(
        "MSX6570"
    )


def adapt_msx6570d():
    return adapt_express_strategy(
        "MSX6570D"
    )


# ============================================================
# M11
# ============================================================

def first_existing_field(
    rows,
    aliases,
):
    for alias in aliases:

        if any(
            alias in row
            for row in rows
        ):
            return alias

    return None


def adapt_m11():
    report_path = (
        "artifacts/model_arena/"
        "regime_router_m11_v1/"
        "m11_time_validation.json"
    )

    rows_path = (
        "artifacts/model_arena/"
        "regime_router_m11_v1/"
        "m11_time_validation_predictions.jsonl.gz"
    )

    report = load_json(
        report_path
    )

    rows = read_jsonl_gz(
        rows_path
    )

    aliases = {
        "M11_DYNAMIC": (
            "dynamic_probability",
            "dynamic_p",
            "p_dynamic",
        ),

        "M11_STATIC": (
            "static_probability",
            "static_p",
            "p_static",
        ),

        "M10R": (
            "m10r_probability",
            "m10r_p",
        ),

        "M7R": (
            "m7r_probability",
            "m7r_p",
        ),

        "MARKET": (
            "market_probability",
            "market_p",
        ),

        "EQUAL_AVG": (
            "equal_avg_probability",
            "equal_probability",
            "equal_avg_p",
        ),
    }

    quality = {}

    resolved_fields = {}

    for label, candidates in (
        aliases.items()
    ):

        field = first_existing_field(
            rows,
            candidates,
        )

        if field is None:
            continue

        resolved_fields[
            label
        ] = field

        quality[
            label
        ] = binary_probability_metrics([
            (
                row.get(
                    field
                ),
                row.get(
                    "hit"
                ),
            )
            for row in rows
        ])

    if (
        "M11_DYNAMIC"
        not in quality
        or "MARKET"
        not in quality
    ):
        raise RuntimeError(
            "M11 required probability fields "
            "could not be resolved"
        )

    unique_matches = {
        row.get(
            "match_id"
        )
        for row in rows
        if row.get(
            "match_id"
        )
        is not None
    }

    return {
        "state":
            (
                TYPED_READY
                if quality[
                    "M11_DYNAMIC"
                ][
                    "n"
                ]
                > 0
                else ZERO_SETTLED
            ),

        "adapter":
            "M11_TIME_VALIDATION_REPORT",

        "metric_family":
            "REGIME_ROUTER_TIME_VALIDATION",

        "metrics": {
            "prediction_rows":
                len(
                    rows
                ),

            "unique_matches":
                len(
                    unique_matches
                ),

            "resolved_probability_fields":
                resolved_fields,

            "probability_quality":
                quality,

            "canonical_report":
                report,

            "new_router_threshold_fitted":
                False,

            "selection_threshold_recomputed":
                False,
        },

        "evidence": {
            "report_file":
                report_path,

            "prediction_file":
                rows_path,

            "report_sha256":
                sha256_file(
                    repo_root()
                    / report_path
                ),

            "report_is_authoritative":
                True,
        },
    }


# ============================================================
# M18 / M19
# ============================================================

def historical_model_audit_adapter(
    *,
    adapter_name,
    report_path,
    evaluated_path,
    benchmark_path=None,
):
    report = load_json(
        report_path
    )

    if not isinstance(
        report,
        dict,
    ) or not report:

        raise RuntimeError(
            f"Empty canonical audit: {report_path}"
        )

    evaluated_n = count_jsonl_gz(
        evaluated_path
    )

    benchmark_n = (
        count_jsonl_gz(
            benchmark_path
        )
        if benchmark_path
        else None
    )

    return {
        "state":
            TYPED_READY,

        "adapter":
            adapter_name,

        "metric_family":
            "CANONICAL_HISTORICAL_MODEL_AUDIT",

        "metrics": {
            "canonical_audit":
                report,

            "evaluated_candidate_rows":
                evaluated_n,

            "market_benchmark_rows":
                benchmark_n,

            "reported_verdict":
                (
                    report.get(
                        "verdict"
                    )
                    or report.get(
                        "decision"
                    )
                    or report.get(
                        "status"
                    )
                ),

            "prospective_relabelled":
                False,
        },

        "evidence": {
            "report_file":
                report_path,

            "report_sha256":
                sha256_file(
                    repo_root()
                    / report_path
                ),

            "evaluated_candidates_file":
                evaluated_path,

            "market_benchmark_file":
                benchmark_path,

            "report_is_authoritative":
                True,
        },
    }


def adapt_m18():
    return historical_model_audit_adapter(
        adapter_name=(
            "M18_CANONICAL_AUDIT"
        ),
        report_path=(
            "artifacts/model_arena/"
            "asian_handicap_m18_v1/"
            "audit.json"
        ),
        evaluated_path=(
            "artifacts/model_arena/"
            "asian_handicap_m18_v1/"
            "evaluated_candidates.jsonl.gz"
        ),
    )


def adapt_m19():
    return historical_model_audit_adapter(
        adapter_name=(
            "M19_CANONICAL_AUDIT"
        ),
        report_path=(
            "artifacts/model_arena/"
            "team_totals_m19_v1/"
            "audit.json"
        ),
        evaluated_path=(
            "artifacts/model_arena/"
            "team_totals_m19_v1/"
            "evaluated_candidates.jsonl.gz"
        ),
        benchmark_path=(
            "artifacts/model_arena/"
            "team_totals_m19_v1/"
            "market_benchmark.jsonl.gz"
        ),
    )


# ============================================================
# V092 — IMMUTABLE HISTORICAL BENCHMARK
# ============================================================

def adapt_v092():
    report = load_json(
        V092_REPORT_PATH
    )

    if report.get(
        "candidate_id"
    ) != "V092-B":

        raise RuntimeError(
            "Unexpected V092 benchmark candidate"
        )

    if report.get(
        "development_end"
    ) != "2026-09-18T00:00:00+00:00":

        raise RuntimeError(
            "Unexpected V092 development boundary"
        )

    development = report[
        "development"
    ]

    holdout = report[
        "holdout"
    ]

    return {
        "state":
            TYPED_READY,

        "adapter":
            "V092_IMMUTABLE_BENCHMARK_ARTIFACT",

        "metric_family":
            "BENCHMARK_MODEL_COMPARISON",

        "metrics": {
            "candidate_id":
                report[
                    "candidate_id"
                ],

            "verdict":
                report.get(
                    "verdict"
                ),

            "fit_cutoff":
                report.get(
                    "fit_cutoff"
                ),

            "development_end":
                report.get(
                    "development_end"
                ),

            "candidate_parameters":
                report.get(
                    "candidate_parameters"
                ),

            "snapshots_available":
                report.get(
                    "snapshots_available"
                ),

            "omitted":
                report.get(
                    "omitted"
                ),

            "late_out_of_order_team_rows_skipped":
                report.get(
                    "late_out_of_order_team_rows_skipped"
                ),

            "holdout_gain_outside_tiny_confidence_bands":
                report.get(
                    "holdout_gain_outside_tiny_confidence_bands"
                ),

            "development":
                development,

            "holdout":
                holdout,

            "benchmark_only":
                True,

            "prospective_product_evidence":
                False,
        },

        "evidence": {
            "json_file":
                V092_REPORT_PATH,

            "json_sha256":
                sha256_file(
                    repo_root()
                    / V092_REPORT_PATH
                ),

            "text_file":
                V092_TEXT_PATH,

            "text_sha256":
                sha256_file(
                    repo_root()
                    / V092_TEXT_PATH
                ),

            "historical_command_contract": {
                "artifact_dir":
                    (
                        "artifacts/research/"
                        "magicscore_v092_form60_elo180_ad180"
                    ),

                "baseline_dir":
                    (
                        "artifacts/production/"
                        "magicscore_1x2_v0.9.1_"
                        "20260915T004255+0300"
                    ),

                "development_end":
                    "2026-09-18T00:00:00+00:00",

                "output_json":
                    V092_REPORT_PATH,
            },

            "benchmark_rerun":
                False,

            "artifact_is_authoritative":
                True,
        },

        "notes": [
            (
                "Existing historical benchmark artifact "
                "is consumed directly."
            ),
            (
                "Full Audit does not rerun V092 after "
                "holdout evidence has been observed."
            ),
        ],
    }


TRANCHE_C_ADAPTERS = {
    "MSX060":
        adapt_msx060,

    "MSX065":
        adapt_msx065,

    "MSX6570":
        adapt_msx6570,

    "MSX6570D":
        adapt_msx6570d,

    "REGIME_ROUTER_M11":
        adapt_m11,

    "ASIAN_HANDICAP_M18":
        adapt_m18,

    "TEAM_TOTALS_M19":
        adapt_m19,

    "V092":
        adapt_v092,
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
):
    identifier = unit[
        "analysis_unit_id"
    ]

    adapter = (
        TRANCHE_C_ADAPTERS.get(
            identifier
        )
    )

    if adapter is None:
        return tranche_b_audit_unit(
            unit
        )

    return wrap_result(
        unit,
        adapter(),
    )


def build_tranche_c_audit():
    role_contract = (
        load_role_contract()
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

    reports = [
        audit_unit(
            unit
        )
        for unit in units
    ]

    by_id = {
        row[
            "analysis_unit_id"
        ]:
            row
        for row in reports
    }

    missing = (
        TRANCHE_C_IDS
        - set(
            by_id
        )
    )

    if missing:

        raise RuntimeError(
            "Missing Tranche C units: "
            f"{sorted(missing)}"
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

    c_states = {
        identifier:
            by_id[
                identifier
            ][
                "state"
            ]
        for identifier in sorted(
            TRANCHE_C_IDS
        )
    }

    c_resolved = [
        identifier
        for identifier, state
        in c_states.items()
        if state in {
            TYPED_READY,
            ZERO_SETTLED,
        }
    ]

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

            "official_v1_4_path":
                str(
                    SOURCE_ROLE_PATH
                ),

            "official_v1_4_sha256":
                sha256_file(
                    repo_root()
                    / SOURCE_ROLE_PATH
                ),

            "tranche_b_path":
                str(
                    TRANCHE_B_PATH
                ),

            "tranche_b_sha256":
                sha256_file(
                    repo_root()
                    / TRANCHE_B_PATH
                ),

            "role_contract_sha256":
                role_contract[
                    "role_contract_sha256"
                ],
        },

        "tranche_c_contract": {
            "requested_units":
                sorted(
                    TRANCHE_C_IDS
                ),

            "resolved_units":
                sorted(
                    c_resolved
                ),

            "states":
                c_states,

            "express_observation_unit":
                "EXPRESS_BET",

            "express_leg_accuracy_substituted":
                False,

            "express_leg_dependency_inferred":
                False,

            "v092_benchmark_rerun":
                False,

            "historical_evidence_relabelled_prospective":
                False,

            "thresholds_fitted":
                False,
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

            "needs_typed_adapter":
                len(
                    backlog
                ),

            "zero_settled":
                len(
                    zero
                ),

            "tranche_c_requested":
                len(
                    TRANCHE_C_IDS
                ),

            "tranche_c_resolved":
                len(
                    c_resolved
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

            "express_parlay_unit_respected":
                True,

            "express_single_leg_accuracy_not_substituted":
                True,

            "express_leg_dependency_not_inferred":
                True,

            "historical_epochs_preserved":
                True,

            "v092_benchmark_rerun":
                False,

            "v092_benchmark_not_product_evidence":
                True,

            "cross_unit_accuracy_calculated":
                False,

            "cross_market_pooling":
                False,

            "thresholds_fitted":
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
        "=" * 150,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TYPED PERFORMANCE ADAPTERS / TRANCHE C",
        "=" * 150,
        (
            "EXPRESS PARLAY SEMANTICS / IMMUTABLE V092 "
            "BENCHMARK / HISTORICAL EPOCH PRESERVATION"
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
            "Non-predictive ready: "
            f"{summary['non_predictive_ready']}"
        ),
        (
            "Zero settled: "
            f"{summary['zero_settled']}"
        ),
        (
            "Needs typed adapter: "
            f"{summary['needs_typed_adapter']}"
        ),
        (
            "Tranche C resolved: "
            f"{summary['tranche_c_resolved']}"
            "/"
            f"{summary['tranche_c_requested']}"
        ),
        "",
        "TRANCHE C BOARD",
        "-" * 150,
    ]

    for identifier in sorted(
        TRANCHE_C_IDS
    ):

        row = by_id[
            identifier
        ]

        lines.append(
            f"{identifier:<48}"
            f"{row['state']:<24}"
            f"{str(row['adapter'] or '-'):<38}"
            f"{row['metric_family']}"
        )

    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 150,
        "Express observation unit = whole express bet.",
        "Single-leg accuracy is not substituted.",
        "Leg dependence is not inferred.",
        "V092 benchmark is NOT rerun.",
        "Historical evidence epochs are preserved.",
        "No thresholds fitted.",
        "No scientific status changed.",
        "No product policy changed.",
        "No automatic promotion.",
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


def write_tranche_c_report(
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
