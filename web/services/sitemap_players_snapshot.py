"""Read and atomically refresh exact published player IDs for public sitemaps.

A stable file outside /opt/magicscore/releases lets all Gunicorn workers reuse
one verified snapshot. The expensive provider JSONB query runs only in the
management command, never on a normal request after the snapshot is prepared.
"""
from __future__ import annotations

import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path


SNAPSHOT_PATH = Path(os.environ.get(
    "MAGICSCORE_SITEMAP_PLAYERS_SNAPSHOT",
    "/var/lib/magicscore/sitemap/players-v1.json",
))


def _validate_ids(ids):
    if not isinstance(ids, list):
        raise ValueError("Snapshot player_ids must be a list")
    previous = 0
    for player_id in ids:
        if type(player_id) is not int or player_id <= previous:
            raise ValueError("Snapshot IDs must be positive sorted unique integers")
        previous = player_id
    return ids


@lru_cache(maxsize=4)
def _read_cached(path, mtime_ns, size, inode):
    # The stat tuple changes on atomic os.replace; only one parse per worker.
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported sitemap snapshot format")
    return tuple(_validate_ids(data.get("player_ids")))


def read_player_ids_snapshot(path=None):
    """Return a tuple of exact IDs, or None when an optional snapshot is missing."""
    source = Path(path) if path is not None else SNAPSHOT_PATH
    try:
        stat = source.stat()
        return _read_cached(
            str(source), stat.st_mtime_ns, stat.st_size, stat.st_ino
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def write_player_ids_snapshot(ids, path=None):
    """Persist one complete validated snapshot; never expose partial output."""
    ids = list(ids)
    _validate_ids(ids)
    if not ids:
        raise ValueError("Refusing to publish an empty player snapshot")

    destination = Path(path) if path is not None else SNAPSHOT_PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    previous = read_player_ids_snapshot(destination)
    if previous and len(ids) < len(previous) // 2:
        raise ValueError("Refusing an unexpected >50% loss of published players")

    fd, tmp_name = tempfile.mkstemp(
        prefix=".players-snapshot-", suffix=".tmp", dir=destination.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(
                {"version": 1, "player_ids": ids},
                target,
                separators=(",", ":"),
            )
            target.flush()
            os.fsync(target.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, destination)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)

    return destination
