from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess

from collections import Counter, defaultdict
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings


SCHEMA_VERSION = (
    "magicscore_full_model_audit_v1_pass_a"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_V1"
)

PASS_NAME = (
    "PASS_A_INVENTORY_CONTRACT"
)


# ============================================================
# DISCOVERY CONTRACT
# ============================================================

MODEL_ARENA_ROOT = (
    "predictions/services/model_arena"
)

SERVICE_ROOT = (
    "predictions/services"
)

COMMAND_ROOT = (
    "predictions/management/commands"
)

SCRIPT_ROOT = (
    "scripts"
)

ARTIFACT_ROOTS = (
    "artifacts/model_arena",
    "artifacts/product",
)


SOURCE_NAME_KEYWORDS = (
    "model",
    "arena",
    "shadow",
    "router",
    "selector",
    "portfolio",
    "express",
    "predict",
    "fragility",
    "temporal",
    "btts",
    "total",
    "market",
    "official_pick",
    "candidate",
    "outcome",
)


COMMAND_NAME_KEYWORDS = (
    "arena",
    "shadow",
    "router",
    "selector",
    "portfolio",
    "express",
    "predict",
    "model",
    "candidate",
    "outcome",
    "audit",
)


IMPORTANT_CONSTANTS = {
    "EXPERIMENT",
    "EXPERIMENT_ID",
    "SCHEMA_VERSION",
    "MODEL_VERSION",
    "SELECTION_VERSION",
    "STRATEGY",
    "STRATEGY_ID",
}


DICT_KEY_CONSTANTS = {
    "STRATEGIES",
    "POLICIES",
    "GATES",
    "CHECKPOINTS",
}


# Examples:
#
# V091
# M7R
# M10R
# M13
# M13U
# M14
# M16G
# M17D
# MSX060
# MSX6570D
#
IDENTIFIER_RE = re.compile(
    r"\b("
    r"MSX\d+[A-Z0-9_]*"
    r"|V\d{3,4}[A-Z0-9_]*"
    r"|M\d{1,3}[A-Z0-9_]*"
    r")\b",
    re.IGNORECASE,
)


EXPRESS_STRATEGY_RE = re.compile(
    r"\b("
    r"MSX\d+[A-Z0-9_]*"
    r"|EXPRESS_[A-Z0-9_]+"
    r")\b",
    re.IGNORECASE,
)


AUDIT_REPORT_ROOT = Path(
    "artifacts/audits/"
    "full_model_audit_v1/"
    "pass_a"
)


# ============================================================
# GENERIC HELPERS
# ============================================================

def repo_root() -> Path:
    return Path(
        settings.BASE_DIR
    ).resolve()


def relative_path(
    path: Path,
) -> str:
    root = repo_root()

    try:
        return str(
            path.resolve().relative_to(
                root
            )
        )

    except ValueError:
        return str(
            path.resolve()
        )


def safe_read_text(
    path: Path,
) -> str:
    try:
        return path.read_text(
            encoding="utf-8"
        )

    except UnicodeDecodeError:
        return path.read_text(
            encoding="utf-8",
            errors="replace",
        )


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


def line_count(
    path: Path,
) -> int | None:
    try:
        count = 0

        with path.open(
            "rb"
        ) as handle:

            for _ in handle:
                count += 1

        return count

    except OSError:
        return None


def file_metadata(
    path: Path,
) -> dict:
    stat = path.stat()

    return {
        "path":
            relative_path(
                path
            ),

        "size_bytes":
            int(
                stat.st_size
            ),

        "mtime_utc":
            datetime.fromtimestamp(
                stat.st_mtime,
                tz=dt_timezone.utc,
            ).isoformat(),

        "sha256":
            sha256_file(
                path
            ),
    }


def git_output(
    *args,
) -> str:
    return subprocess.check_output(
        [
            "git",
            *args,
        ],
        cwd=repo_root(),
        text=True,
    ).strip()


def git_head() -> str:
    return git_output(
        "rev-parse",
        "HEAD",
    )


def git_branch() -> str:
    return git_output(
        "rev-parse",
        "--abbrev-ref",
        "HEAD",
    )


def git_status() -> list[str]:
    result = subprocess.check_output(
        [
            "git",
            "status",
            "--short",
        ],
        cwd=repo_root(),
        text=True,
    )

    return [
        line
        for line in result.splitlines()
        if line.strip()
    ]


