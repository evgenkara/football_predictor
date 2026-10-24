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
import subprocess
import sys
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from provider_data.product_delivery import M2_SOURCES

DEFAULT_STATE = (
    "/data/projects/football_predictor/artifacts/"
    "m2_fair_offline_v1/next_source.json"
)
DEFAULT_LOCK = "/tmp/magicscore-m2-fair-offline-normalize.lock"
MAX_JOURNAL = 350
# Each subprocess gets a strict wall-clock slot. Unlike a Python elapsed-time
# check around call_command(), it can stop a blocked DB query mid-operation.
MAX_SOURCE_SECONDS = 18
PG_STATEMENT_TIMEOUT_MS = 14000
PG_LOCK_TIMEOUT_MS = 3000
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
        {
            "max_receipts": 200,
            "checkpoint_file": str(
                SOURCE_ROOT / "artifacts/m2_fair_offline_v1/api_fixture_archive.json"
            ),
        },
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
        "project_pfl_postmatch_protocols",
        {"limit": 50},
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
        {"limit": 10, "provider": "the_odds_api"},
    ),
    "propline": (
        "materialize_free_soccer_odds",
        {"limit": 10, "provider": "propline"},
    ),
}
# Secondary OFFLINE facts are served *instead of*, not in addition to,
# the regular provider task. Thus each provider still owns one bounded slot.
SECONDARY_SOURCE_TASKS = {
    "api_football": (
        "backfill_player_career_raw",
        {
            "max_receipts": 75,
            "checkpoint_file": str(
                SOURCE_ROOT / "artifacts/m2_fair_offline_v1/api_player_career.json"
            ),
            "skip_discovery": True,
        },
    ),
    "bsd_football": (
        "project_bsd_stored_rosters",
        {"limit": 50},
    ),
    # Reparse already stored club registration pages with no PFL requests.
    # Alternates with crest delivery inside the existing PFL slot.
    "pfl_official": (
        "collect_pfl_team_rosters",
        {"repair_only": True},
    ),
}
RECENT_PLAYER_TASK = (
    "backfill_player_career_raw",
    {
        "max_receipts": 75,
        "checkpoint_file": str(
            SOURCE_ROOT / "artifacts/m2_fair_offline_v1/api_player_recent.json"
        ),
        "skip_discovery": True,
        "newest_first": True,
    },
)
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


def _read_turns(path):
    # Backwards compatible with already installed version-1 rotation files
    # containing only version and next_source.
    if not path.exists():
        return 0
    data = json.loads(path.read_text(encoding="utf-8"))
    turns = data.get("source_turns", 0)
    if type(turns) is not int or turns < 0:
        raise ValueError("Invalid offline subtask rotation")
    return turns


def _write_index(path, index, *, turns=0):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({
                "version": 1, "next_source": index, "source_turns": turns,
            }, stream)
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


def _safe_error_line(output):
    """Expose only the final error type/message, never a full traceback."""
    last = next((line.strip() for line in reversed((output or "").splitlines())
                 if line.strip()), "")
    if not last:
        return "NO_CHILD_OUTPUT"
    if ("://" in last or "@" in last or
            re.search(r"(?i)(password|token|secret|authorization|api.?key|dsn)", last)):
        return "REDACTED_DIAGNOSTIC"
    return re.sub(r"[^\w .:,=()\-/]", "?", last)[:160]


def _execute_source(command, args, *, apply, timeout):
    """Run only allowlisted, existing offline commands in a killable child.

    Each child has its own Django DB connection. subprocess.run() kills and
    reaps the child when it overruns the deadline, instead of allowing one
    provider to freeze the entire nine-source systemd unit.
    """
    flags = []
    for key, value in args.items():
        flag = "--" + key.replace("_", "-")
        if type(value) is bool:
            if value:
                flags.append(flag)
        elif type(value) in (int, str):
            flags.extend((flag, str(value)))
        else:
            raise ValueError("Unsupported offline source argument")
    if apply:
        flags.append("--apply")
    env = os.environ.copy()
    # Kill long PostgreSQL statements rather than leaving sessions waiting
    # behind another collector or import transaction indefinitely.
    env["PGOPTIONS"] = (
        env.get("PGOPTIONS", "") + " "
        f"-c statement_timeout={PG_STATEMENT_TIMEOUT_MS} "
        f"-c lock_timeout={PG_LOCK_TIMEOUT_MS}"
    ).strip()
    completed = subprocess.run(
        [sys.executable, "-B", "manage.py", command, *flags],
        cwd=str(settings.BASE_DIR),
        env=env, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, timeout=timeout, check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Offline {command} exited with status {completed.returncode}; "
            f"cause={_safe_error_line(completed.stdout)}"
        )
    return (completed.stdout or "").strip()[-MAX_JOURNAL:]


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
        turns = _read_turns(state)
        if apply:
            # Pre-rotate both source order and each source's own alternate
            # offline task. A stalled task cannot permanently monopolize
            # its provider's next slot.
            _write_index(state, (first + 1) % len(M2_SOURCES),
                         turns=turns + 1)
        deadline = time.monotonic() + max_seconds
        reports = {}
        failed = 0
        timed_out = 0
        attempted = 0
        for offset in range(len(M2_SOURCES)):
            source = M2_SOURCES[(first + offset) % len(M2_SOURCES)]
            time_left = deadline - time.monotonic()
            if time_left < 4:
                reports[source] = {"status": "DEFERRED_TIME_BUDGET"}
                continue
            if source == "api_football" and turns % 4 == 1:
                command, args = RECENT_PLAYER_TASK
            elif turns % 2 == 1 and source in SECONDARY_SOURCE_TASKS:
                command, args = SECONDARY_SOURCE_TASKS[source]
            else:
                command, args = OFFLINE_TASKS[source]
            # Preserve equal capacity for yet-unserved lanes.
            remaining_lanes = len(M2_SOURCES) - offset
            slot = min(MAX_SOURCE_SECONDS, max(3.0,
                                              time_left / remaining_lanes - 1))
            attempted += 1
            try:
                # Explicit offline allowlist and child-process lifetime bound.
                output = _execute_source(
                    command, args, apply=apply, timeout=slot,
                )
                reports[source] = {
                    "status": "APPLIED" if apply else "PREVIEW",
                    "command": command,
                    "result": output,
                }
            except subprocess.TimeoutExpired:
                timed_out += 1
                reports[source] = {
                    "status": "DEFERRED_TIMEOUT",
                    "command": command,
                    "limit_seconds": round(slot, 1),
                }
            except Exception as exc:
                failed += 1
                reports[source] = {
                    "status": "FAILED",
                    "command": command,
                    "error_type": type(exc).__name__,
                    "error_hint": _safe_error_line(str(exc)),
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
            "timed_out_sources": timed_out,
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
        if (report["attempted_sources"] and
                report["failed_sources"] + report["timed_out_sources"]
                == report["attempted_sources"]):
            raise CommandError("All attempted M2 provider slots failed or timed out")
        if report["failed_sources"] or report["timed_out_sources"]:
            self.stderr.write(
                "M2 OFFLINE PARTIAL: "
                f"failed={report['failed_sources']} "
                f"timed_out={report['timed_out_sources']} "
                "(other sources continue on their own slots)"
            )
