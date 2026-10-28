#!/usr/bin/env python3
"""Fail-closed shared API-Football quota recovery via verified /status.

Called by the existing Match Center timer. /status is documented as uncharged.
A confirmed 75k entitlement may rebase a stale free-tier/zero ledger once
per UTC day; per-consumer counts, protections and paid-endpoint limits persist.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from data_collector.api_football.quota import DailyQuota, configured_daily_limit

COOLDOWN = timedelta(minutes=5)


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
    # Only the locally configured, legitimately entitled 7.5k/75k plan
    # passes. Never trust an unexpected tier or upgrade a ledger from
    # configuration alone; archive receipts still confirm paid entitlement.
    if type(limit) is not int or limit != configured_daily_limit():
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
        if type(reported) is int and 0 <= reported <= configured_daily_limit():
            safe = min(safe, reported)
        state["remaining"] = safe
        state["quota_status_reconciled_utc"] = datetime.now(timezone.utc).isoformat()
        if state.get("quota_alert_sent_for") == original_hold.get("observed_at_utc"):
            state["quota_recovery_notice_pending"] = True
        del state["quota_header_hold"]
        return "RECOVERED", safe




STALLED_RECHECK = timedelta(minutes=30)


def repair_stalled_paid_player_pool(quota, get_status, *, now=None):
    """Revalidate a spent-looking paid player pool using authenticated /status.

    Only called by the existing Match Center quota timer. Never turns the
    unverified response headers into credits, never resets consumer usage,
    and discounts every concurrent *actual* debit (not reporting categories).
    """
    from data_collector.api_football.paid_quota_policy import (
        active as paid_active, priority_floor,
    )

    now = now or datetime.now(timezone.utc)
    day = now.astimezone(timezone.utc).date().isoformat()

    def charged(used):
        # full_archive includes player_career/calendar. Those are labels,
        # not additional requests.
        return sum(v for k, v in used.items()
                   if k not in ("player_career", "calendar"))

    with quota.state() as state:
        if state["day"] != day or state.get("quota_header_hold") or not paid_active(state, now=now):
            return "NOT_ELIGIBLE", None
        if state["remaining"] > priority_floor(state, "player"):
            return "NOT_STALLED", None
        prior = state.get("quota_stalled_recheck_attempt_utc")
        if _in_cooldown(prior, now, STALLED_RECHECK):
            return "COOLDOWN", None
        state["quota_stalled_recheck_attempt_utc"] = now.isoformat()
        snapshot = dict(state["used"])
        old = state["remaining"]

    try:
        observed = verified_remaining(get_status())
    except Exception as exc:
        return "STATUS_FAILED", type(exc).__name__
    if datetime.now(timezone.utc).date().isoformat() != day:
        return "DAY_CHANGED", None

    with quota.state() as state:
        if (state["day"] != day or state.get("quota_header_hold")
                or not paid_active(state, now=now)
                or any(state["used"].get(k, 0) < n for k, n in snapshot.items())):
            return "STATE_CHANGED", None
        extra = charged(state["used"]) - charged(snapshot)
        if extra < 0:
            return "STATE_CHANGED", None
        safe = max(0, observed - extra)
        if safe <= state["remaining"]:
            return "NO_CREDIT", state["remaining"]
        # Authenticated same-day /status is authoritative; never credit
        # more than the actual vendor remaining after concurrent charges.
        state["remaining"] = safe
        state["quota_status_reconciled_utc"] = now.isoformat()
        return "REPAIRED", safe


OUTAGE_ALERT_AFTER = timedelta(minutes=15)
ALERT_RETRY_COOLDOWN = timedelta(minutes=30)


def _in_cooldown(value, now, duration):
    if not isinstance(value, str):
        return False
    try:
        elapsed = now - datetime.fromisoformat(value)
        return timedelta(0) <= elapsed < duration
    except (ValueError, TypeError):
        return False


def baseline_once(quota, get_status, *, now=None):
    """Align the first Match Center cycle of each UTC day with real API usage.

    Prevent false header anomalies when another process already used this
    API key. Rebase a stale 7.5k/zero allowance only when the authenticated
    provider confirms the configured 75k tier. Never reset 'used' counters.
    """
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("Naive clock")
    day = now.astimezone(timezone.utc).date().isoformat()
    with quota.state() as state:
        if state["day"] != day or state.get("quota_header_hold"):
            return "NOT_ELIGIBLE", None
        # A 7.5k ledger may already have been baselined today before a
        # genuine provider-side upgrade to 75k. Re-verify once instead of
        # leaving LIVE disabled until midnight. Never skip /status proof.
        if (
            state.get("quota_status_baselined_day") == day
            and not (
                configured_daily_limit() == 75000
                and state.get("confirmed_api_limit") != 75000
            )
        ):
            return "ALREADY_BASELINED", None
        if _in_cooldown(state.get("quota_baseline_last_attempt_utc"), now, COOLDOWN):
            return "COOLDOWN", None
        state["quota_baseline_last_attempt_utc"] = now.isoformat()
        # Snapshot atomic charges under the SAME shared ledger lock. Requests
        # occurring while /status is in flight are conservatively subtracted
        # again even if already included by the provider's reported usage.
        charged_before = dict(state["used"])

    try:
        observed = verified_remaining(get_status())
    except Exception as exc:
        # Keep the existing fail-closed balance when /status is unavailable.
        return "STATUS_FAILED", type(exc).__name__
    if datetime.now(timezone.utc).date().isoformat() != day:
        return "DAY_CHANGED", None

    with quota.state() as state:
        if state["day"] != day or state.get("quota_header_hold"):
            return "STATE_CHANGED", None
        # A 7.5k ledger may already have been baselined today before a
        # genuine provider-side upgrade to 75k. Re-verify once instead of
        # leaving LIVE disabled until midnight. Never skip /status proof.
        if (
            state.get("quota_status_baselined_day") == day
            and not (
                configured_daily_limit() == 75000
                and state.get("confirmed_api_limit") != 75000
            )
        ):
            return "ALREADY_BASELINED", None
        charged_after = state["used"]
        if any(charged_after.get(k, 0) < n for k, n in charged_before.items()):
            return "STATE_CHANGED", None
        charged_during_status = sum(
            n - charged_before.get(k, 0)
            for k, n in charged_after.items()
        )
        safe_observed = max(0, observed - charged_during_status)

        if configured_daily_limit() == 75000:
            # This is an authenticated provider account balance, NOT an
            # arbitrary operator reset. It repairs today's legacy 7.5k/zero
            # ledger after a verified 75k upgrade and never changes 'used'.
            state["remaining"] = safe_observed
            state["confirmed_api_limit"] = 75000
        else:
            # Free-tier /status never raises the local remaining allowance.
            state["remaining"] = min(state["remaining"], safe_observed)
        state["quota_status_baselined_day"] = day
        state["quota_status_baselined_utc"] = datetime.now(timezone.utc).isoformat()
        return "BASELINED", state["remaining"]


def alert_outage(quota, send, *, now=None):
    """One Telegram alert after a prolonged hold, with retry throttling."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date().isoformat()
    with quota.state() as state:
        hold = state.get("quota_header_hold")
        if not isinstance(hold, dict) or hold.get("day") != today:
            return "NO_HOLD"
        incident = hold.get("observed_at_utc")
        if not isinstance(incident, str):
            return "NO_TIMESTAMP"
        try:
            started = datetime.fromisoformat(incident)
            if started.utcoffset() is None or now - started < OUTAGE_ALERT_AFTER:
                return "TOO_EARLY"
        except ValueError:
            return "INVALID_TIMESTAMP"
        if state.get("quota_alert_sent_for") == incident:
            return "ALREADY_SENT"
        if (state.get("quota_alert_attempt_for") == incident
                and _in_cooldown(state.get("quota_alert_attempt_utc"),
                                 now, ALERT_RETRY_COOLDOWN)):
            return "COOLDOWN"
        state["quota_alert_attempt_for"] = incident
        state["quota_alert_attempt_utc"] = now.isoformat()
    try:
        sent = bool(send(
            "🚨 Magicscore API-Football: сбор остановлен защитой квоты "
            "более 15 минут. Автовосстановление /status продолжается. "
            "Ключи и лимиты не отключены."
        ))
    except Exception:
        sent = False
    if sent:
        with quota.state() as state:
            current = state.get("quota_header_hold")
            if isinstance(current, dict) and current.get("observed_at_utc") == incident:
                state["quota_alert_sent_for"] = incident
        return "ALERT_SENT"
    return "ALERT_FAILED"


