"""Preserve the *last* atomic UTC-day API-Football quota snapshot at rollover.

Called while the existing DailyQuota file lock is held. No HTTP, Django,
ledger reset or entitlement changes. Snapshot failure MUST NOT stop LIVE.
"""
import json
import os
from pathlib import Path
import tempfile


def archive_closed_day(ledger_path, state):
    folder = Path(ledger_path).parent / "api_football_quota_days"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        raise OSError("Quota history path must not be a symlink")
    day = state["day"]
    # No secrets, URLs, keys, headers, or provider response bodies.
    snapshot = {
        "day": day,
        "remaining": state["remaining"],
        "used": {
            key: value for key, value in state["used"].items()
            if isinstance(key, str) and key.replace("_", "").isalnum()
            and type(value) is int and value >= 0
        },
        "confirmed_api_limit": (
            state.get("confirmed_api_limit")
            if state.get("confirmed_api_limit") in (7500, 75000) else None
        ),
        "quota_status_baselined_day": state.get("quota_status_baselined_day"),
    }
    target = folder / (day + ".json")
    if target.exists():
        return target
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=".daily-", dir=folder)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        # Under the shared ledger lock only one caller can finish this date;
        # link is no-replace even if an operator already stored the summary.
        try:
            os.link(temporary, target)
        except FileExistsError:
            pass
        dirfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target
