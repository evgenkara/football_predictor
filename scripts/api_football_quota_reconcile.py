#!/usr/bin/env python3
"""Fail-closed recovery of a shared API-Football quota hold via verified /status.

Called by the existing Match Center timer. /status is documented as uncharged.
Never edits per-consumer counters, increases the local remaining count, or
attempts paid endpoints outside the shared quota ledger.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from data_collector.api_football.quota import DailyQuota

COOLDOWN = timedelta(minutes=5)
PROVIDER_LIMIT = 7500


def verified_remaining(payload):
    if not isinstance(payload, dict) or payload.get("errors"):
        raise ValueError("Invalid /status envelope")
    response = payload.get("response")
    if not isinstance(response, dict):
        raise ValueError("Missing /status response")
    subscription = response.get("subscription")
    if not isinstance(subscription, dict) or subscription.get("active") is not True:
        raise ValueError("API-Football subscription is not confirmed active")
    requests = response.get("requests")
    if not isinstance(requests, dict):
        raise ValueError("Missing /status requests")
    limit, current = requests.get("limit_day"), requests.get("current")
    if type(limit) is not int or limit != PROVIDER_LIMIT:
        raise ValueError("Unexpected provider daily limit")
    if type(current) is not int or not 0 <= current <= limit:
        raise ValueError("Invalid provider daily usage")
    return limit - current


def reconcile_one(quota, get_status, *, now=None):
    """Reconcile one UTC-day hold; injected get_status supports zero-HTTP tests."""
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("Naive UTC clock")
    today = now.astimezone(timezone.utc).date().isoformat()

    # Reserve a single status attempt under the ledger lock; no network
    # request is made while the ledger is locked.
    with quota.state() as state:
        hold = state.get("quota_header_hold")
        if not isinstance(hold, dict) or hold.get("day") != today:
            return "NO_HOLD", None
        if state["day"] != today:
            return "DAY_CHANGED", None
        previous = state.get("quota_reconcile_last_attempt_utc")
        if isinstance(previous, str):
            try:
                since = now - datetime.fromisoformat(previous)
                if timedelta(0) <= since < COOLDOWN:
                    return "COOLDOWN", None
            except (TypeError, ValueError):
                pass
        state["quota_reconcile_last_attempt_utc"] = now.isoformat()
        original_hold = dict(hold)

    try:
        observed = verified_remaining(get_status())
    except Exception as exc:
        return "STATUS_FAILED", type(exc).__name__

    if datetime.now(timezone.utc).date().isoformat() != today:
        return "DAY_CHANGED", None

    with quota.state() as state:
        if state["day"] != today or state.get("quota_header_hold") != original_hold:
            return "STATE_CHANGED", None

        # Never over-credit external or concurrent requests. Retain the
        # valid lower header observation, even if provider /status is higher.
        safe = min(state["remaining"], observed)
        reported = original_hold.get("reported_remaining")
        if type(reported) is int and 0 <= reported <= PROVIDER_LIMIT:
            safe = min(safe, reported)
        state["remaining"] = safe
        state["quota_status_reconciled_utc"] = datetime.now(timezone.utc).isoformat()
        del state["quota_header_hold"]
        return "RECOVERED", safe


def main():
    quota = DailyQuota.from_environment()
    if quota is None or quota.consumer != "match_center":
        print("QUOTA RECOVERY: no authorized shared match_center quota")
        return 2

    def get_status():
        import requests
        from dotenv import load_dotenv
        load_dotenv(PROJECT / ".env")
        key = os.environ.get("API_FOOTBALL_API_KEY")
        if not key:
            raise RuntimeError("API-Football credentials unavailable")
        response = requests.get(
            "https://v3.football.api-sports.io/status",
            headers={"x-apisports-key": key},
            timeout=15,
        )
        response.raise_for_status()
        return response.json()

    result, detail = reconcile_one(quota, get_status)
    if result == "NO_HOLD":
        return 0
    print("QUOTA RECOVERY:", result,
          "remaining=" + str(detail) if result == "RECOVERED" else "")
    return 0 if result in {"RECOVERED", "COOLDOWN", "STATE_CHANGED", "DAY_CHANGED"} else 1


if __name__ == "__main__":
    sys.exit(main())
