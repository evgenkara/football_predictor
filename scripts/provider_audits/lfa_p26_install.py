#!/usr/bin/env python3
"""P26: install LFA statistics normalizer + registry entry, without DB or HTTP.

Usage from project root:
  python scripts/provider_audits/lfa_p26_install.py       # preflight only
  python scripts/provider_audits/lfa_p26_install.py --apply

Fails closed if registry changed or destination already exists. DOES NOT import
RAW, create ProviderMatchLink, enable collectors, schedule jobs or alter products.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import os
import py_compile
import shutil
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    source = root / "scripts/provider_audits/lfa_p26_normalizer.py"
    dest = root / "provider_data/normalizers/live_football_api.py"
    registry = root / "provider_data/normalizers/registry.py"
    backup = registry.with_suffix(".py.before_lfa_p26.bak")
    for path in [source, registry, dest.parent / "base.py"]:
        if not path.is_file():
            raise SystemExit(f"STOP: missing required file: {path}")
    if dest.exists():
        raise SystemExit("STOP: live_football_api.py already exists; no overwrite")
    if backup.exists():
        raise SystemExit("STOP: registry P26 backup already exists; no overwrite")
    data = source.read_bytes()
    # Check candidate syntax without generating pycache under the user's project.
    ast.parse(data.decode("utf-8"), str(source))
    r = registry.read_text(encoding="utf-8")
    imp = "from provider_data.normalizers import api_football, bsd_football\n"
    anchor = "NORMALIZERS = {\n"
    if r.count(imp) != 1 or r.count(anchor) != 1 or '"live_football_api"' in r:
        raise SystemExit("STOP: registry differs from audited version or already registered")
    r = r.replace(imp, "from provider_data.normalizers import api_football, bsd_football, live_football_api\n", 1)
    line = ('    ("live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS): '
            '(live_football_api.VERSION, live_football_api.normalize_statistics),\n')
    r = r.replace(anchor, anchor + line, 1)
    ast.parse(r, str(registry))
    print("P26 NORMALIZER SHA256", hashlib.sha256(data).hexdigest())
    print("DESTINATION", dest)
    print("REGISTRY", registry, "entry", line.strip())
    print("HTTP 0 / DATABASE 0 / MIGRATIONS 0 / SAFE LINKS 0")
    if not args.apply:
        print("DRY RUN PASS; --apply installs code only")
        return
    # Two small code file writes (never DB). Backup the registry for manual rollback.
    shutil.copy2(registry, backup)
    try:
        with dest.open("xb") as f:
            f.write(data)
        os.chmod(dest, 0o644)
        tmp = registry.with_suffix(".py.p26.tmp")
        with tmp.open("x", encoding="utf-8") as f:
            f.write(r)
        os.replace(tmp, registry)
    except Exception:
        if dest.exists():
            dest.unlink()
        shutil.copy2(backup, registry)
        raise
    print("P26 CODE INSTALL OK; no data imported or promoted")


if __name__ == "__main__":
    main()
