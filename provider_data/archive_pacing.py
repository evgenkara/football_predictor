"""Cross-process start-time pacing for local BSD archive workers.

The archive is allowed at most one NEW BSD HTTP request every 0.51s
(~117.6 requests/minute), regardless of how many workers are active.
Workers on the same workstation MUST share the same local file. This
limiter does not claim to coordinate unrelated BSD API clients.
"""
from __future__ import annotations

import fcntl
import math
import os
import time
from pathlib import Path


INTERVAL_SECONDS = 0.51
DEFAULT_FILE = "/data/projects/football_predictor/logs/bsd_archive_pacing.state"


def wait_bsd_archive_slot():
    """Reserve the next BSD request start under a shared POSIX file lock.

    Fail closed on filesystem/format failures. Persist a monotonic clock
    reading, not wall time (NTP jumps must not cause burst traffic).
    Monotonic clocks reset on reboot: a future prior reading is ignored.
    """
    path = Path(os.environ.get("MAGICSCORE_BSD_ARCHIVE_PACER_FILE", DEFAULT_FILE))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "r+", encoding="ascii") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            raw = stream.read().strip()
            previous = float(raw) if raw else None
            if previous is not None and (
                not math.isfinite(previous) or previous < 0
            ):
                raise ValueError("Invalid BSD archive pacing timestamp")
            now = time.monotonic()
            if previous is not None and 0 <= now - previous < INTERVAL_SECONDS:
                time.sleep(INTERVAL_SECONDS - (now - previous))
                now = time.monotonic()
            stream.seek(0)
            stream.write(f"{now:.9f}\n")
            stream.truncate()
            stream.flush()
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