def notify_recovered(quota, send, *, now=None):
    """Send one recovery notice only if the outage was actually alerted."""
    now = now or datetime.now(timezone.utc)
    with quota.state() as state:
        if (not state.get("quota_recovery_notice_pending")
                or state.get("quota_header_hold")):
            return "NOT_PENDING"
        if _in_cooldown(state.get("quota_recovery_notice_attempt_utc"),
                        now, ALERT_RETRY_COOLDOWN):
            return "COOLDOWN"
        state["quota_recovery_notice_attempt_utc"] = now.isoformat()
    try:
        sent = bool(send(
            "✅ Magicscore API-Football: квота сверена по /status, "
            "блокировка снята. Match Center возобновляет LIVE-обновления."
        ))
    except Exception:
        sent = False
    if sent:
        with quota.state() as state:
            state.pop("quota_recovery_notice_pending", None)
        return "RECOVERY_SENT"
    return "RECOVERY_NOTICE_FAILED"


def _send_telegram(text):
    from data_collector.notifications.telegram import TelegramNotifier
    return TelegramNotifier().send(text)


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
        baseline_result, remaining = baseline_once(quota, get_status)
        if baseline_result in {"BASELINED", "STATUS_FAILED"}:
            print("QUOTA DAILY BASELINE:", baseline_result,
                  "remaining=" + str(remaining) if baseline_result == "BASELINED" else "")
        # Paid player queue may stall after a conservative, irreversible
        # min(header, ledger) update. Recheck only at the protected floor,
        # at most once per 30 minutes using authenticated /status.
        if baseline_result == "ALREADY_BASELINED":
            fix, corrected = repair_stalled_paid_player_pool(quota, get_status)
            if fix in ("REPAIRED", "STATUS_FAILED"):
                print("QUOTA PLAYER STALL:", fix, "remaining=" + str(corrected))
        return 0

    if result == "RECOVERED":
        print("QUOTA RECOVERY: RECOVERED remaining=" + str(detail))
        notify_recovered(quota, _send_telegram)
        return 0

    print("QUOTA RECOVERY:", result)
    if result in {"STATUS_FAILED", "COOLDOWN", "STATE_CHANGED"}:
        alert_outage(quota, _send_telegram)
    return 0 if result in {"COOLDOWN", "STATE_CHANGED", "DAY_CHANGED"} else 1


if __name__ == "__main__":
    sys.exit(main())
