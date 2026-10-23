"""Nine-source fair offline RAW -> useful typed product facts.

This orchestrator does NOT fetch provider data. It invokes only existing,
source-tested, no-HTTP projectors (with bounded per-call batches) and leaves
provenance, permission, source quota and shadow-model gates intact.

Each source receives one scheduling slot per full pass. A durable rotating
start index prevents a slow source from starving subsequent sources across
runs. Existing projectors own their own pending queues and idempotence.
"""
from __future__ import annotations

import fcntl
import io
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from provider_data.product_delivery import M2_SOURCES

DEFAULT_STATE = (
    "/data/projects/football_predictor/artifacts/"
    "m2_fair_offline_v1/next_source.json"
)
DEFAULT_LOCK = "/tmp/magicscore-m2-fair-offline-normalize.lock"
MAX_JOURNAL = 350
# Immutable BETON files are shared by the main collector and detached
# normalization worktrees. Never silently scan an empty sibling cache.
SOURCE_ROOT = Path(os.environ.get(
    "MAGICSCORE_COLLECTOR_ROOT", "/data/projects/football_predictor",
))

# One fair bounded slot for EACH named source; no provider calls, no fuzzy IDs.
# The GOAL/J.League and free-odds commands keep their original mixed behavior
# when invoked elsewhere, but use separate lanes here.
OFFLINE_TASKS = {
    "api_football": (
        "reindex_fixture_archive_details",
        {"max_receipts": 50},
    ),
    "bsd_football": (
        "normalize_bsd_football_details",
        {"limit": 50},
    ),
    "goal_api": (
        "normalize_stored_provider_details",
        {"limit": 50, "provider": "goal_api", "no_project": True},
    ),
    "jleague_official": (
        "normalize_stored_provider_details",
        {"limit": 50, "provider": "jleague_official", "no_project": True},
    ),
    "promiedos": (
        "project_promiedos_match_statistics",
        {"limit": 50},
    ),
    "pfl_official": (
        "project_pfl_official_logos",
        {},
    ),
    "beton_altenar": (
        "normalize_beton_altenar_history",
        {
            "limit": 5,
            "history_root": str(SOURCE_ROOT / "cache/beton_altenar/history"),
            "normalized_root": str(SOURCE_ROOT / "cache/beton_altenar/normalized"),
            "lock_file": str(SOURCE_ROOT / "logs/beton_normalize.lock"),
        },
    ),
    "the_odds_api": (
        "materialize_free_soccer_odds",
        {"limit": 50, "provider": "the_odds_api"},
    ),
    "propline": (
        "materialize_free_soccer_odds",
        {"limit": 50, "provider": "propline"},
    ),
}
if set(OFFLINE_TASKS) != set(M2_SOURCES):
    raise RuntimeError("M2 nine-source registry is not fully covered")


def _read_index(path):
    if not path.exists():
        return 0
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Invalid fair-normalization state") from exc
    if (not isinstance(value, dict) or value.get("version") != 1
            or type(value.get("next_source")) is not int
            or not 0 <= value["next_source"] < len(M2_SOURCES)):
        raise ValueError("Invalid M2 source rotation cursor")
    return value["next_source"]


def _write_index(path, index):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "next_source": index}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextmanager
def _lock(path):
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another M2 offline worker is running") from exc
        yield
    finally:
        os.close(fd)


def run_fair_offline(*, apply=False, state_file=DEFAULT_STATE,
                     lock_file=DEFAULT_LOCK, max_seconds=180):
    if type(apply) is not bool or type(max_seconds) is not int or not 15 <= max_seconds <= 300:
        raise ValueError("max-seconds must be 15..300 and apply must be boolean")
    state = Path(state_file)
    lock = Path(lock_file)
    if not state.is_absolute() or not lock.is_absolute():
        raise ValueError("State/lock must be absolute paths")
    if state.is_symlink() or lock.is_symlink():
        raise ValueError("State/lock symlinks are not allowed")

    with _lock(lock):
        first = _read_index(state)
        if apply:
            # Pre-rotate, before any provider action; failures cannot keep one
            # provider at the front forever. The task queues remain retryable.
            _write_index(state, (first + 1) % len(M2_SOURCES))
        deadline = time.monotonic() + max_seconds
        reports = {}
        failed = 0
        attempted = 0
        for offset in range(len(M2_SOURCES)):
            source = M2_SOURCES[(first + offset) % len(M2_SOURCES)]
            if time.monotonic() >= deadline:
                reports[source] = {"status": "DEFERRED_TIME_BUDGET"}
                continue
            command, args = OFFLINE_TASKS[source]
            stdout, stderr = io.StringIO(), io.StringIO()
            attempted += 1
            try:
                # All commands have a preview mode, opt-in apply, and offline
                # source selectors; never permit a collector HTTP command here.
                call_command(
                    command, apply=apply, stdout=stdout, stderr=stderr, **args,
                )
                reports[source] = {
                    "status": "APPLIED" if apply else "PREVIEW",
                    "command": command,
                    "result": stdout.getvalue().strip()[-MAX_JOURNAL:],
                }
            except Exception as exc:
                failed += 1
                reports[source] = {
                    "status": "FAILED",
                    "command": command,
                    "error_type": type(exc).__name__,
                }
        return {
            "mode": "APPLY" if apply else "PREVIEW",
            "http_to_providers": 0,
            "model_promotions": 0,
            "next_first_source": (
                M2_SOURCES[(first + 1) % len(M2_SOURCES)] if apply
                else M2_SOURCES[first]
            ),
            "attempted_sources": attempted,
            "failed_sources": failed,
            "providers": reports,
        }


class Command(BaseCommand):
    help = "Run one equal-priority offline normalizer slot per Magicscore source, HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--state-file", default=DEFAULT_STATE)
        parser.add_argument("--lock-file", default=DEFAULT_LOCK)
        parser.add_argument("--max-seconds", type=int, default=180)

    def handle(self, *args, **options):
        try:
            report = run_fair_offline(
                apply=options["apply"],
                state_file=options["state_file"],
                lock_file=options["lock_file"],
                max_seconds=options["max_seconds"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("M2 FAIR OFFLINE: " + json.dumps(
            report, ensure_ascii=False, sort_keys=True,
        ))
        if report["failed_sources"]:
            raise CommandError("M2 offline source failures: " +
                               str(report["failed_sources"]))
