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

    snapshot = ControlTelemetrySnapshot.objects.filter(
        source=ControlTelemetrySnapshot.SOURCE_LOCAL_COLLECTOR
    ).first()
    now = timezone.now()
    is_stale = snapshot is not None and now - snapshot.observed_at > STALE_AFTER
    payload = deepcopy(snapshot.payload) if snapshot else {
        "collectors": [], "quotas": [], "delivery": [], "system": {}
    }
    for row in payload["collectors"]:
        for field in ("last_success_at", "last_error_at"):
            if row[field]:
                row[field] = parse_datetime(row[field])
    for row in payload["quotas"]:
        if row["observed_at"]:
            row["observed_at"] = parse_datetime(row["observed_at"])
    for row in payload["delivery"]:
        if row["last_run_at"]:
            row["last_run_at"] = parse_datetime(row["last_run_at"])
        if row["last_ack_at"]:
            row["last_ack_at"] = parse_datetime(row["last_ack_at"])
    response = render(request, "web/control_center.html", {
        "snapshot": snapshot,
        "payload": payload,
        "is_stale": is_stale,
        "connection_status": (
            "stale" if is_stale else "ok" if snapshot else "missing"
        ),
    })
    return _private(response)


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
