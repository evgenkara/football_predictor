from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from data_collector.services.control_v3 import (
    attach_data_freshness, collector_rows, data_rows, model_rows, quota_v3,
    system_v3, uninstrumented_quota_rows,
)


SERVICE_ROWS = {
    "match_center": (
        "magicscore-match-center-sync.service", timedelta(minutes=10)
    ),
    "calendar": ("magicscore-full-archive@recent.service", None),
    "m20_odds": ("magicscore-m20-odds.service", timedelta(minutes=90)),
}
DELIVERY_SERVICES = {
    "product_sync": (
        "magicscore-full-product-sync.service", timedelta(hours=7)
    ),
    "provider_archive": (
        "magicscore-provider-product-sync.service", timedelta(minutes=30)
    ),
}
MAX_LEDGER_BYTES = 64 * 1024
MAX_RECEIPT_BYTES = 4096
REPORTING_ONLY_QUOTA_KEYS = {"player_career", "calendar"}
ACK_RUN_MATCH_WINDOW = timedelta(minutes=5)
DELIVERY_RECEIPTS = {
    "product_sync": ("full_product_sync_v1.receipt.json", timedelta(hours=7)),
    "career": ("career_v1.receipt.json", timedelta(minutes=30)),
    "player": ("player_v1.receipt.json", timedelta(minutes=30)),
    "archive": ("archive_v1.receipt.json", timedelta(minutes=30)),
}


def _uptime_seconds():
    try:
        return float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _iso_from_monotonic(raw, *, now, uptime):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0 or uptime is None:
        return None
    boot_time = now - timedelta(seconds=uptime)
    return (boot_time + timedelta(microseconds=value)).isoformat()


