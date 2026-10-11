#!/usr/bin/env python3
"""P36.9: conservative, lock-safe API-Football ledger repair from fresh /status.

Default is preview; --apply is an explicit operation. Uses the same .lock file
as DailyQuota. Never edits budgets, consumer usage, or other collector files.
"""
import argparse
import fcntl
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

EXPECTED_DAILY_LIMIT = 7500
SAFETY_BUFFER = 100
PROTECTED_NAMES = ("odds", "odds_retry", "odds_m20")


def utc_now():
    return datetime.now(timezone.utc)


def validate_ledger(doc, today, limits):
    if not isinstance(doc, dict) or doc.get("day") != today:
        raise RuntimeError("LEDGER DAY MISMATCH: refuse to reconcile")
    remaining = doc.get("remaining")
    used = doc.get("used")
    if type(remaining) is not int or not 0 <= remaining <= EXPECTED_DAILY_LIMIT:
        raise RuntimeError("BAD LEDGER REMAINING")
    if not isinstance(used, dict):
        raise RuntimeError("BAD LEDGER USED")
    for key, count in used.items():
        if not isinstance(key, str) or type(count) is not int or count < 0:
            raise RuntimeError("BAD LEDGER CONSUMER VALUE")
        if key not in limits and key != "prematch_lineups_shadow":
            raise RuntimeError("UNKNOWN CONSUMER: " + key)
        cap = 40 if key == "prematch_lineups_shadow" else limits[key]
        if count > cap:
            raise RuntimeError("CONSUMER OVER CAP: " + key)
    return doc


@contextmanager
def ledger_lock(path):
    lock_path = Path(str(path) + ".lock")
    if not lock_path.is_file():
        raise RuntimeError("SHARED QUOTA LOCK MISSING: " + str(lock_path))
    with lock_path.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def locked_read(path, today, limits):
    with ledger_lock(path):
        return validate_ledger(json.loads(path.read_text()), today, limits)


def provider_status():
    # Do not initialize the quota ledger just to read the API key.
    # ApiFootballClient reads DailyQuota.from_environment in __init__.
    from data_collector.api_football.client import ApiFootballClient
    import requests
    old = os.environ.pop("API_FOOTBALL_QUOTA_LEDGER", None)
    try:
        client = ApiFootballClient(max_retries=0)
    finally:
        if old is not None:
            os.environ["API_FOOTBALL_QUOTA_LEDGER"] = old
    if not client.api_key:
        raise RuntimeError("NO API KEY")
    response = requests.get(
        client.BASE_URL.rstrip("/") + "/status",
        headers={"x-apisports-key": client.api_key},
        timeout=(5, 15),
        allow_redirects=False,
    )
    response.raise_for_status()
    server_date_header = response.headers.get("Date")
    if not server_date_header:
        raise RuntimeError("MISSING SERVER DATE")
    server_date = parsedate_to_datetime(server_date_header).astimezone(timezone.utc)
    checked = utc_now()
    if abs((checked - server_date).total_seconds()) > 180:
        raise RuntimeError("STALE PROVIDER RESPONSE DATE")
    data = response.json()
    if data.get("errors") or not isinstance(data.get("response"), dict):
        raise RuntimeError("PROVIDER STATUS ERROR")
    info = data["response"]
    sub = info.get("subscription") or {}
    req = info.get("requests") or {}
    if sub.get("active") is not True:
        raise RuntimeError("SUBSCRIPTION NOT ACTIVE")
    limit, count = req.get("limit_day"), req.get("current")
    if type(limit) is not int or limit != EXPECTED_DAILY_LIMIT:
        raise RuntimeError("UNEXPECTED PROVIDER LIMIT")
    if type(count) is not int or not 0 <= count <= limit:
        raise RuntimeError("INVALID PROVIDER CONSUMPTION")
    return checked, limit-count, count