def json_value(
    value,
):
    if value is None:
        return None

    if isinstance(
        value,
        (
            str,
            int,
            float,
            bool,
        ),
    ):
        return value

    if hasattr(
        value,
        "value",
    ):
        return value.value

    if isinstance(
        value,
        (
            tuple,
            list,
            set,
        ),
    ):
        return [
            json_value(
                item
            )
            for item in value
        ]

    return str(
        value
    )


# ============================================================
# IDENTIFIER DISCOVERY
# ============================================================

def identifiers_from_text(
    text: str,
) -> list[str]:
    return sorted({
        match.group(
            1
        ).upper()
        for match in IDENTIFIER_RE.finditer(
            text
        )
    })


def express_ids_from_text(
    text: str,
) -> list[str]:
    return sorted({
        match.group(
            1
        ).upper()
        for match in EXPRESS_STRATEGY_RE.finditer(
            text
        )
    })


def express_ids_from_name(
    value: str,
) -> list[str]:
    normalized = (
        value.upper()
        .replace(
            "-",
            "_",
        )
        .replace(
            ".",
            "_",
        )
    )

    return sorted({
        match.group(
            1
        ).upper()
        for match in EXPRESS_STRATEGY_RE.finditer(
            normalized
        )
    })


# ============================================================
# PYTHON METADATA
# ============================================================

def parse_python_metadata(
    path: Path,
) -> dict:
    text = safe_read_text(
        path
    )

    constants = {}
    dict_keys = {}

    parse_error = None

    try:
        tree = ast.parse(
            text,
            filename=str(
                path
            ),
        )

    except SyntaxError as exc:
        tree = None

        parse_error = str(
            exc
        )

    if tree is not None:

        for node in tree.body:

            if not isinstance(
                node,
                (
                    ast.Assign,
                    ast.AnnAssign,
                ),
            ):
                continue

            if isinstance(
                node,
                ast.Assign,
            ):
                targets = node.targets
                value = node.value

            else:
                targets = [
                    node.target
                ]
                value = node.value

            names = []

            for target in targets:

                if isinstance(
                    target,
                    ast.Name,
                ):
                    names.append(
                        target.id
                    )

            for name in names:

                if name in IMPORTANT_CONSTANTS:

                    try:
                        constants[
                            name
                        ] = ast.literal_eval(
                            value
                        )

                    except Exception:
                        constants[
                            name
                        ] = "<dynamic>"

                if (
                    name in DICT_KEY_CONSTANTS
                    and isinstance(
                        value,
                        ast.Dict,
                    )
                ):
                    keys = []

                    for key in value.keys:

                        try:
                            literal = ast.literal_eval(
                                key
                            )

                        except Exception:
                            continue

                        if isinstance(
                            literal,
                            (
                                str,
                                int,
                                float,
                            ),
                        ):
                            keys.append(
                                literal
                            )

                    dict_keys[
                        name
                    ] = keys

    return {
        **file_metadata(
            path
        ),

        "parse_error":
            parse_error,

        "constants":
            {
                key:
                    json_value(
                        value
                    )
                for key, value
                in sorted(
                    constants.items()
                )
            },

        "dict_keys":
            {
                key:
                    json_value(
                        value
                    )
                for key, value
                in sorted(
                    dict_keys.items()
                )
            },

        "identifiers":
            identifiers_from_text(
                text
            ),

        "express_strategy_ids":
            express_ids_from_text(
                text
            ),
    }


def should_include_service(
    path: Path,
) -> bool:
    if path.name == "__init__.py":
        return False

    relative = (
        relative_path(
            path
        )
        .replace(
            "\\",
            "/",
        )
    )

    if (
        "/model_arena/"
        in f"/{relative}"
    ):
        return True

    stem = path.stem.lower()

    if any(
        keyword in stem
        for keyword in SOURCE_NAME_KEYWORDS
    ):
        return True

    text = safe_read_text(
        path
    )

    if identifiers_from_text(
        text
    ):
        return True

    if express_ids_from_text(
        text
    ):
        return True

    return False


