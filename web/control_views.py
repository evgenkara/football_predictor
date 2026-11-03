from __future__ import annotations

import hashlib
import hmac
import json
import time
from copy import deepcopy
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponseNotFound, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from .models import ControlTelemetrySnapshot
from .services.control_telemetry import (
    MAX_BODY_BYTES,
    MAX_RETAINED_SNAPSHOTS,
    validate_envelope,
)


SIGNATURE_WINDOW_SECONDS = 300
STALE_AFTER = timedelta(minutes=10)

# Presentation only. Collector identifiers and signed telemetry remain stable.
COLLECTOR_GROUPS = (
    ("Матчи и LIVE", ("match_center", "calendar", "results", "standings")),
    ("Источники API", ("api_archive", "bsd", "goal")),
    ("Коэффициенты", ("free_odds", "odds_retry", "odds_late", "m20_odds", "t24_odds", "t48_prematch")),
    ("Игроки", ("player_career",)),
    ("Синхронизация", ("provider_delivery", "incremental_product_sync", "product_sync", "product_context")),
)
COLLECTOR_TITLES = {
    "match_center": "Матч-центр", "calendar": "Календарь",
    "results": "Результаты", "standings": "Турнирные таблицы",
    "api_archive": "Архив API-Football", "bsd": "BSD", "goal": "GOAL",
    "free_odds": "Бесплатные коэффициенты", "odds_retry": "Коэффициенты: повтор",
    "odds_late": "Коэффициенты: поздние", "m20_odds": "M20 Odds",
    "t24_odds": "T24 Odds", "t48_prematch": "Прематч T48",
    "player_career": "Карьеры игроков", "provider_delivery": "Доставка архива",
    "incremental_product_sync": "Product Sync", "product_sync": "Full Product Sync",
    "product_context": "Контекст матчей",
}
DATA_TITLES = {
    "calendar_14d": "Обновление календаря", "live_delta_local": "LIVE Delta (локально)",
    "provider_daily_report": "Суточный отчёт", "schedule_upcoming_14d": "Матчи на 14 дней",
    "prematch_analytics_14d": "С предматчевой аналитикой",
    "live_score": "LIVE: счёт", "live_events": "LIVE: события",
    "live_statistics": "LIVE: статистика", "live_lineups": "LIVE: составы",
    "player_useful_daily": "Новые сезоны игроков", "player_queue": "Очередь игроков",
    "player_capability_coverage": "Полнота профилей", "vps_publication": "Публикация на VPS",
    "provider_http_2xx": "Ответы 2xx", "provider_http_errors": "Ошибки источников",
    "provider_http_429": "Ограничения 429",
}


def _group_collectors(rows):
    by_name = {row["name"]: row for row in rows}
    grouped, included = [], set()
    for title, names in COLLECTOR_GROUPS + (("Другие сервисы", tuple(
        name for name in by_name if name not in {
            item for _, members in COLLECTOR_GROUPS for item in members
        }
    )),):
        group_rows = []
        for name in names:
            if name not in by_name or name in included:
                continue
            item = by_name[name]
            item["display_name"] = COLLECTOR_TITLES.get(name, name)
            group_rows.append(item)
            included.add(name)
        if group_rows:
            grouped.append({
                "title": title, "rows": group_rows,
                "problem_count": sum(r["status"] in ("problem", "stale") for r in group_rows),
                "running_count": sum(bool(r.get("unit_running")) for r in group_rows),
            })
    return grouped




def _private(response):
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex,nofollow"
    return response


def _failure(status):
    return _private(JsonResponse({"ok": False}, status=status))


@never_cache
def control_center(request):
    if not request.user.is_authenticated or not request.user.is_superuser:
        return _private(HttpResponseNotFound())

    snapshots = list(ControlTelemetrySnapshot.objects.filter(
        source=ControlTelemetrySnapshot.SOURCE_LOCAL_COLLECTOR
    )[:MAX_RETAINED_SNAPSHOTS])
    snapshot = snapshots[0] if snapshots else None
    now = timezone.now()
    is_stale = snapshot is not None and now - snapshot.observed_at > STALE_AFTER
    payload = deepcopy(snapshot.payload) if snapshot else {
        "collectors": [], "quotas": [], "delivery": [], "data": [],
        "models": [], "system": {}
    }
    for row in payload["collectors"]:
        for field in ("last_completed_at", "last_success_at", "last_error_at", "next_run_at", "process_started_at", "data_fresh_at"):
            if row.get(field):
                row[field] = parse_datetime(row[field])
    for row in payload["quotas"]:
        for field in ("observed_at", "provider_confirmed_at", "ledger_observed_at"):
            if row.get(field):
                row[field] = parse_datetime(row[field])
    for row in payload["delivery"]:
        if row["last_run_at"]:
            row["last_run_at"] = parse_datetime(row["last_run_at"])
        ack_field = "last_confirmed_ack_at" if snapshot and snapshot.schema_version >= 2 else "last_ack_at"
        if row.get(ack_field):
            row[ack_field] = parse_datetime(row[ack_field])
    progress_history = []
    for row in payload.get("data", []):
        if row.get("observed_at"):
            row["observed_at"] = parse_datetime(row["observed_at"])
    for row in payload.get("models", []):
        for field in ("interval_start", "interval_end", "generated_at", "latest_settlement_at"):
            if row.get(field):
                row[field] = parse_datetime(row[field])
    if snapshot and snapshot.schema_version >= 2:
        _add_delivery_progress(payload["delivery"], snapshots, now)
        progress_history = _progress_history(snapshots)
    collector_groups = _group_collectors(payload["collectors"]) if snapshot and snapshot.schema_version == 3 else []
    data_measured, data_missing = [], []
    for item in payload.get("data", []):
        item["display_name"] = DATA_TITLES.get(item["name"], item["name"])
        (data_missing if item.get("value") is None and item.get("total") is None else data_measured).append(item)
    incidents = []
    if is_stale:
        incidents.append("Heartbeat локального контура устарел")
    for row in payload.get("collectors", []):
        if row.get("status") in {"problem", "stale"}:
            label = COLLECTOR_TITLES.get(row.get("name"), row.get("name"))
            incidents.append(f"{label}: {row.get('detail') or 'ошибка или просроченный запуск'}")
    # Stale provider quota evidence is not an outage. Its uncertainty
    # belongs in the quota card, not in the actionable incident list.
    response = render(request, "web/control_center.html", {
        "snapshot": snapshot,
        "payload": payload,
        "is_stale": is_stale,
        "connection_status": (
            "stale" if is_stale else "ok" if snapshot else "missing"
        ),
        "progress_history": progress_history,
        "collector_groups": collector_groups,
        "data_measured": data_measured,
        "data_missing": data_missing,
        "incidents": incidents[:8],
    })
    return _private(response)