def _service_state(unit, *, now=None, stale_after=None):
    now = now or datetime.now(timezone.utc)
    try:
        completed = subprocess.run(
            [
                "systemctl", "show", unit, "--no-pager",
                "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus,InactiveEnterTimestampMonotonic,ActiveEnterTimestampMonotonic",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return {"status": "unknown", "last_success_at": None, "last_error_at": None, "detail": "systemd недоступен"}
    values = {}
    for line in completed.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value
    if completed.returncode != 0 or values.get("LoadState") != "loaded":
        return {"status": "unknown", "last_success_at": None, "last_error_at": None, "detail": "unit не найден"}
    uptime = _uptime_seconds()
    inactive_at = _iso_from_monotonic(
        values.get("InactiveEnterTimestampMonotonic"),
        now=now,
        uptime=uptime,
    )
    active_at = _iso_from_monotonic(
        values.get("ActiveEnterTimestampMonotonic"),
        now=now,
        uptime=uptime,
    )
    active_state = values.get("ActiveState")
    sub_state = values.get("SubState")
    result = values.get("Result")
    exit_status = values.get("ExecMainStatus")

    if active_state == "failed":
        return {
            "status": "problem", "last_success_at": None,
            "last_error_at": inactive_at or active_at,
            "detail": f"systemd: {result or active_state}",
        }
    if active_state == "active":
        return {
            "status": "unknown", "last_success_at": None,
            "last_error_at": None,
            "detail": (
                f"работает ({sub_state or 'active'}); "
                "завершённый цикл не подтверждён"
            ),
        }
    if result and result != "success":
        return {
            "status": "problem", "last_success_at": None,
            "last_error_at": inactive_at or active_at,
            "detail": f"systemd: {result}",
        }
    if (
        active_state == "inactive"
        and result == "success"
        and exit_status in ("", "0")
        and inactive_at
    ):
        completed_at = datetime.fromisoformat(inactive_at)
        if stale_after is not None and now - completed_at > stale_after:
            return {
                "status": "problem", "last_success_at": inactive_at,
                "last_error_at": None, "detail": "последний запуск устарел",
            }
        return {
            "status": "ok", "last_success_at": inactive_at,
            "last_error_at": None, "detail": None,
        }
    return {"status": "unknown", "last_success_at": None, "last_error_at": None, "detail": "результат цикла неизвестен"}


def _quota_row(now, project_root):
    path_text = os.getenv("API_FOOTBALL_QUOTA_LEDGER", "")
    limit_text = os.getenv("API_FOOTBALL_DAILY_LIMIT", "")
    unknown = {
        "provider": "api_football", "status": "unknown",
        "remaining": None, "limit": None, "used": None, "observed_at": None,
    }
    path = (
        Path(path_text)
        if path_text
        else Path(project_root) / "logs/api_football_quota.json"
    )
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_LEDGER_BYTES:
            return unknown
        value = json.loads(path.read_text(encoding="utf-8"))
        remaining = value.get("remaining")
        used_values = value.get("used")
        if (
            type(remaining) is not int or remaining < 0
            or not isinstance(used_values, dict)
            or any(type(item) is not int or item < 0 for item in used_values.values())
        ):
            return unknown
        ledger_day = value.get("day")
        current = ledger_day == now.date().isoformat()
        confirmed_paid = (
            current
            and value.get("confirmed_api_limit") == 75000
            and value.get("quota_status_baselined_day") == ledger_day
        )
        # A configured paid tier is not proof of entitlement. The legacy
        # 7.5k mode remains displayable, while 75k needs today's verified
        # /status marker in the authoritative ledger.
        limit = (
            75000 if confirmed_paid
            else 7500 if limit_text == "7500"
            else None
        )
        observed = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
        return {
            "provider": "api_football",
            "status": "ok" if current else "problem",
            "remaining": remaining,
            "limit": limit,
            "used": sum(
                count for key, count in used_values.items()
                if key not in REPORTING_ONLY_QUOTA_KEYS
            ),
            "observed_at": observed,
        }
    except (OSError, ValueError, json.JSONDecodeError):
        return unknown


def _ack_cursor(path):
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 32:
            return None, None
        raw = path.read_text(encoding="ascii").strip()
        value = int(raw)
        if value < 0 or raw != str(value):
            return None, None
        committed_at = datetime.fromtimestamp(
            path.stat().st_mtime, tz=timezone.utc
        ).isoformat()
        return value, committed_at
    except (OSError, ValueError):
        return None, None


def _delivery_row(
    name, unit, *, now, stale_after, cursor=None, cursor_ack_at=None
):
    state = _service_state(unit, now=now, stale_after=stale_after)
    last_run_at = state["last_success_at"]
    matched_ack = None
    if cursor_ack_at and last_run_at:
        ack_time = datetime.fromisoformat(cursor_ack_at)
        run_time = datetime.fromisoformat(last_run_at)
        if abs(ack_time - run_time) <= ACK_RUN_MATCH_WINDOW:
            matched_ack = cursor_ack_at

    if state["status"] == "problem":
        status = "problem"
        detail = state["detail"]
    elif name == "provider_archive" and matched_ack:
        status = "ok"
        detail = None
    else:
        status = "unknown"
        detail = (
            "успешный запуск сервиса; remote ACK отдельно не подтверждён"
            if last_run_at
            else state["detail"]
        )
    return {
        "name": name,
        "status": status,
        "last_run_at": last_run_at,
        "last_ack_at": matched_ack,
        "cursor": cursor,
        "detail": detail,
    }


def _live_delta_row(project_root):
    path = Path(project_root) / "logs/magicscore_live_delta_checkpoint.txt"
    try:
        raw = path.read_text(encoding="utf-8").strip()
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        return {
            "name": "live_delta", "status": "unknown",
            "last_run_at": parsed.isoformat(),
            "last_ack_at": None, "cursor": None,
            "detail": "локальный checkpoint; remote ACK не подтверждён",
        }
    except (OSError, ValueError):
        return {
            "name": "live_delta", "status": "unknown",
            "last_run_at": None, "last_ack_at": None,
            "cursor": None, "detail": None,
        }


def _read_delivery_receipt(path, *, expected_name):
    """Read only the small ACK receipt written atomically by delivery scripts."""
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECEIPT_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        allowed = {
            "version", "name", "last_success_at", "received_at",
            "schema", "kind", "run_id", "source_sha", "objects",
            "cursor", "records_acked_total",
        }
        if not isinstance(value, dict) or set(value) - allowed:
            return None
        if value.get("version") != 1 or value.get("name") != expected_name:
            return None
        ack = datetime.fromisoformat(value["last_success_at"].replace("Z", "+00:00"))
        received = datetime.fromisoformat(value["received_at"].replace("Z", "+00:00"))
        if ack.utcoffset() is None or received.utcoffset() is None or received < ack - timedelta(minutes=5):
            return None
        if type(value.get("schema")) is not int or value["schema"] not in (5, 6, 7):
            return None
        if not isinstance(value.get("kind"), str) or not value["kind"]:
            return None
        if not isinstance(value.get("run_id"), str) or not value["run_id"] or len(value["run_id"]) > 64:
            return None
        source_sha = value.get("source_sha")
        if not isinstance(source_sha, str) or len(source_sha) != 64 or any(c not in "0123456789abcdef" for c in source_sha):
            return None
        if type(value.get("objects")) is not int or value["objects"] < 0:
            return None
        if expected_name in {"career", "player", "archive"}:
            if value["schema"] != 6 or value["kind"] != "provider_archive_delta_v1":
                return None
            for key in ("cursor", "records_acked_total"):
                if type(value.get(key)) is not int or value[key] < 0:
                    return None
        elif "cursor" in value or "records_acked_total" in value:
            return None
        return value
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def _v2_delivery_row(name, *, unit_state, receipt, now, stale_after):
    last_run_at = unit_state["last_success_at"]
    if unit_state["status"] == "problem":
        status, detail = "problem", unit_state["detail"]
    elif receipt is None:
        status, detail = "unknown", "подтверждённый receipt отсутствует"
    else:
        ack_at = datetime.fromisoformat(receipt["last_success_at"].replace("Z", "+00:00"))
        if now - ack_at > stale_after:
            status, detail = "stale", "последний подтверждённый ACK устарел"
        else:
            status, detail = "ok", None
    return {
        "name": name,
        "status": status,
        "last_run_at": last_run_at,
        "last_confirmed_ack_at": receipt["last_success_at"] if receipt else None,
        "cursor": receipt.get("cursor") if receipt else None,
        "records_acked_total": receipt.get("records_acked_total") if receipt else None,
        "schema": receipt.get("schema") if receipt else None,
        "kind": receipt.get("kind") if receipt else None,
        "run_id": receipt.get("run_id") if receipt else None,
        "source_sha": receipt.get("source_sha") if receipt else None,
        "objects": receipt.get("objects") if receipt else None,
        "detail": detail,
    }


def _v2_live_delta_row(project_root, *, now=None):
    """Report only importer-verified LIVE delivery, never a local checkpoint as ACK."""
    now = now or datetime.now(timezone.utc)
    legacy = _live_delta_row(project_root)
    receipt = _read_delivery_receipt(
        Path(project_root) / "artifacts/provider_product_delivery/live_delta_v1.receipt.json",
        expected_name="live_delta",
    )
    if receipt is not None and (
        receipt["schema"] != 5 or receipt["kind"] != "live_delta_v1"
    ):
        receipt = None
    if receipt is None:
        status, detail = "unknown", legacy["detail"]
        if not detail:
            detail = "подтверждённый VPS ACK отсутствует"
    else:
        ack_at = datetime.fromisoformat(receipt["last_success_at"].replace("Z", "+00:00"))
        if ack_at > now + timedelta(minutes=5):
            receipt = None
            status, detail = "unknown", "некорректное время VPS ACK"
        elif now - ack_at > timedelta(hours=6):
            status, detail = "stale", "последняя подтверждённая отправка старше 6 ч"
        else:
            status, detail = "ok", None
    return {
        "name": "live_delta", "status": status,
        "last_run_at": legacy["last_run_at"],
        "last_confirmed_ack_at": receipt["last_success_at"] if receipt else None,
        "cursor": None, "records_acked_total": None,
        "schema": receipt["schema"] if receipt else None,
        "kind": receipt["kind"] if receipt else None,
        "run_id": receipt["run_id"] if receipt else None,
        "source_sha": receipt["source_sha"] if receipt else None,
        "objects": receipt["objects"] if receipt else None,
        "detail": detail,
    }


def _memory_available():
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def build_control_envelope(*, project_root, now=None):
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    uptime = _uptime_seconds()
    collectors = attach_data_freshness(collector_rows(now, uptime), project_root, now=now)
    receipt_root = Path(project_root) / "artifacts/provider_product_delivery"
    product_state = _service_state(
        DELIVERY_SERVICES["product_sync"][0], now=now,
        stale_after=DELIVERY_SERVICES["product_sync"][1],
    )
    provider_state = _service_state(
        DELIVERY_SERVICES["provider_archive"][0], now=now,
        stale_after=DELIVERY_SERVICES["provider_archive"][1],
    )
    delivery = []
    for name in ("product_sync", "career", "player", "archive"):
        filename, stale_after = DELIVERY_RECEIPTS[name]
        receipt = _read_delivery_receipt(receipt_root / filename, expected_name=name)
        delivery.append(_v2_delivery_row(
            name,
            unit_state=product_state if name == "product_sync" else provider_state,
            receipt=receipt, now=now, stale_after=stale_after,
        ))
    delivery.insert(1, _v2_live_delta_row(project_root, now=now))
    return {
        "schema_version": 3,
        "source": "local_collector",
        "event_id": str(uuid4()),
        "observed_at": now.astimezone(timezone.utc).isoformat(),
        "payload": {
            "collectors": collectors,
            "quotas": [quota_v3(now.astimezone(timezone.utc), project_root), *uninstrumented_quota_rows()],
            "delivery": delivery,
            "data": data_rows(project_root, now=now),
            "models": model_rows(project_root),
            "system": system_v3(project_root, uptime),
        },
    }