def discover_source_modules() -> list[dict]:
    root = repo_root()

    services = (
        root
        / SERVICE_ROOT
    )

    if not services.exists():
        return []

    paths = set()

    for path in services.rglob(
        "*.py"
    ):
        if should_include_service(
            path
        ):
            paths.add(
                path
            )

    return [
        parse_python_metadata(
            path
        )
        for path in sorted(
            paths
        )
    ]


def should_include_command(
    path: Path,
) -> bool:
    if path.name == "__init__.py":
        return False

    stem = path.stem.lower()

    if any(
        keyword in stem
        for keyword in COMMAND_NAME_KEYWORDS
    ):
        return True

    text = safe_read_text(
        path
    )

    if identifiers_from_text(
        text
    ):
        return True

    if express_ids_from_text(
        text
    ):
        return True

    return False


def discover_management_commands() -> list[dict]:
    root = (
        repo_root()
        / COMMAND_ROOT
    )

    if not root.exists():
        return []

    paths = []

    for path in root.glob(
        "*.py"
    ):

        if should_include_command(
            path
        ):
            paths.append(
                path
            )

    return [
        parse_python_metadata(
            path
        )
        for path in sorted(
            paths
        )
    ]


# ============================================================
# SHELL/SCRIPT DISCOVERY
# ============================================================

def discover_scripts() -> list[dict]:
    base = (
        repo_root()
        / SCRIPT_ROOT
    )

    if not base.exists():
        return []

    output = []

    for path in sorted(
        base.rglob(
            "*.sh"
        )
    ):
        text = safe_read_text(
            path
        )

        identifiers = (
            identifiers_from_text(
                text
            )
        )

        express_ids = (
            express_ids_from_text(
                text
            )
        )

        lower = path.name.lower()

        interesting = bool(
            identifiers
            or express_ids
            or any(
                keyword in lower
                for keyword in (
                    "arena",
                    "shadow",
                    "router",
                    "model",
                    "predict",
                    "candidate",
                )
            )
        )

        if not interesting:
            continue

        output.append({
            **file_metadata(
                path
            ),

            "identifiers":
                identifiers,

            "express_strategy_ids":
                express_ids,
        })

    return output


# ============================================================
# EVIDENCE REGISTRY
# ============================================================

def permission_payload(
    permissions,
) -> dict:
    names = (
        "research_analysis",
        "prospective_shadow",
        "selector_screening",
        "confirmatory_validation",
        "publication_veto",
        "product_router",
        "product_publish",
    )

    return {
        name:
            bool(
                getattr(
                    permissions,
                    name,
                    False,
                )
            )
        for name in names
    }


def discover_registry_entries() -> list[dict]:
    from predictions.services.evidence_registry import (
        REGISTRATIONS,
    )

    root = repo_root()

    output = []

    for item in REGISTRATIONS:

        artifact_dir_raw = getattr(
            item,
            "artifact_dir",
            None,
        )

        artifact_path = None

        if artifact_dir_raw:
            artifact_path = (
                root
                / "artifacts"
                / str(
                    artifact_dir_raw
                )
            )

        freeze_file = getattr(
            item,
            "freeze_file",
            None,
        )

        candidate_file = getattr(
            item,
            "candidate_file",
            None,
        )

        settlement_file = getattr(
            item,
            "settlement_file",
            None,
        )

        def child_metadata(
            filename,
        ):
            if (
                artifact_path is None
                or not filename
            ):
                return None

            path = (
                artifact_path
                / str(
                    filename
                )
            )

            payload = {
                "path":
                    relative_path(
                        path
                    ),

                "exists":
                    path.exists(),

                "size_bytes":
                    (
                        path.stat().st_size
                        if path.exists()
                        else None
                    ),
            }

            if (
                path.exists()
                and path.suffix.lower()
                == ".jsonl"
            ):
                payload[
                    "line_count"
                ] = line_count(
                    path
                )

            return payload

        permissions = getattr(
            item,
            "permissions",
            None,
        )

        output.append({
            "experiment_id":
                getattr(
                    item,
                    "experiment_id",
                    None,
                ),

            "display_name":
                getattr(
                    item,
                    "display_name",
                    None,
                ),

            "market":
                json_value(
                    getattr(
                        item,
                        "market",
                        None,
                    )
                ),

            "role":
                json_value(
                    getattr(
                        item,
                        "role",
                        None,
                    )
                ),

            "scientific_status":
                json_value(
                    getattr(
                        item,
                        "scientific_status",
                        None,
                    )
                ),

            "permissions":
                (
                    permission_payload(
                        permissions
                    )
                    if permissions
                    else {}
                ),

            "dependencies":
                json_value(
                    getattr(
                        item,
                        "dependencies",
                        ()
                    )
                ),

            "checkpoints":
                json_value(
                    getattr(
                        item,
                        "checkpoints",
                        ()
                    )
                ),

            "artifact_dir":
                (
                    relative_path(
                        artifact_path
                    )
                    if artifact_path
                    else None
                ),

            "artifact_dir_exists":
                (
                    artifact_path.exists()
                    if artifact_path
                    else False
                ),

            "freeze":
                child_metadata(
                    freeze_file
                ),

            "candidate_ledger":
                child_metadata(
                    candidate_file
                ),

            "settlement_ledger":
                child_metadata(
                    settlement_file
                ),

            "notes":
                getattr(
                    item,
                    "notes",
                    None,
                ),
        })

    return sorted(
        output,
        key=lambda row: (
            row[
                "experiment_id"
            ]
            or ""
        ),
    )