def _snapshot_rows(snapshot):
    if snapshot.schema_version not in (2, 3) or not isinstance(snapshot.payload, dict):
        return {}
    rows = snapshot.payload.get("delivery")
    if not isinstance(rows, list):
        return {}
    return {row.get("name"): row for row in rows if isinstance(row, dict)}


def _add_delivery_progress(current_rows, snapshots, now):
    current = {row["name"]: row for row in current_rows}
    older = [item for item in snapshots[1:] if item.schema_version in (2, 3)]
    previous = _snapshot_rows(older[0]) if older else {}
    for name, row in current.items():
        row["cursor_delta"] = None
        row["records_acked_1h"] = None
        row["records_acked_24h"] = None
        if name not in {"career", "player", "archive"}:
            continue
        old_cursor = previous.get(name, {}).get("cursor")
        if type(row.get("cursor")) is int and type(old_cursor) is int and row["cursor"] >= old_cursor:
            row["cursor_delta"] = row["cursor"] - old_cursor
        for hours, key in ((1, "records_acked_1h"), (24, "records_acked_24h")):
            baseline = next(
                (item for item in older if item.observed_at <= now - timedelta(hours=hours)),
                None,
            )
            old_total = _snapshot_rows(baseline).get(name, {}).get("records_acked_total") if baseline else None
            total = row.get("records_acked_total")
            if type(total) is int and type(old_total) is int and total >= old_total:
                row[key] = total - old_total


def _progress_history(snapshots):
    history = []
    previous = None
    for snapshot in reversed([item for item in snapshots if item.schema_version in (2, 3)]):
        rows = _snapshot_rows(snapshot)
        cursors = tuple(rows.get(name, {}).get("cursor") for name in ("career", "player", "archive"))
        if cursors != previous:
            history.append({
                "observed_at": snapshot.observed_at,
                "career": cursors[0], "player": cursors[1], "archive": cursors[2],
            })
            previous = cursors
    return history[-12:]


@csrf_exempt
def control_ingest(request):
    if request.method != "POST":
        response = _failure(405)
        response["Allow"] = "POST"
        return response
    if request.content_type != "application/json":
        return _failure(415)
    secret = settings.MAGICSCORE_CONTROL_INGEST_SECRET
    if not secret or len(secret.encode("utf-8")) < 32:
        return _failure(503)

    content_length = request.headers.get("Content-Length")
    try:
        if content_length is not None and int(content_length) > MAX_BODY_BYTES:
            return _failure(413)
    except ValueError:
        return _failure(400)
    body = request.body
    if not body or len(body) > MAX_BODY_BYTES:
        return _failure(413 if len(body) > MAX_BODY_BYTES else 400)

    timestamp = request.headers.get("X-Magicscore-Timestamp", "")
    signature = request.headers.get("X-Magicscore-Signature", "")
    try:
        signed_at = int(timestamp)
    except (TypeError, ValueError):
        return _failure(401)
    if abs(int(time.time()) - signed_at) > SIGNATURE_WINDOW_SECONDS:
        return _failure(401)

    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return _failure(401)

    try:
        decoded = json.loads(body)
        clean = validate_envelope(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
        return _failure(400)

    if ControlTelemetrySnapshot.objects.filter(event_id=clean["event_id"]).exists():
        return _failure(409)
    try:
        with transaction.atomic():
            snapshot = ControlTelemetrySnapshot(**clean)
            snapshot.full_clean()
            snapshot.save(force_insert=True)
    except IntegrityError:
        return _failure(409)
    except ValidationError:
        return _failure(400)

    retained_ids = list(
        ControlTelemetrySnapshot.objects.filter(source=clean["source"])
        .values_list("id", flat=True)[MAX_RETAINED_SNAPSHOTS:]
    )
    if retained_ids:
        ControlTelemetrySnapshot.objects.filter(id__in=retained_ids).delete()
    return _private(JsonResponse({"ok": True}, status=202))
