#!/usr/bin/env python3
"""P26B: fail-closed reconciliation of an existing LFA normalizer and registry.

Default: read-only. --apply changes ONLY the registry if existing LFA module
is byte-for-byte identical to the audited P26 candidate. No HTTP, ORM, DB,
canonical writes, quota calls, migration, or git operations.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

P26_AUDITED_SHA256 = "cc64565bc6d1e03cc4f442fac740e29064f0719bb9c1d7947392bc34e725039e"

IMPORT_OLD = "from provider_data.normalizers import api_football, bsd_football\n"
IMPORT_NEW = "from provider_data.normalizers import api_football, bsd_football, live_football_api\n"
ANCHOR = "NORMALIZERS = {\n"
ENTRY = (
    '    ("live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS): '
    '(live_football_api.VERSION, live_football_api.normalize_statistics),\n'
)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def reject(message: str) -> None:
    raise SystemExit("STOP: " + message)


def decide(source_bytes: bytes, dest_bytes: bytes, registry_text: str) -> tuple[str, str | None]:
    if source_bytes != dest_bytes:
        reject(
            "existing live_football_api.py DIFFERS from P26 candidate; "
            f"candidate_sha256={digest(source_bytes)} existing_sha256={digest(dest_bytes)}; "
            "NO OVERWRITE"
        )
    try:
        ast.parse(source_bytes.decode("utf-8"), filename="lfa_p26_normalizer.py")
        ast.parse(registry_text, filename="registry.py")
    except (UnicodeDecodeError, SyntaxError) as exc:
        reject(f"unparseable Python: {exc}")

    import_new = IMPORT_NEW in registry_text
    registered = ENTRY in registry_text
    mentioned = '"live_football_api"' in registry_text

    if import_new and registered:
        if registry_text.count(IMPORT_NEW) != 1 or registry_text.count(ENTRY) != 1:
            reject("duplicate LFA import or registry entry")
        return "ALREADY_INSTALLED", None

    if import_new or registered or mentioned:
        reject("partial/nonstandard LFA registration; inspect registry manually")

    if registry_text.count(IMPORT_OLD) != 1 or registry_text.count(ANCHOR) != 1:
        reject("registry has changed from audited anchors; no auto-edit")

    patched = registry_text.replace(IMPORT_OLD, IMPORT_NEW, 1)
    patched = patched.replace(ANCHOR, ANCHOR + ENTRY, 1)
    try:
        ast.parse(patched, filename="patched_registry.py")
    except SyntaxError as exc:
        reject(f"patched registry invalid: {exc}")
    return "REGISTER_ONLY", patched


def main() -> None:
    arg = argparse.ArgumentParser()
    arg.add_argument("--apply", action="store_true")
    args = arg.parse_args()

    root = Path.cwd()
    src = root / "scripts/provider_audits/lfa_p26_normalizer.py"
    dest = root / "provider_data/normalizers/live_football_api.py"
    registry = root / "provider_data/normalizers/registry.py"
    for p in (src, dest, registry):
        if not p.is_file():
            reject(f"missing required file {p}")
    source_bytes = src.read_bytes()
    if digest(source_bytes) != P26_AUDITED_SHA256:
        reject(f"candidate lfa_p26_normalizer.py not audited P26: sha256={digest(source_bytes)}")
    original = registry.read_bytes()
    try:
        registry_text = original.decode("utf-8")
    except UnicodeDecodeError:
        reject("registry not UTF-8")
    choice, patched = decide(source_bytes, dest.read_bytes(), registry_text)
    print(f"P26B {choice}")
    print(f"NORMALIZER_SHA256 {digest(dest.read_bytes())}")
    print(f"REGISTRY_SHA256 {digest(original)}")
    print("HTTP 0 / DB 0 / MIGRATIONS 0 / SAFE 0 / MODEL USE 0")

    if choice == "ALREADY_INSTALLED":
        print("NO CHANGE NEEDED")
        return
    if not args.apply:
        print("DRY RUN PASS; --apply registers identical existing module only")
        return

    # Protect against a registry edit between read and write.
    if registry.read_bytes() != original or src.read_bytes() != dest.read_bytes():
        reject("source or registry changed since preflight")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = registry.with_name(f"registry.py.p26b.{timestamp}.bak")
    with backup.open("xb") as f:
        f.write(original)
        f.flush()
        os.fsync(f.fileno())
    tmp: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=registry.parent,
                                         prefix=".registry.p26b.", suffix=".tmp",
                                         delete=False) as f:
            tmp = f.name
            f.write(patched.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat.S_IMODE(registry.stat().st_mode))
        if registry.read_bytes() != original:
            reject("registry changed concurrently; original left intact")
        os.replace(tmp, registry)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)

    print(f"P26B REGISTERED; BACKUP {backup}")
    print("NO DB / NO HTTP / NO PRODUCT USE")


if __name__ == "__main__":
    main()