# ============================================================
# ARTIFACT DISCOVERY
# ============================================================

ARTIFACT_FILENAME_KEYWORDS = (
    "freeze",
    "candidate",
    "settlement",
    "report",
    "shadow",
    "arena",
    "selection",
    "evaluation",
    "snapshot",
    "result",
)


def interesting_artifact_file(
    path: Path,
) -> bool:
    if path.suffix.lower() not in {
        ".json",
        ".jsonl",
        ".txt",
        ".csv",
    }:
        return False

    name = path.name.lower()

    return any(
        keyword in name
        for keyword in ARTIFACT_FILENAME_KEYWORDS
    )


def freeze_metadata(
    path: Path,
) -> dict:
    row = file_metadata(
        path
    )

    row[
        "contract"
    ] = {}

    try:
        payload = json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )

    except Exception as exc:
        row[
            "parse_error"
        ] = str(
            exc
        )

        return row

    for key in (
        "sha256",
        "freeze_sha256",
        "frozen_at",
        "created_at",
        "source_commit",
        "experiment",
        "experiment_id",
        "schema_version",
        "scientific_status",
    ):

        if key in payload:
            row[
                "contract"
            ][
                key
            ] = json_value(
                payload[
                    key
                ]
            )

    return row


def artifact_file_metadata(
    path: Path,
) -> dict:
    name = path.name.lower()

    if (
        path.suffix.lower()
        == ".json"
        and "freeze" in name
    ):
        row = freeze_metadata(
            path
        )

    else:
        row = file_metadata(
            path
        )

    if (
        path.suffix.lower()
        == ".jsonl"
    ):
        row[
            "line_count"
        ] = line_count(
            path
        )

        row[
            "payload_parsed"
        ] = False

    return row


def discover_artifact_units() -> list[dict]:
    root = repo_root()

    unit_files = defaultdict(
        list
    )

    for artifact_root in ARTIFACT_ROOTS:

        base = (
            root
            / artifact_root
        )

        if not base.exists():
            continue

        for path in base.rglob(
            "*"
        ):

            if (
                not path.is_file()
                or not interesting_artifact_file(
                    path
                )
            ):
                continue

            unit_files[
                path.parent
            ].append(
                path
            )

    units = []

    for directory, paths in sorted(
        unit_files.items(),
        key=lambda item: str(
            item[
                0
            ]
        ),
    ):

        files = [
            artifact_file_metadata(
                path
            )
            for path in sorted(
                paths
            )
        ]

        filenames = [
            Path(
                row[
                    "path"
                ]
            ).name.lower()
            for row in files
        ]

        directory_text = (
            relative_path(
                directory
            )
        )

        artifact_identifiers = sorted(
            set(
                identifiers_from_text(
                    directory_text
                )
            )
        )

        express_ids = sorted(
            set(
                express_ids_from_name(
                    directory_text
                )
            )
        )

        units.append({
            "directory":
                directory_text,

            "identifiers":
                artifact_identifiers,

            "express_strategy_ids":
                express_ids,

            "freeze_files":
                sum(
                    (
                        "freeze" in name
                        and name.endswith(
                            ".json"
                        )
                    )
                    for name in filenames
                ),

            "candidate_ledgers":
                sum(
                    (
                        "candidate" in name
                        and name.endswith(
                            ".jsonl"
                        )
                    )
                    for name in filenames
                ),

            "settlement_ledgers":
                sum(
                    (
                        "settlement" in name
                        and name.endswith(
                            ".jsonl"
                        )
                    )
                    for name in filenames
                ),

            "files":
                files,
        })

    return units


