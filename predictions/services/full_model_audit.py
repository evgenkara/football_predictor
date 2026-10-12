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
    "magicscore_full_model_audit_v1_1_pass_a"
)

AUDIT_VERSION = (
    "FULL_MODEL_AUDIT_V1_1"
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
    "full_model_audit_v1_1/"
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
# CANONICAL EXPERIMENT CATALOG v1.1
# ============================================================

CANONICAL_CLASS_PRIORITY = {
    "SOURCE_ONLY": 10,
    "EXPRESS_POLICY": 20,
    "ARTIFACT_BACKED": 30,
    "REGISTERED": 40,
}


STRICT_BASE_ID_RE = re.compile(
    r"^(?:"
    r"MSX\d+[A-Z]?"
    r"|V\d{3,4}"
    r"|M\d{1,3}[A-Z]?"
    r")$",
    re.IGNORECASE,
)


BASE_FAMILY_RE = re.compile(
    r"(?:^|_)("
    r"MSX\d+[A-Z]?"
    r"|V\d{3,4}"
    r"|M\d{1,3}[A-Z]?"
    r")(?:_|$)",
    re.IGNORECASE,
)


CANONICAL_EXPRESS_RE = re.compile(
    r"^(?:"
    r"MSX\d+[A-Z0-9_]*"
    r"|EXPRESS_1X2_SHADOW_[A-Z0-9_]+_V\d+"
    r")$",
    re.IGNORECASE,
)


EXPLICIT_ID_CONSTANTS = (
    "EXPERIMENT_ID",
    "EXPERIMENT",
    "MODEL_VERSION",
    "STRATEGY_ID",
    "STRATEGY",
)


CANONICAL_SOURCE_KEYWORDS = (
    "shadow",
    "router",
    "selector",
    "portfolio",
    "residual",
    "btts",
    "total",
    "goal",
    "draw",
    "fragility",
    "temporal",
    "coherent",
    "model",
)


def normalize_catalog_id(
    value,
) -> str:
    value = str(
        value
    ).strip().upper()

    value = re.sub(
        r"[^A-Z0-9]+",
        "_",
        value,
    )

    value = re.sub(
        r"_+",
        "_",
        value,
    )

    return value.strip(
        "_"
    )


def canonical_family_id(
    canonical_id: str,
) -> str | None:
    match = BASE_FAMILY_RE.search(
        canonical_id
    )

    if not match:
        return None

    return match.group(
        1
    ).upper()


def path_stem_id(
    path_string: str,
) -> str:
    return normalize_catalog_id(
        Path(
            path_string
        ).stem
    )


def _path_has_token(
    path_string: str,
    token: str,
) -> bool:
    stem = path_stem_id(
        path_string
    )

    token = normalize_catalog_id(
        token
    )

    if not token:
        return False

    if stem == token:
        return True

    padded = (
        "_"
        + stem
        + "_"
    )

    needle = (
        "_"
        + token
        + "_"
    )

    return needle in padded


def enhanced_registry_links(
    registry,
    source_index,
    source_modules,
    commands,
):
    links = []

    all_paths = [
        (
            row[
                "path"
            ],
            "SOURCE",
        )
        for row in source_modules
    ] + [
        (
            row[
                "path"
            ],
            "COMMAND",
        )
        for row in commands
    ]

    for item in registry:

        experiment_id = (
            item[
                "experiment_id"
            ]
            or ""
        )

        primary_source = []
        primary_commands = []

        for path, kind in all_paths:

            if not _path_has_token(
                path,
                experiment_id,
            ):
                continue

            if kind == "SOURCE":
                primary_source.append(
                    path
                )
            else:
                primary_commands.append(
                    path
                )

        references = source_index.get(
            experiment_id.upper(),
            [],
        )

        linked = bool(
            primary_source
            or primary_commands
            or references
        )

        links.append({
            "experiment_id":
                experiment_id,

            "primary_source_files":
                sorted(
                    set(
                        primary_source
                    )
                ),

            "primary_command_files":
                sorted(
                    set(
                        primary_commands
                    )
                ),

            "reference_files":
                sorted(
                    set(
                        references
                    )
                ),

            "source_link_status":
                (
                    "LINKED"
                    if linked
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


def canonical_express_family(
    raw_express_family,
):
    output = []

    audit_source_suffix = (
        "predictions/services/"
        "full_model_audit.py"
    )

    for row in raw_express_family:

        strategy_id = normalize_catalog_id(
            row[
                "strategy_id"
            ]
        )

        if not CANONICAL_EXPRESS_RE.fullmatch(
            strategy_id
        ):
            continue

        source_files = [
            path
            for path in row[
                "source_files"
            ]
            if not path.endswith(
                audit_source_suffix
            )
        ]

        command_files = list(
            row[
                "command_files"
            ]
        )

        script_files = list(
            row[
                "script_files"
            ]
        )

        artifact_units = list(
            row[
                "artifact_units"
            ]
        )

        # Prevent Full Audit from discovering identifiers
        # only because its own implementation mentions them.
        if not (
            source_files
            or command_files
            or script_files
            or artifact_units
        ):
            continue

        output.append({
            "strategy_id":
                strategy_id,

            "family":
                "EXPRESS",

            "source_files":
                sorted(
                    source_files
                ),

            "command_files":
                sorted(
                    command_files
                ),

            "script_files":
                sorted(
                    script_files
                ),

            "artifact_units":
                sorted(
                    artifact_units
                ),

            "full_audit_enrollment":
                "CANONICAL_AUTO_DISCOVERED",
        })

    return sorted(
        output,
        key=lambda row: row[
            "strategy_id"
        ],
    )


def canonical_artifact_id(
    directory: str,
) -> str:
    basename = Path(
        directory
    ).name

    normalized = normalize_catalog_id(
        basename
    )

    if re.fullmatch(
        r"V\d+",
        normalized,
    ):
        parent = normalize_catalog_id(
            Path(
                directory
            ).parent.name
        )

        return (
            f"{parent}_{normalized}"
        )

    return normalized


def explicit_constant_entity_ids(
    row,
) -> list[str]:
    values = []

    for key in EXPLICIT_ID_CONSTANTS:

        value = row.get(
            "constants",
            {},
        ).get(
            key
        )

        if not isinstance(
            value,
            str,
        ):
            continue

        normalized = normalize_catalog_id(
            value
        )

        if not normalized:
            continue

        if STRICT_BASE_ID_RE.fullmatch(
            normalized
        ):
            values.append(
                normalized
            )
            continue

        upper = normalized.upper()

        if any(
            keyword.upper()
            in upper
            for keyword in (
                "SHADOW",
                "ROUTER",
                "SELECTOR",
                "PORTFOLIO",
                "MODEL",
                "ARENA",
            )
        ):
            values.append(
                normalized
            )

    return sorted(
        set(
            values
        )
    )


def _new_catalog_entity(
    canonical_id,
):
    return {
        "canonical_id":
            canonical_id,

        "display_name":
            canonical_id,

        "family_id":
            canonical_family_id(
                canonical_id
            ),

        "entity_kind":
            "RESEARCH_EXPERIMENT",

        "enrollment_class":
            "SOURCE_ONLY",

        "scientific_status":
            "NEEDS_CLASSIFICATION",

        "registered":
            False,

        "market":
            None,

        "role":
            None,

        "permissions":
            {},

        "artifact_dirs":
            set(),

        "source_files":
            set(),

        "command_files":
            set(),

        "script_files":
            set(),

        "reference_files":
            set(),

        "aliases":
            set(),

        "evidence_sources":
            set(),
    }


def _upgrade_class(
    entity,
    enrollment_class,
):
    current = entity[
        "enrollment_class"
    ]

    if (
        CANONICAL_CLASS_PRIORITY[
            enrollment_class
        ]
        >
        CANONICAL_CLASS_PRIORITY[
            current
        ]
    ):
        entity[
            "enrollment_class"
        ] = enrollment_class


def build_canonical_catalog(
    *,
    registry,
    source_modules,
    commands,
    scripts,
    artifacts,
    source_index,
    registry_links,
    express_family,
):
    entities = {}

    def get_entity(
        canonical_id,
    ):
        canonical_id = normalize_catalog_id(
            canonical_id
        )

        entity = entities.get(
            canonical_id
        )

        if entity is None:
            entity = _new_catalog_entity(
                canonical_id
            )

            entities[
                canonical_id
            ] = entity

        return entity


    # --------------------------------------------------------
    # 1. Evidence Registry is highest-authority identity.
    # --------------------------------------------------------

    link_by_id = {
        row[
            "experiment_id"
        ]:
            row
        for row in registry_links
    }

    artifact_to_registry = {}

    for row in registry:

        canonical_id = normalize_catalog_id(
            row[
                "experiment_id"
            ]
        )

        entity = get_entity(
            canonical_id
        )

        _upgrade_class(
            entity,
            "REGISTERED",
        )

        entity[
            "entity_kind"
        ] = "REGISTERED_EXPERIMENT"

        entity[
            "scientific_status"
        ] = row[
            "scientific_status"
        ]

        entity[
            "registered"
        ] = True

        entity[
            "display_name"
        ] = (
            row[
                "display_name"
            ]
            or canonical_id
        )

        entity[
            "market"
        ] = row[
            "market"
        ]

        entity[
            "role"
        ] = row[
            "role"
        ]

        entity[
            "permissions"
        ] = row[
            "permissions"
        ]

        entity[
            "evidence_sources"
        ].add(
            "EVIDENCE_REGISTRY"
        )

        if row[
            "artifact_dir"
        ]:
            entity[
                "artifact_dirs"
            ].add(
                row[
                    "artifact_dir"
                ]
            )

            artifact_to_registry[
                row[
                    "artifact_dir"
                ]
            ] = canonical_id

        link = link_by_id.get(
            row[
                "experiment_id"
            ],
            {},
        )

        entity[
            "source_files"
        ].update(
            link.get(
                "primary_source_files",
                [],
            )
        )

        entity[
            "command_files"
        ].update(
            link.get(
                "primary_command_files",
                [],
            )
        )

        entity[
            "reference_files"
        ].update(
            link.get(
                "reference_files",
                [],
            )
        )


    # --------------------------------------------------------
    # 2. Artifact-backed experiments.
    # --------------------------------------------------------

    claimed_source_files = set()

    for entity in entities.values():
        claimed_source_files.update(
            entity[
                "source_files"
            ]
        )

    source_by_stem = {}

    for row in source_modules:

        path = row[
            "path"
        ]

        stem = path_stem_id(
            path
        )

        source_by_stem.setdefault(
            stem,
            []
        ).append(
            path
        )

    for artifact in artifacts:

        directory = artifact[
            "directory"
        ]

        registry_id = (
            artifact_to_registry.get(
                directory
            )
        )

        if registry_id:
            entity = get_entity(
                registry_id
            )

        else:
            canonical_id = (
                canonical_artifact_id(
                    directory
                )
            )

            entity = get_entity(
                canonical_id
            )

            _upgrade_class(
                entity,
                "ARTIFACT_BACKED",
            )

            entity[
                "entity_kind"
            ] = "ARTIFACT_EXPERIMENT"

        entity[
            "artifact_dirs"
        ].add(
            directory
        )

        entity[
            "aliases"
        ].add(
            Path(
                directory
            ).name
        )

        entity[
            "evidence_sources"
        ].add(
            "ARTIFACT_DIRECTORY"
        )

        artifact_stem = normalize_catalog_id(
            Path(
                directory
            ).name
        )

        for stem, paths in source_by_stem.items():

            if not stem:
                continue

            related = (
                artifact_stem == stem
                or artifact_stem.startswith(
                    stem + "_"
                )
                or stem.startswith(
                    artifact_stem + "_"
                )
            )

            if not related:
                continue

            entity[
                "source_files"
            ].update(
                paths
            )

            claimed_source_files.update(
                paths
            )


    # --------------------------------------------------------
    # 3. Explicit source-declared identities.
    # --------------------------------------------------------

    audit_service = (
        "predictions/services/"
        "full_model_audit.py"
    )

    for row in source_modules:

        path = row[
            "path"
        ]

        if path.endswith(
            audit_service
        ):
            continue

        for canonical_id in (
            explicit_constant_entity_ids(
                row
            )
        ):
            entity = get_entity(
                canonical_id
            )

            entity[
                "source_files"
            ].add(
                path
            )

            entity[
                "aliases"
            ].add(
                Path(
                    path
                ).stem
            )

            entity[
                "evidence_sources"
            ].add(
                "EXPLICIT_SOURCE_CONSTANT"
            )

            claimed_source_files.add(
                path
            )


    # --------------------------------------------------------
    # 4. Strict model-family tokens.
    #
    # Lexical suffixes such as M10R_ACC or V091_HOME are
    # intentionally excluded here.
    # --------------------------------------------------------

    for identifier, paths in source_index.items():

        if not STRICT_BASE_ID_RE.fullmatch(
            identifier
        ):
            continue

        entity = get_entity(
            identifier
        )

        entity[
            "reference_files"
        ].update(
            paths
        )

        entity[
            "evidence_sources"
        ].add(
            "STRICT_BASE_IDENTIFIER"
        )


    # --------------------------------------------------------
    # 5. model_arena research modules not already represented.
    # --------------------------------------------------------

    for row in source_modules:

        path = row[
            "path"
        ]

        normalized_path = path.replace(
            "\\",
            "/",
        )

        if (
            "/model_arena/"
            not in (
                "/"
                + normalized_path
            )
        ):
            continue

        if path in claimed_source_files:
            continue

        stem = path_stem_id(
            path
        )

        lower = Path(
            path
        ).stem.lower()

        has_model_token = bool(
            re.search(
                r"(?:^|_)m\d{1,3}[a-z]?(?:_|$)",
                lower,
            )
        )

        has_research_keyword = any(
            keyword in lower
            for keyword in CANONICAL_SOURCE_KEYWORDS
        )

        if not (
            has_model_token
            or has_research_keyword
        ):
            continue

        entity = get_entity(
            stem
        )

        entity[
            "entity_kind"
        ] = "SOURCE_RESEARCH_ENTITY"

        entity[
            "source_files"
        ].add(
            path
        )

        entity[
            "aliases"
        ].add(
            Path(
                path
            ).stem
        )

        entity[
            "evidence_sources"
        ].add(
            "MODEL_ARENA_SOURCE"
        )


    # --------------------------------------------------------
    # 6. Canonical EXPRESS policies.
    # --------------------------------------------------------

    for row in express_family:

        canonical_id = row[
            "strategy_id"
        ]

        entity = get_entity(
            canonical_id
        )

        if not entity[
            "registered"
        ]:
            _upgrade_class(
                entity,
                "EXPRESS_POLICY",
            )

            entity[
                "entity_kind"
            ] = "EXPRESS_POLICY"

        entity[
            "source_files"
        ].update(
            row[
                "source_files"
            ]
        )

        entity[
            "command_files"
        ].update(
            row[
                "command_files"
            ]
        )

        entity[
            "script_files"
        ].update(
            row[
                "script_files"
            ]
        )

        entity[
            "artifact_dirs"
        ].update(
            row[
                "artifact_units"
            ]
        )

        entity[
            "evidence_sources"
        ].add(
            "EXPRESS_AUTO_DISCOVERY"
        )


    # --------------------------------------------------------
    # FINALIZE
    # --------------------------------------------------------

    output = []

    for canonical_id, entity in sorted(
        entities.items()
    ):

        finalized = dict(
            entity
        )

        for field in (
            "artifact_dirs",
            "source_files",
            "command_files",
            "script_files",
            "reference_files",
            "aliases",
            "evidence_sources",
        ):
            finalized[
                field
            ] = sorted(
                entity[
                    field
                ]
            )

        output.append(
            finalized
        )

    return output


def canonical_catalog_summary(
    catalog,
):
    class_counts = Counter(
        row[
            "enrollment_class"
        ]
        for row in catalog
    )

    status_counts = Counter(
        row[
            "scientific_status"
        ]
        or "UNKNOWN"
        for row in catalog
    )

    kind_counts = Counter(
        row[
            "entity_kind"
        ]
        for row in catalog
    )

    unclassified = [
        row[
            "canonical_id"
        ]
        for row in catalog
        if row[
            "scientific_status"
        ]
        == "NEEDS_CLASSIFICATION"
    ]

    return {
        "entities":
            len(
                catalog
            ),

        "registered":
            sum(
                row[
                    "registered"
                ]
                for row in catalog
            ),

        "needs_classification":
            len(
                unclassified
            ),

        "enrollment_class_counts":
            dict(
                sorted(
                    class_counts.items()
                )
            ),

        "scientific_status_counts":
            dict(
                sorted(
                    status_counts.items()
                )
            ),

        "entity_kind_counts":
            dict(
                sorted(
                    kind_counts.items()
                )
            ),

        "unclassified_ids":
            sorted(
                unclassified
            ),
    }


def canonical_warnings(
    *,
    registry_links,
    catalog,
    express_family,
):
    warnings = []

    for row in registry_links:

        if (
            row[
                "source_link_status"
            ]
            != "LINKED"
        ):
            warnings.append({
                "kind":
                    "REGISTRY_WITHOUT_SOURCE_LINK",

                "experiment_id":
                    row[
                        "experiment_id"
                    ],
            })

    unclassified = [
        row[
            "canonical_id"
        ]
        for row in catalog
        if row[
            "scientific_status"
        ]
        == "NEEDS_CLASSIFICATION"
    ]

    if unclassified:
        warnings.append({
            "kind":
                "CANONICAL_NEEDS_CLASSIFICATION",

            "count":
                len(
                    unclassified
                ),
        })

    if not express_family:
        warnings.append({
            "kind":
                "CANONICAL_EXPRESS_FAMILY_NOT_DISCOVERED",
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

    raw_express_family = (
        discover_express_family(
            source_modules,
            commands,
            scripts,
            artifacts,
        )
    )

    express_family = (
        canonical_express_family(
            raw_express_family
        )
    )

    registry_links = (
        enhanced_registry_links(
            registry,
            source_index,
            source_modules,
            commands,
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

    raw_unregistered_identifiers = [
        identifier
        for identifier in source_index
        if identifier
        not in registered_ids
    ]

    catalog = (
        build_canonical_catalog(
            registry=registry,
            source_modules=source_modules,
            commands=commands,
            scripts=scripts,
            artifacts=artifacts,
            source_index=source_index,
            registry_links=registry_links,
            express_family=express_family,
        )
    )

    catalog_summary = (
        canonical_catalog_summary(
            catalog
        )
    )

    warnings = (
        canonical_warnings(
            registry_links=registry_links,
            catalog=catalog,
            express_family=express_family,
        )
    )

    registry_status_counts = Counter(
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

            "canonicalization_reads_outcomes":
                False,
        },

        "future_enrollment_contract": {
            "model_arena_modules":
                "AUTO_DISCOVER_ALL_RESEARCH_ENTITIES",

            "service_discovery":
                (
                    "RAW_DISCOVERY_PLUS_CANONICALIZATION"
                ),

            "management_command_discovery":
                (
                    "RAW_DISCOVERY_PLUS_CANONICALIZATION"
                ),

            "script_discovery":
                True,

            "artifact_roots":
                list(
                    ARTIFACT_ROOTS
                ),

            "express_family":
                "FIRST_CLASS_CANONICAL_DISCOVERY",

            "unregistered_behavior":
                (
                    "KEEP_VISIBLE_AS_NEEDS_CLASSIFICATION"
                ),

            "lexical_tokens_are_entities":
                False,

            "identity_priority": [
                "EVIDENCE_REGISTRY",
                "ARTIFACT_DIRECTORY",
                "EXPLICIT_SOURCE_CONSTANT",
                "MODEL_ARENA_SOURCE",
                "STRICT_BASE_IDENTIFIER",
            ],

            "rule":
                (
                    "Every future experiment must appear "
                    "in the canonical catalog even before "
                    "formal Evidence Registry enrollment."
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

            "raw_lexical_identifiers":
                len(
                    source_index
                ),

            "raw_identifiers_without_exact_registry":
                len(
                    raw_unregistered_identifiers
                ),

            "raw_express_candidates":
                len(
                    raw_express_family
                ),

            "canonical_express_policies":
                len(
                    express_family
                ),

            "canonical_entities":
                catalog_summary[
                    "entities"
                ],

            "canonical_registered":
                catalog_summary[
                    "registered"
                ],

            "canonical_needs_classification":
                catalog_summary[
                    "needs_classification"
                ],

            "warnings":
                len(
                    warnings
                ),

            "registry_scientific_status_counts":
                dict(
                    sorted(
                        registry_status_counts.items()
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

        "canonical_catalog_summary":
            catalog_summary,

        "canonical_catalog":
            catalog,

        "canonical_express_family":
            express_family,

        "registry":
            registry,

        "registry_links":
            registry_links,

        "artifact_units":
            artifacts,

        # Raw discovery retained as diagnostic evidence only.
        "raw_discovery": {
            "source_modules":
                source_modules,

            "management_commands":
                commands,

            "scripts":
                scripts,

            "source_identifier_index":
                source_index,

            "source_identifiers_without_exact_registry":
                raw_unregistered_identifiers,

            "raw_express_family":
                raw_express_family,
        },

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

    catalog_summary = payload[
        "canonical_catalog_summary"
    ]

    lines = [
        "=" * 154,
        "MAGICSCORE FULL MODEL AUDIT v1.1",
        "PASS A — CANONICAL EXPERIMENT CATALOG",
        "=" * 154,
        (
            "READ-ONLY / OUTCOME-BLIND / "
            "RAW DISCOVERY PRESERVED / "
            "LEXICAL TOKENS ARE NOT EXPERIMENTS"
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
            f"Artifact experiment units: "
            f"{summary['artifact_units']}"
        ),
        (
            f"Raw lexical identifiers: "
            f"{summary['raw_lexical_identifiers']}"
        ),
        (
            "Raw identifiers without exact Registry ID: "
            f"{summary['raw_identifiers_without_exact_registry']}"
        ),
        (
            f"Raw EXPRESS candidates: "
            f"{summary['raw_express_candidates']}"
        ),
        (
            f"Canonical EXPRESS policies: "
            f"{summary['canonical_express_policies']}"
        ),
        (
            f"CANONICAL ENTITIES: "
            f"{summary['canonical_entities']}"
        ),
        (
            f"Registered canonical entities: "
            f"{summary['canonical_registered']}"
        ),
        (
            f"Needs classification: "
            f"{summary['canonical_needs_classification']}"
        ),
        (
            f"Canonical warnings: "
            f"{summary['warnings']}"
        ),
        "",
        "CANONICAL ENROLLMENT CLASSES",
        "-" * 154,
    ]

    for key, value in (
        catalog_summary[
            "enrollment_class_counts"
        ].items()
    ):
        lines.append(
            f"{key:<30} {value}"
        )

    lines.extend([
        "",
        "CANONICAL SCIENTIFIC STATUS",
        "-" * 154,
    ])

    for key, value in (
        catalog_summary[
            "scientific_status_counts"
        ].items()
    ):
        lines.append(
            f"{key:<34} {value}"
        )

    lines.extend([
        "",
        "CANONICAL EXPERIMENT CATALOG",
        "-" * 154,
        (
            "CANONICAL ID                           "
            "FAMILY      CLASS              "
            "STATUS                     "
            "ART SRC CMD REF"
        ),
    ])

    for row in payload[
        "canonical_catalog"
    ]:

        lines.append(
            f"{row['canonical_id']:<38} "
            f"{str(row['family_id'] or '-'):<11} "
            f"{row['enrollment_class']:<18} "
            f"{str(row['scientific_status'] or '-'):<26} "
            f"{len(row['artifact_dirs']):<3} "
            f"{len(row['source_files']):<3} "
            f"{len(row['command_files']):<3} "
            f"{len(row['reference_files'])}"
        )

    lines.extend([
        "",
        "CANONICAL EXPRESS FAMILY",
        "-" * 154,
    ])

    if payload[
        "canonical_express_family"
    ]:

        for row in payload[
            "canonical_express_family"
        ]:

            lines.append(
                f"{row['strategy_id']:<42} "
                f"sources={len(row['source_files'])} "
                f"commands={len(row['command_files'])} "
                f"scripts={len(row['script_files'])} "
                f"artifacts={len(row['artifact_units'])}"
            )

    else:
        lines.append(
            "NONE"
        )

    lines.extend([
        "",
        "REGISTRY ↔ PRIMARY SOURCE LINKS",
        "-" * 154,
    ])

    for row in payload[
        "registry_links"
    ]:

        lines.append(
            f"{row['experiment_id']:<40} "
            f"{row['source_link_status']:<22} "
            f"src={len(row['primary_source_files'])} "
            f"cmd={len(row['primary_command_files'])} "
            f"refs={len(row['reference_files'])}"
        )

    lines.extend([
        "",
        "NEEDS CLASSIFICATION",
        "-" * 154,
    ])

    unclassified = catalog_summary[
        "unclassified_ids"
    ]

    if unclassified:

        for canonical_id in unclassified:
            lines.append(
                canonical_id
            )

    else:
        lines.append(
            "NONE"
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
        "RAW DISCOVERY DIAGNOSTIC",
        "-" * 154,
        (
            "Raw lexical discovery is retained in inventory.json "
            "for provenance only."
        ),
        (
            "Names such as M10R_ACC, M16G_SUPPORT_RANK and "
            "V091_HOME are references/fields, not canonical entities."
        ),
        "",
        "FUTURE ENROLLMENT CONTRACT",
        "-" * 154,
        (
            "1. Evidence Registry is highest-authority identity."
        ),
        (
            "2. Artifact directories create real experiment entities."
        ),
        (
            "3. Explicit source experiment constants create source identities."
        ),
        (
            "4. model_arena research modules remain visible."
        ),
        (
            "5. Strict base identifiers M*/V*/MSX* may surface "
            "unregistered research families."
        ),
        (
            "6. Arbitrary lexical suffixes are diagnostic only."
        ),
        (
            "7. Future experiments cannot disappear merely because "
            "Registry enrollment has not happened yet."
        ),
        "",
        "SCIENTIFIC GUARD",
        "-" * 154,
        "NO settlement payload parsed.",
        "NO outcomes interpreted.",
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


def canonical_text_report(
    payload: dict,
) -> str:
    compact = {
        "schema_version":
            payload[
                "schema_version"
            ],

        "audit_version":
            payload[
                "audit_version"
            ],

        "generated_at":
            payload[
                "generated_at"
            ],

        "git":
            payload[
                "git"
            ],

        "summary":
            payload[
                "canonical_catalog_summary"
            ],

        "canonical_catalog":
            payload[
                "canonical_catalog"
            ],

        "canonical_express_family":
            payload[
                "canonical_express_family"
            ],

        "registry_links":
            payload[
                "registry_links"
            ],

        "warnings":
            payload[
                "warnings"
            ],
    }

    return (
        json.dumps(
            compact,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


# ============================================================
# REPORT ARTIFACT
# ============================================================

def write_report(
    payload: dict,
) -> tuple[
    Path,
    Path,
    Path,
    Path,
]:
    root = (
        repo_root()
        / AUDIT_REPORT_ROOT
    )

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    inventory_json = (
        root
        / "inventory.json"
    )

    inventory_text = (
        root
        / "inventory.txt"
    )

    catalog_json = (
        root
        / "canonical_catalog.json"
    )

    catalog_text = (
        root
        / "canonical_catalog.txt"
    )

    inventory_json.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    inventory_text.write_text(
        text_report(
            payload
        ),
        encoding="utf-8",
    )

    canonical_payload = {
        "schema_version":
            payload[
                "schema_version"
            ],

        "audit_version":
            payload[
                "audit_version"
            ],

        "generated_at":
            payload[
                "generated_at"
            ],

        "git":
            payload[
                "git"
            ],

        "scientific_guard":
            payload[
                "scientific_guard"
            ],

        "future_enrollment_contract":
            payload[
                "future_enrollment_contract"
            ],

        "summary":
            payload[
                "canonical_catalog_summary"
            ],

        "canonical_catalog":
            payload[
                "canonical_catalog"
            ],

        "canonical_express_family":
            payload[
                "canonical_express_family"
            ],

        "registry_links":
            payload[
                "registry_links"
            ],

        "warnings":
            payload[
                "warnings"
            ],
    }

    catalog_json.write_text(
        json.dumps(
            canonical_payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    catalog_text.write_text(
        canonical_text_report(
            payload
        ),
        encoding="utf-8",
    )

    return (
        inventory_json,
        inventory_text,
        catalog_json,
        catalog_text,
    )