def calculate_repair(before, latest, provider_remaining, limits, buffer=SAFETY_BUFFER):
    """Charge everything billed locally since /status request began AGAIN.

    This is deliberately pessimistic: the provider status may already include
    some or all of the concurrent charges. Never modify per-consumer usage.
    """
    if before["day"] != latest["day"]:
        raise RuntimeError("LEDGER ROLLED OVER DURING STATUS CHECK")
    new_charges = 0
    for consumer in set(before["used"]) | set(latest["used"]):
        old = before["used"].get(consumer, 0)
        cur = latest["used"].get(consumer, 0)
        if cur < old:
            raise RuntimeError("CONSUMER COUNTER MOVED BACKWARDS")
        new_charges += cur-old
    optimistic_ceiling = EXPECTED_DAILY_LIMIT - sum(latest["used"].values())
    candidate = max(0, min(provider_remaining-new_charges-buffer, optimistic_ceiling))
    protected = 500 + sum(max(0, limits.get(k, 0)-latest["used"].get(k, 0)) for k in PROTECTED_NAMES)
    return {
        "provider_remaining": provider_remaining,
        "new_local_charges_during_check": new_charges,
        "safety_buffer": buffer,
        "existing_remaining": latest["remaining"],
        "candidate_remaining": candidate,
        "protected_balance": protected,
        "safe_headroom_after": max(0, candidate-protected),
        "increase": max(0, candidate-latest["remaining"]),
    }


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def persist_under_lock(path, old, new, checked, provider_used, result):
    """Requires ledger_lock held. Backup created before atomic replacement."""
    stamp = checked.strftime("%Y%m%dT%H%M%S%fZ")
    backup = path.parent / (path.name + ".pre_p36_9_" + stamp + ".bak")
    payload = (json.dumps(old, sort_keys=True) + "\n").encode()
    with backup.open("xb") as fp:
        fp.write(payload)
        fp.flush()
        os.fsync(fp.fileno())
    os.chmod(backup, 0o600)
    fsync_directory(path.parent)
    saved = dict(new)
    saved["last_p36_9_reconciliation"] = {
        "checked_at_utc": checked.isoformat(),
        "provider_used": provider_used,
        "provider_remaining": result["provider_remaining"],
        "safety_buffer": result["safety_buffer"],
        "new_charges_during_check": result["new_local_charges_during_check"],
        "previous_remaining": old["remaining"],
    }
    fd, tmp = tempfile.mkstemp(prefix=path.name+".p36_9_", dir=path.parent)
    try:
        os.fchmod(fd, stat.S_IMODE(path.stat().st_mode))
        with os.fdopen(fd, "w") as fp:
            json.dump(saved, fp, sort_keys=True)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
        fsync_directory(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return backup


def run(apply):
    root = Path(os.environ.get("PROJECT") or "").resolve()
    path_string = os.environ.get("API_FOOTBALL_QUOTA_LEDGER")
    if not path_string or not root.is_dir():
        raise RuntimeError("PROJECT / LEDGER NOT CONFIGURED")
    path = Path(path_string)
    if not path.is_absolute() or path.resolve() != (root/"logs/api_football_quota.json").resolve():
        raise RuntimeError("NOT THE CANONICAL PRODUCTION QUOTA LEDGER")
    limits = json.loads(os.environ["API_FOOTBALL_QUOTA_BUDGETS"])
    if any(type(v) is not int or v < 0 for v in limits.values()) or sum(limits.values())+40 > 7000:
        raise RuntimeError("BUDGET POLICY INCOMPATIBLE")
    start = utc_now()
    day = start.date().isoformat()
    before = locked_read(path, day, limits)
    checked, provider_remaining, provider_used = provider_status()
    if checked.date().isoformat() != day or utc_now().date().isoformat() != day:
        raise RuntimeError("UTC DATE CHANGED DURING CHECK")
    with ledger_lock(path):
        latest = validate_ledger(json.loads(path.read_text()), day, limits)
        result = calculate_repair(before, latest, provider_remaining, limits)
        print("===== P36.9 STATUS RECONCILIATION =====")
        print("MODE:", "APPLY" if apply else "DRY_RUN")
        print("UTC_DAY:", day)
        print("PROVIDER_USED:", provider_used)
        for k,v in result.items():
            print(k.upper()+":", v)
        if result["increase"] == 0:
            print("NO_INCREASE_NEEDED / LEDGER UNCHANGED")
            return
        if not apply:
            print("DRY_RUN / LEDGER UNCHANGED / NO QUOTA DEBIT")
            return
        changed = dict(latest)
        changed["remaining"] = result["candidate_remaining"]
        backup = persist_under_lock(path, latest, changed, checked, provider_used, result)
        print("APPLIED_REMAINING:", changed["remaining"])
        print("BACKUP:", backup)
        print("COUNTERS_AND_BUDGETS_UNCHANGED / NO LINEUP REQUEST")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Explicitly repair the canonical ledger after fresh status")
    args = parser.parse_args()
    run(args.apply)


if __name__ == "__main__":
    main()