# ============================================================
# SOURCE IDENTIFIER INDEX
# ============================================================

def build_identifier_index(
    *collections,
) -> dict[str, list[str]]:
    index = defaultdict(
        set
    )

    for collection in collections:

        for row in collection:

            source_path = (
                row.get(
                    "path"
                )
                or row.get(
                    "directory"
                )
                or "<unknown>"
            )

            for identifier in row.get(
                "identifiers",
                [],
            ):
                index[
                    identifier.upper()
                ].add(
                    source_path
                )

            for value in row.get(
                "constants",
                {},
            ).values():

                if not isinstance(
                    value,
                    str,
                ):
                    continue

                for identifier in identifiers_from_text(
                    value
                ):
                    index[
                        identifier.upper()
                    ].add(
                        source_path
                    )

    return {
        identifier:
            sorted(
                paths
            )
        for identifier, paths
        in sorted(
            index.items()
        )
    }


# ============================================================
# EXPRESS FAMILY
# ============================================================

def discover_express_family(
    source_modules,
    commands,
    scripts,
    artifact_units,
) -> list[dict]:
    found = defaultdict(
        lambda: {
            "source_files": set(),
            "command_files": set(),
            "script_files": set(),
            "artifact_units": set(),
        }
    )

    for row in source_modules:

        for strategy in row.get(
            "express_strategy_ids",
            [],
        ):
            found[
                strategy
            ][
                "source_files"
            ].add(
                row[
                    "path"
                ]
            )

    for row in commands:

        for strategy in row.get(
            "express_strategy_ids",
            [],
        ):
            found[
                strategy
            ][
                "command_files"
            ].add(
                row[
                    "path"
                ]
            )

    for row in scripts:

        for strategy in row.get(
            "express_strategy_ids",
            [],
        ):
            found[
                strategy
            ][
                "script_files"
            ].add(
                row[
                    "path"
                ]
            )

    for row in artifact_units:

        for strategy in row.get(
            "express_strategy_ids",
            [],
        ):
            found[
                strategy
            ][
                "artifact_units"
            ].add(
                row[
                    "directory"
                ]
            )

    return [
        {
            "strategy_id":
                strategy,

            "family":
                "EXPRESS",

            "source_files":
                sorted(
                    data[
                        "source_files"
                    ]
                ),

            "command_files":
                sorted(
                    data[
                        "command_files"
                    ]
                ),

            "script_files":
                sorted(
                    data[
                        "script_files"
                    ]
                ),

            "artifact_units":
                sorted(
                    data[
                        "artifact_units"
                    ]
                ),

            "full_audit_enrollment":
                "AUTO_DISCOVERED",
        }
        for strategy, data
        in sorted(
            found.items()
        )
    ]


# ============================================================
# REGISTRY ↔ SOURCE LINKS
# ============================================================

def build_cross_links(
    registry,
    source_index,
):
    links = []

    for item in registry:

        experiment = (
            item[
                "experiment_id"
            ]
            or ""
        )

        experiment_upper = (
            experiment.upper()
        )

        exact = source_index.get(
            experiment_upper,
            [],
        )

        related = set(
            exact
        )

        if not related:

            for identifier, paths in source_index.items():

                if (
                    identifier in experiment_upper
                    or experiment_upper
                    in identifier
                ):
                    related.update(
                        paths
                    )

        links.append({
            "experiment_id":
                experiment,

            "source_files":
                sorted(
                    related
                ),

            "source_link_status":
                (
                    "LINKED"
                    if related
                    else "NO_SOURCE_ID_MATCH"
                ),

            "artifact_status":
                (
                    "PRESENT"
                    if item[
                        "artifact_dir_exists"
                    ]
                    else "MISSING_OR_UNDECLARED"
                ),
        })

    return links


# ============================================================
# AUDIT WARNINGS
# ============================================================

