"""Atomic, optional focus sitemap snapshot. No provider requests or DB writes.

Existing complete archive sitemaps remain authoritative. This snapshot is a
small discovery cohort; it never removes anything from those sitemaps.
"""
from __future__ import annotations

import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path


FOCUS_PATH = Path(os.environ.get(
    "MAGICSCORE_SITEMAP_FOCUS_SNAPSHOT",
    "/var/lib/magicscore/sitemap/focus-v1.json",
))
KINDS = ("tournaments", "matches", "players")


def _validate(payload):
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("Invalid focus sitemap snapshot version")
    result = {}
    for kind in KINDS:
        ids = payload.get(kind)
        if not isinstance(ids, list):
            raise ValueError(f"Invalid focus sitemap {kind}")
        previous = 0
        for pk in ids:
            if type(pk) is not int or pk <= previous:
                raise ValueError(f"Focus sitemap {kind} must be positive sorted unique IDs")
            previous = pk
        result[kind] = tuple(ids)
    return result


@lru_cache(maxsize=4)
def _read_cached(path, mtime_ns, size, inode):
    return _validate(json.loads(Path(path).read_text(encoding="utf-8")))


def read_focus_snapshot(path=None):
    source = Path(path) if path is not None else FOCUS_PATH
    try:
        stat = source.stat()
        return _read_cached(str(source), stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except (OSError, ValueError, TypeError):
        return None


def write_focus_snapshot(cohorts, path=None):
    destination = Path(path) if path is not None else FOCUS_PATH
    payload = {"version": 1, **{kind: list(cohorts[kind]) for kind in KINDS}}
    _validate(payload)
    # A failed/incomplete refresh must not replace a working snapshot.
    if not payload["tournaments"] or not payload["matches"] or not payload["players"]:
        raise ValueError("Refusing empty focus sitemap cohort")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".focus-sitemap-", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, destination)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return destination
