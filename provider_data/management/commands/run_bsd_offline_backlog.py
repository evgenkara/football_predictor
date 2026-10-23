"""Resumable, bounded and fully offline BSD M1 fact recovery.

One invocation advances two independent cursors across exact-match identities
and immutable archived match details. Re-run as often as needed, or from a
low-priority systemd timer. No provider HTTP, product publication or VPS I/O.

Each phase has an independently bounded budget so a large identity backlog
cannot permanently starve recovering already verified details. A process
failure before a cursor commit only repeats idempotent underlying operations.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from provider_data.management.commands.verify_bsd_saved_identity import verify_saved_bsd
from provider_data.services.bsd_archive_recovery import recover_saved_bsd_match_details

VERSION = 1
DEFAULT_STATE = "/var/tmp/magicscore_bsd_m1_offline_v1.state.json"
STAGES = (
    ("identity", "identity_after_link_id", "scanned", verify_saved_bsd),
    ("archive", "archive_after_link_id", "verified_links_scanned",
     recover_saved_bsd_match_details),
)


def _load_state(path):
    if not path.exists():
        return {"version": VERSION, "identity_after_link_id": 0,
                "archive_after_link_id": 0}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise ValueError("Invalid backfill state file") from exc
    if not isinstance(obj, dict) or obj.get("version") != VERSION:
        raise ValueError("Incompatible backfill state file")
    for _, key, _, _ in STAGES:
        if type(obj.get(key)) is not int or obj[key] < 0:
            raise ValueError("Invalid saved cursor " + key)
    return obj


def _save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextmanager
def _exclusive_state(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another BSD offline backfill owns the lock") from exc
        yield
    finally:
        os.close(fd)


def drain_bsd_backlog(*, apply=False, state_file=DEFAULT_STATE,
                      batch_size=500, batches_per_phase=12,
                      max_seconds=240, days=365):
    """Use SQL-indexed work queues; never sweep raw payload bytes blindly."""
    if (type(batch_size) is not int or not 1 <= batch_size <= 500
            or type(batches_per_phase) is not int
            or not 1 <= batches_per_phase <= 100
            or type(max_seconds) is not int or not 10 <= max_seconds <= 3600
            or type(days) is not int or not 1 <= days <= 365):
        raise ValueError("batch-size=1..500, batches-per-phase=1..100, "
                         "max-seconds=10..3600, days=1..365")
    path = Path(state_file).expanduser().resolve()
    if not path.is_absolute():
        raise ValueError("State file must be an absolute path")

    reports = {}
    with _exclusive_state(path):
        state = _load_state(path)
        deadline = time.monotonic() + max_seconds
        for position, (name, cursor_key, scanned_key, executor) in enumerate(STAGES):
            summary = Counter()
            batches = 0
            finished = False
            cursor = state[cursor_key]
            # Reserve time for downstream archive recovery even if a very
            # large identity backlog remains eligible. Unused identity time
            # is available to archive when the first phase ends early.
            stage_deadline = (deadline - max_seconds / 2
                              if position == 0 else deadline)
            for _ in range(batches_per_phase):
                if time.monotonic() >= stage_deadline:
                    summary["deadline_reached"] = 1
                    break
                kwargs = {
                    "apply": apply,
                    "limit": batch_size,
                    "after_link_id": cursor,
                }
                if name == "identity":
                    kwargs["days"] = days
                result = executor(**kwargs)
                if result.get("http") != 0:
                    raise RuntimeError("Unexpected nonzero provider HTTP")
                count = result.get(scanned_key, 0)
                next_id = result.get("next_after_link_id", cursor)
                if (type(count) is not int or not 0 <= count <= batch_size
                        or type(next_id) is not int):
                    raise RuntimeError("Invalid offline backfill cursor response")
                if count and next_id <= cursor:
                    raise RuntimeError("Offline backfill cursor did not advance")
                if not count and next_id != cursor:
                    raise RuntimeError("Empty batch moved offline cursor")

                for key, value in result.items():
                    if (key != "next_after_link_id" and type(value) is int
                            and key not in ("http", "model_promotions")):
                        summary[key] += value
                batches += 1
                if count:
                    cursor = next_id
                if count < batch_size:
                    # End of the current indexed queue. The next scheduled
                    # invocation starts from zero, covering arrivals whose
                    # link PK is older than the previous watermark.
                    cursor = 0
                    finished = True
                state[cursor_key] = cursor
                if apply:
                    _save_state(path, state)
                if finished:
                    break
            reports[name] = {
                "batches": batches,
                "queue_pass_completed": finished,
                "cursor": cursor,
                **dict(sorted(summary.items())),
            }
        return {
            "mode": "APPLY" if apply else "PREVIEW",
            "http": 0,
            "model_promotions": 0,
            "state_file": str(path),
            "identity": reports["identity"],
            "archive": reports["archive"],
        }


class Command(BaseCommand):
    help = "Process offline BSD verification + archive RAW->typed with durable resume."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--state-file", default=DEFAULT_STATE)
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--batches-per-phase", type=int, default=12)
        parser.add_argument("--max-seconds", type=int, default=240)
        parser.add_argument("--days", type=int, default=365)

    def handle(self, *args, **options):
        try:
            report = drain_bsd_backlog(
                apply=options["apply"], state_file=options["state_file"],
                batch_size=options["batch_size"],
                batches_per_phase=options["batches_per_phase"],
                max_seconds=options["max_seconds"], days=options["days"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("BSD OFFLINE BACKLOG: " +
                          json.dumps(report, sort_keys=True))
