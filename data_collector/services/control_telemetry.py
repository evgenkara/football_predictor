from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


SERVICE_ROWS = {
    "match_center": "magicscore-match-center-sync.service",
    "calendar": "magicscore-full-archive@recent.service",
    "m20_odds": "magicscore-m20-odds.service",
}
DELIVERY_SERVICES = {
    "product_sync": "magicscore-full-product-sync.service",
    "provider_archive": "magicscore-provider-product-sync.service",
}
MAX_LEDGER_BYTES = 64 * 1024


def _iso_from_usec(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return datetime.fromtimestamp(value / 1_000_000, tz=timezone.utc).isoformat()


def _service_state(unit):
    try:
        completed = subprocess.run(
            [
                "systemctl", "show", unit, "--no-pager",
                "--property=LoadState,ActiveState,Result,ExecMainStatus,InactiveEnterTimestampUSec,ActiveEnterTimestampUSec",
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
    timestamp = _iso_from_usec(
        values.get("InactiveEnterTimestampUSec")
        or values.get("ActiveEnterTimestampUSec")
    )
    result = values.get("Result")
    exit_status = values.get("ExecMainStatus")
    if result == "success" and exit_status in ("", "0"):
        return {"status": "ok", "last_success_at": timestamp, "last_error_at": None, "detail": None}
    if result and result != "success":
        return {"status": "problem", "last_success_at": None, "last_error_at": timestamp, "detail": f"systemd: {result}"}
    return {"status": "unknown", "last_success_at": None, "last_error_at": None, "detail": "результат цикла неизвестен"}


def _quota_row(now):
    path_text = os.getenv("API_FOOTBALL_QUOTA_LEDGER", "")
    limit_text = os.getenv("API_FOOTBALL_DAILY_LIMIT", "")
    unknown = {
        "provider": "api_football", "status": "unknown",
        "remaining": None, "limit": None, "used": None, "observed_at": None,
    }
    if not path_text:
        return unknown
    path = Path(path_text)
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
        limit = int(limit_text) if limit_text in {"7500", "75000"} else None
        ledger_day = value.get("day")
        current = ledger_day == now.date().isoformat()
        observed = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
        return {
            "provider": "api_football",
            "status": "ok" if current else "problem",
            "remaining": remaining,
            "limit": limit,
            "used": sum(used_values.values()),
            "observed_at": observed,
        }
    except (OSError, ValueError, json.JSONDecodeError):
        return unknown


def _numeric_cursor(path):
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 32:
            return None
        raw = path.read_text(encoding="ascii").strip()
        value = int(raw)
        return value if value >= 0 and raw == str(value) else None
    except (OSError, ValueError):
        return None


def _delivery_row(name, unit, *, cursor=None):
    state = _service_state(unit)
    return {
        "name": name,
        "status": state["status"],
        "last_ack_at": state["last_success_at"],
        "cursor": cursor,
        "detail": state["detail"],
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
            "last_ack_at": parsed.isoformat(), "cursor": None,
            "detail": "локальный checkpoint; remote ACK не подтверждён",
        }
    except (OSError, ValueError):
        return {
            "name": "live_delta", "status": "unknown",
            "last_ack_at": None, "cursor": None, "detail": None,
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
    collectors = []
    for name, unit in SERVICE_ROWS.items():
        collectors.append({"name": name, **_service_state(unit)})
    delivery = [
        _delivery_row(
            name,
            unit,
            cursor=(
                _numeric_cursor(
                    Path(project_root)
                    / "artifacts/provider_product_delivery/v1.cursor"
                )
                if name == "provider_archive"
                else None
            ),
        )
        for name, unit in DELIVERY_SERVICES.items()
    ]
    delivery.insert(1, _live_delta_row(project_root))
    try:
        disk = shutil.disk_usage(project_root)
        disk_free, disk_total = disk.free, disk.total
    except OSError:
        disk_free = disk_total = None
    return {
        "schema_version": 1,
        "source": "local_collector",
        "event_id": str(uuid4()),
        "observed_at": now.astimezone(timezone.utc).isoformat(),
        "payload": {
            "collectors": collectors,
            "quotas": [_quota_row(now.astimezone(timezone.utc))],
            "delivery": delivery,
            "system": {
                "memory_available_bytes": _memory_available(),
                "disk_free_bytes": disk_free,
                "disk_total_bytes": disk_total,
            },
        },
    }