def build_warnings(
    *,
    registry,
    express_family,
    cross_links,
    source_identifiers_without_registry,
):
    warnings = []

    for item in registry:

        freeze = item.get(
            "freeze"
        )

        if (
            freeze is not None
            and not freeze[
                "exists"
            ]
        ):
            warnings.append({
                "kind":
                    "REGISTRY_FREEZE_MISSING",

                "experiment_id":
                    item[
                        "experiment_id"
                    ],

                "path":
                    freeze[
                        "path"
                    ],
            })

        candidate = item.get(
            "candidate_ledger"
        )

        if (
            candidate is not None
            and not candidate[
                "exists"
            ]
        ):
            warnings.append({
                "kind":
                    "REGISTRY_CANDIDATE_LEDGER_MISSING",

                "experiment_id":
                    item[
                        "experiment_id"
                    ],

                "path":
                    candidate[
                        "path"
                    ],
            })

    for link in cross_links:

        if (
            link[
                "source_link_status"
            ]
            == "NO_SOURCE_ID_MATCH"
        ):
            warnings.append({
                "kind":
                    "REGISTRY_WITHOUT_SOURCE_ID_MATCH",

                "experiment_id":
                    link[
                        "experiment_id"
                    ],
            })

    if not express_family:
        warnings.append({
            "kind":
                "EXPRESS_FAMILY_NOT_DISCOVERED",

            "message":
                (
                    "No MSX*/EXPRESS_* strategy "
                    "identifier was discovered."
                ),
        })

    if source_identifiers_without_registry:
        warnings.append({
            "kind":
                "UNREGISTERED_SOURCE_IDENTIFIERS",

            "count":
                len(
                    source_identifiers_without_registry
                ),

            "classification":
                "NEEDS_CLASSIFICATION",
        })

    return warnings


# ============================================================
# MAIN INVENTORY
# ============================================================

