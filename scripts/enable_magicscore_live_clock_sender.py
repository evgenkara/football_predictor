#!/usr/bin/env python3
"""Install only the validated LIVE-clock transport in an active dirty checkout.

The real collector checkout is never checked out, reset or cleaned.
This touches exactly predictions/services/product_sync.py, makes a backup,
does not call any provider, write to the database, or restart services.
"""

from __future__ import annotations

import ast
import os
import tempfile
from pathlib import Path

ACTIVE = Path("/data/projects/football_predictor").resolve()
SOURCE = Path(__file__).resolve().parents[1] / "predictions/services/product_sync.py"
TARGET = ACTIVE / "predictions/services/product_sync.py"


def between(text: str, begin: str, finish: str) -> str:
    if text.count(begin) != 1:
        raise RuntimeError(f"Source/target anchor count invalid: {begin}")
    start = text.index(begin)
    end = text.index(finish, start) if finish else len(text)
    return text[start:end]


def replace_once(text: str, old: str, new: str, label: str) -> str:
    if text.count(old) != 1:
        raise RuntimeError(f"Unsafe {label}: expected exactly one anchor")
    return text.replace(old, new)


def main() -> None:
    if SOURCE.resolve() == TARGET.resolve():
        raise RuntimeError("Refusing to patch the source checkout")
    source = SOURCE.read_text(encoding="utf-8")
    target = TARGET.read_text(encoding="utf-8")
    if "LIVE_CLOCK_FIELDS" not in source or "_import_live_clock" not in source:
        raise RuntimeError("Staging source does not contain the validated transport")
    if "LIVE_CLOCK_FIELDS" in target or "_import_live_clock" in target:
        raise RuntimeError("Target already has LIVE-clock code; no files modified")

    ast.parse(source, filename=str(SOURCE))
    ast.parse(target, filename=str(TARGET))

    definitions = between(
        source,
        "# Compact LIVE clock carries",
        "\ndef _canonical_dependency_sections(",
    )
    target = replace_once(
        target,
        "def _canonical_dependency_sections(",
        definitions + "def _canonical_dependency_sections(",
        "LIVE definitions",
    )

    section = between(
        target,
        "def _canonical_dependency_sections(",
        "\ndef _empty_section(",
    )
    if '"web.LiveClock"' in section or '"football.Match"' not in section:
        raise RuntimeError("Unexpected local canonical sections")
    anchor = "    }\n"
    position = section.rfind(anchor)
    if position < 0:
        raise RuntimeError("Cannot locate canonical section closing brace")
    new_section = (
        section[:position]
        + '        "web.LiveClock": {\n'
        + '            "fields": LIVE_CLOCK_FIELDS,\n'
        + '            "rows": _live_clock_rows(matches),\n'
        + '        },\n'
        + section[position:]
    )
    target = target.replace(section, new_section, 1)

    importer = between(
        source,
        "def _import_live_clock(",
        "def import_product_payload(",
    )
    target = replace_once(
        target,
        "def import_product_payload(",
        importer + "def import_product_payload(",
        "LIVE importer",
    )
    target = replace_once(
        target,
        "        _reset_sequences()\n\n        if dry_run:",
        '        results["web.LiveClock"] = _import_live_clock(\n'
        '            sections.get("web.LiveClock")\n'
        "        )\n"
        "        _reset_sequences()\n\n        if dry_run:",
        "import integration",
    )

    ast.parse(target, filename=str(TARGET))
    if target.count('        "web.LiveClock": {') != 1:
        raise RuntimeError("LIVE export injection incorrect")
    if target.count('        results["web.LiveClock"] = _import_live_clock(') != 1:
        raise RuntimeError("LIVE import injection incorrect")

    backup_fd, backup_name = tempfile.mkstemp(
        prefix="magicscore-live-clock-pre-",
        suffix=".py",
        dir="/tmp",
    )
    try:
        with os.fdopen(backup_fd, "wb") as handle:
            handle.write(TARGET.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        fd, temp_name = tempfile.mkstemp(
            prefix=".product_sync_live_clock_",
            suffix=".tmp",
            dir=TARGET.parent,
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(target.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp_name, TARGET.stat().st_mode & 0o777)
            os.replace(temp_name, TARGET)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
    except BaseException:
        print(f"Backup preserved: {backup_name}")
        raise

    print("LIVE CLOCK LOCAL SENDER: PATCH APPLIED")
    print(f"Modified only: {TARGET}")
    print(f"Original backup: {backup_name}")
    print("No database writes, provider requests or service restarts.")


if __name__ == "__main__":
    main()