def build_inventory() -> dict:
    source_modules = (
        discover_source_modules()
    )

    commands = (
        discover_management_commands()
    )

    scripts = (
        discover_scripts()
    )

    registry = (
        discover_registry_entries()
    )

    artifacts = (
        discover_artifact_units()
    )

    source_index = (
        build_identifier_index(
            source_modules,
            commands,
            scripts,
            artifacts,
        )
    )

    express_family = (
        discover_express_family(
            source_modules,
            commands,
            scripts,
            artifacts,
        )
    )

    cross_links = (
        build_cross_links(
            registry,
            source_index,
        )
    )

    registered_ids = {
        (
            row[
                "experiment_id"
            ]
            or ""
        ).upper()
        for row in registry
    }

    source_identifiers_without_registry = [
        identifier
        for identifier in source_index
        if identifier
        not in registered_ids
    ]

    warnings = (
        build_warnings(
            registry=registry,
            express_family=express_family,
            cross_links=cross_links,
            source_identifiers_without_registry=(
                source_identifiers_without_registry
            ),
        )
    )

    scientific_status_counts = Counter(
        row[
            "scientific_status"
        ]
        or "UNKNOWN"
        for row in registry
    )

    role_counts = Counter(
        row[
            "role"
        ]
        or "UNKNOWN"
        for row in registry
    )

    market_counts = Counter(
        row[
            "market"
        ]
        or "UNKNOWN"
        for row in registry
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

        "git": {
            "branch":
                git_branch(),

            "head":
                git_head(),

            "working_tree_status":
                git_status(),
        },

        "scientific_guard": {
            "database_mutated":
                False,

            "outcome_payload_interpreted":
                False,

            "settlement_payload_parsed":
                False,

            "accuracy_calculated":
                False,

            "roi_calculated":
                False,

            "threshold_fitted":
                False,

            "product_policy_changed":
                False,

            "artifact_bytes_hashed":
                True,

            "artifact_jsonl_line_counts_only":
                True,
        },

        "future_enrollment_contract": {
            "model_arena_modules":
                "AUTO_INCLUDE_ALL",

            "service_discovery":
                (
                    "NAME_KEYWORDS_OR_EXPERIMENT_IDENTIFIERS"
                ),

            "management_command_discovery":
                (
                    "NAME_KEYWORDS_OR_EXPERIMENT_IDENTIFIERS"
                ),

            "script_discovery":
                True,

            "artifact_roots":
                list(
                    ARTIFACT_ROOTS
                ),

            "express_family":
                "FIRST_CLASS_AUTO_DISCOVERY",

            "unregistered_behavior":
                (
                    "KEEP_VISIBLE_AND_FLAG_FOR_CLASSIFICATION"
                ),

            "rule":
                (
                    "New experiments must never disappear "
                    "from Full Audit merely because they "
                    "lack Evidence Registry registration."
                ),
        },

        "summary": {
            "registry_entries":
                len(
                    registry
                ),

            "source_modules":
                len(
                    source_modules
                ),

            "management_commands":
                len(
                    commands
                ),

            "scripts":
                len(
                    scripts
                ),

            "artifact_units":
                len(
                    artifacts
                ),

            "express_strategies":
                len(
                    express_family
                ),

            "source_identifiers":
                len(
                    source_index
                ),

            "source_identifiers_without_exact_registry":
                len(
                    source_identifiers_without_registry
                ),

            "warnings":
                len(
                    warnings
                ),

            "scientific_status_counts":
                dict(
                    sorted(
                        scientific_status_counts.items()
                    )
                ),

            "role_counts":
                dict(
                    sorted(
                        role_counts.items()
                    )
                ),

            "market_counts":
                dict(
                    sorted(
                        market_counts.items()
                    )
                ),
        },

        "registry":
            registry,

        "source_modules":
            source_modules,

        "management_commands":
            commands,

        "scripts":
            scripts,

        "source_identifier_index":
            source_index,

        "source_identifiers_without_exact_registry":
            source_identifiers_without_registry,

        "express_family":
            express_family,

        "artifact_units":
            artifacts,

        "cross_links":
            cross_links,

        "warnings":
            warnings,
    }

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
        "=" * 154,
        "MAGICSCORE FULL MODEL AUDIT v1",
        "PASS A — INVENTORY & CONTRACT AUDIT",
        "=" * 154,
        (
            "READ-ONLY SCIENTIFIC INVENTORY / "
            "NO ACCURACY / NO ROI / "
            "NO OUTCOME INTERPRETATION"
        ),
        "",
        (
            "Generated: "
            + payload[
                "generated_at"
            ]
        ),
        (
            "Git branch: "
            + payload[
                "git"
            ][
                "branch"
            ]
        ),
        (
            "Git head: "
            + payload[
                "git"
            ][
                "head"
            ]
        ),
        "",
        "SUMMARY",
        "-" * 154,
        (
            f"Evidence Registry entries: "
            f"{summary['registry_entries']}"
        ),
        (
            f"Discovered model/service modules: "
            f"{summary['source_modules']}"
        ),
        (
            f"Discovered management commands: "
            f"{summary['management_commands']}"
        ),
        (
            f"Discovered scripts: "
            f"{summary['scripts']}"
        ),
        (
            f"Discovered artifact units: "
            f"{summary['artifact_units']}"
        ),
        (
            f"Discovered EXPRESS strategies: "
            f"{summary['express_strategies']}"
        ),
        (
            f"Source experiment identifiers: "
            f"{summary['source_identifiers']}"
        ),
        (
            "Identifiers without exact Registry ID: "
            f"{summary['source_identifiers_without_exact_registry']}"
        ),
        (
            f"Audit warnings: "
            f"{summary['warnings']}"
        ),
        "",
        "SCIENTIFIC STATUS",
        "-" * 154,
    ]

    for key, value in (
        summary[
            "scientific_status_counts"
        ].items()
    ):
        lines.append(
            f"{key:<34} {value}"
        )

    lines.extend([
        "",
        "EVIDENCE REGISTRY",
        "-" * 154,
        (
            "ID                                  "
            "MARKET        ROLE                     "
            "STATUS                     "
            "ARTIFACT FREEZE CAND SETT PRODUCT"
        ),
    ])

    for row in payload[
        "registry"
    ]:

        permissions = row[
            "permissions"
        ]

        product = any(
            permissions.get(
                key,
                False,
            )
            for key in (
                "publication_veto",
                "product_router",
                "product_publish",
            )
        )

        lines.append(
            f"{(row['experiment_id'] or ''):<36} "
            f"{str(row['market'] or ''):<13} "
            f"{str(row['role'] or ''):<24} "
            f"{str(row['scientific_status'] or ''):<26} "
            f"{str(row['artifact_dir_exists']):<8} "
            f"{str((row['freeze'] or {}).get('exists')):<6} "
            f"{str((row['candidate_ledger'] or {}).get('exists')):<4} "
            f"{str((row['settlement_ledger'] or {}).get('exists')):<4} "
            f"{str(product)}"
        )

    lines.extend([
        "",
        "EXPRESS FAMILY",
        "-" * 154,
    ])

    if payload[
        "express_family"
    ]:

        for row in payload[
            "express_family"
        ]:

            lines.append(
                f"{row['strategy_id']:<24} "
                f"{row['full_audit_enrollment']:<18} "
                f"sources={len(row['source_files'])} "
                f"commands={len(row['command_files'])} "
                f"scripts={len(row['script_files'])} "
                f"artifacts={len(row['artifact_units'])}"
            )

            for source in row[
                "source_files"
            ]:
                lines.append(
                    f"    SOURCE   {source}"
                )

            for command in row[
                "command_files"
            ]:
                lines.append(
                    f"    COMMAND  {command}"
                )

            for script in row[
                "script_files"
            ]:
                lines.append(
                    f"    SCRIPT   {script}"
                )

            for artifact in row[
                "artifact_units"
            ]:
                lines.append(
                    f"    ARTIFACT {artifact}"
                )

    else:
        lines.append(
            "NO EXPRESS FAMILY DISCOVERED"
        )

    lines.extend([
        "",
        "REGISTRY ↔ SOURCE LINKS",
        "-" * 154,
    ])

    for row in payload[
        "cross_links"
    ]:

        lines.append(
            f"{row['experiment_id']:<38} "
            f"{row['source_link_status']:<24} "
            f"{row['artifact_status']:<24} "
            f"{','.join(row['source_files']) or '-'}"
        )

    lines.extend([
        "",
        "SOURCE IDENTIFIERS WITHOUT EXACT REGISTRY ID",
        "-" * 154,
    ])

    unregistered = payload[
        "source_identifiers_without_exact_registry"
    ]

    if unregistered:

        for identifier in unregistered:
            lines.append(
                f"{identifier:<24} "
                "NEEDS_CLASSIFICATION"
            )

    else:
        lines.append(
            "NONE"
        )

    lines.extend([
        "",
        "ARTIFACT UNITS",
        "-" * 154,
    ])

    for row in payload[
        "artifact_units"
    ]:

        lines.append(
            f"{row['directory']} "
            f"freeze={row['freeze_files']} "
            f"candidate={row['candidate_ledgers']} "
            f"settlement={row['settlement_ledgers']} "
            f"files={len(row['files'])}"
        )

    lines.extend([
        "",
        "WARNINGS",
        "-" * 154,
    ])

    if payload[
        "warnings"
    ]:

        for row in payload[
            "warnings"
        ]:
            lines.append(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )

    else:
        lines.append(
            "NONE"
        )

    lines.extend([
        "",
        "FUTURE MODEL ENROLLMENT CONTRACT",
        "-" * 154,
        (
            "1. Every predictions/services/model_arena/*.py "
            "experiment is automatically included."
        ),
        (
            "2. Shadow/router/selector/arena/express/"
            "portfolio/model services are automatically scanned."
        ),
        (
            "3. Matching management commands are automatically scanned."
        ),
        (
            "4. Research shell scripts are scanned for experiment IDs."
        ),
        (
            "5. Experiment artifacts under model_arena/product "
            "are automatically inventoried."
        ),
        (
            "6. Missing Evidence Registry registration does NOT hide "
            "a model: it becomes NEEDS_CLASSIFICATION."
        ),
        (
            "7. EXPRESS/MSX strategies are a first-class Full Audit family."
        ),
        "",
        "SCIENTIFIC GUARD",
        "-" * 154,
        "NO model outcome payload interpreted.",
        "NO settlement payload parsed.",
        "NO accuracy calculated.",
        "NO ROI calculated.",
        "NO thresholds fitted.",
        "NO product policy changed.",
    ])

    return (
        "\n".join(
            lines
        )
        + "\n"
    )


# ============================================================
# REPORT ARTIFACT
# ============================================================

def write_report(
    payload: dict,
) -> tuple[Path, Path]:
    root = (
        repo_root()
        / AUDIT_REPORT_ROOT
    )

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    json_path = (
        root
        / "inventory.json"
    )

    text_path = (
        root
        / "inventory.txt"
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
