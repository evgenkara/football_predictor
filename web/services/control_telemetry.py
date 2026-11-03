from __future__ import annotations

import json
from uuid import UUID

from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime


SCHEMA_VERSIONS = {1, 2}
SOURCE = "local_collector"
MAX_BODY_BYTES = 64 * 1024
MAX_RETAINED_SNAPSHOTS = 288
STATUSES = {"ok", "problem", "unknown", "stale"}
COLLECTOR_NAMES = {"match_center", "calendar", "m20_odds"}
QUOTA_PROVIDERS = {"api_football"}
LEGACY_DELIVERY_NAMES = {"product_sync", "live_delta", "provider_archive"}
V2_DELIVERY_NAMES = {"product_sync", "live_delta", "career", "player", "archive"}


def _aware_datetime(value, field, *, nullable=False):
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO-8601 string")
    parsed = parse_datetime(value)
    if parsed is None or parsed.utcoffset() is None:
        raise ValidationError(f"{field} must include a UTC offset")
    return parsed


def _exact_keys(value, allowed, required, field):
    if not isinstance(value, dict):
        raise ValidationError(f"{field} must be an object")
    keys = set(value)
    if not set(required) <= keys or not keys <= set(allowed):
        raise ValidationError(f"{field} has invalid fields")


def _status(value, field):
    if value not in STATUSES:
        raise ValidationError(f"{field} has invalid status")


def _optional_text(value, field, limit=160):
    if value is not None and (
        not isinstance(value, str) or not value or len(value) > limit
    ):
        raise ValidationError(f"{field} has invalid text")


def _nullable_integer(value, field):
    if value is not None and (type(value) is not int or value < 0):
        raise ValidationError(f"{field} must be a non-negative integer or null")


def validate_envelope(value):
    _exact_keys(
        value,
        {"schema_version", "source", "event_id", "observed_at", "payload"},
        {"schema_version", "source", "event_id", "observed_at", "payload"},
        "snapshot",
    )
    version = value["schema_version"]
    if version not in SCHEMA_VERSIONS:
        raise ValidationError("unsupported schema_version")
    if value["source"] != SOURCE:
        raise ValidationError("unsupported source")
    try:
        event_id = UUID(value["event_id"])
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValidationError("event_id must be a UUID") from exc
    observed_at = _aware_datetime(value["observed_at"], "observed_at")
    payload = validate_payload(value["payload"], schema_version=version)
    return {
        "schema_version": version,
        "source": SOURCE,
        "event_id": event_id,
        "observed_at": observed_at,
        "payload": payload,
    }


def validate_payload(payload, *, schema_version=1):
    _exact_keys(
        payload,
        {"collectors", "quotas", "delivery", "system"},
        {"collectors", "quotas", "delivery", "system"},
        "payload",
    )
    if not all(isinstance(payload[key], list) for key in ("collectors", "quotas", "delivery")):
        raise ValidationError("telemetry sections must be arrays")
    if len(payload["collectors"]) > len(COLLECTOR_NAMES):
        raise ValidationError("too many collectors")
    if len(payload["quotas"]) > len(QUOTA_PROVIDERS):
        raise ValidationError("too many quotas")
    delivery_names = LEGACY_DELIVERY_NAMES if schema_version == 1 else V2_DELIVERY_NAMES
    if len(payload["delivery"]) > len(delivery_names):
        raise ValidationError("too many delivery rows")

    seen = set()
    for index, item in enumerate(payload["collectors"]):
        field = f"collectors[{index}]"
        _exact_keys(item, {"name", "status", "last_success_at", "last_error_at", "detail"}, {"name", "status", "last_success_at", "last_error_at", "detail"}, field)
        if item["name"] not in COLLECTOR_NAMES or item["name"] in seen:
            raise ValidationError(f"{field} has invalid name")
        seen.add(item["name"])
        _status(item["status"], field)
        _aware_datetime(item["last_success_at"], field, nullable=True)
        _aware_datetime(item["last_error_at"], field, nullable=True)
        _optional_text(item["detail"], field)

    seen = set()
    for index, item in enumerate(payload["quotas"]):
        field = f"quotas[{index}]"
        _exact_keys(item, {"provider", "status", "remaining", "limit", "used", "observed_at"}, {"provider", "status", "remaining", "limit", "used", "observed_at"}, field)
        if item["provider"] not in QUOTA_PROVIDERS or item["provider"] in seen:
            raise ValidationError(f"{field} has invalid provider")
        seen.add(item["provider"])
        _status(item["status"], field)
        for key in ("remaining", "limit", "used"):
            _nullable_integer(item[key], f"{field}.{key}")
        _aware_datetime(item["observed_at"], field, nullable=True)

    seen = set()
    for index, item in enumerate(payload["delivery"]):
        field = f"delivery[{index}]"
        if schema_version == 1:
            _validate_v1_delivery(item, field, seen)
        else:
            _validate_v2_delivery(item, field, seen)

    system = payload["system"]
    _exact_keys(system, {"memory_available_bytes", "disk_free_bytes", "disk_total_bytes"}, {"memory_available_bytes", "disk_free_bytes", "disk_total_bytes"}, "system")
    for key in ("memory_available_bytes", "disk_free_bytes", "disk_total_bytes"):
        _nullable_integer(system[key], f"system.{key}")
    return json.loads(json.dumps(payload, ensure_ascii=False))


def _validate_v1_delivery(item, field, seen):
    keys = {"name", "status", "last_run_at", "last_ack_at", "cursor", "detail"}
    _exact_keys(item, keys, keys, field)
    if item["name"] not in LEGACY_DELIVERY_NAMES or item["name"] in seen:
        raise ValidationError(f"{field} has invalid name")
    seen.add(item["name"])
    _status(item["status"], field)
    _aware_datetime(item["last_run_at"], field, nullable=True)
    _aware_datetime(item["last_ack_at"], field, nullable=True)
    _nullable_integer(item["cursor"], f"{field}.cursor")
    _optional_text(item["detail"], field)
    if item["name"] != "provider_archive" and (item["last_ack_at"] is not None or item["cursor"] is not None):
        raise ValidationError(f"{field} cannot claim a persisted ACK")
    if item["status"] == "ok" and (item["name"] != "provider_archive" or item["last_ack_at"] is None):
        raise ValidationError(f"{field} has unverified OK status")


def _validate_v2_delivery(item, field, seen):
    keys = {
        "name", "status", "last_run_at", "last_confirmed_ack_at", "cursor",
        "records_acked_total", "schema", "kind", "run_id", "source_sha", "objects", "detail",
    }
    _exact_keys(item, keys, keys, field)
    name = item["name"]
    if name not in V2_DELIVERY_NAMES or name in seen:
        raise ValidationError(f"{field} has invalid name")
    seen.add(name)
    _status(item["status"], field)
    _aware_datetime(item["last_run_at"], field, nullable=True)
    _aware_datetime(item["last_confirmed_ack_at"], field, nullable=True)
    for key in ("cursor", "records_acked_total", "schema", "objects"):
        _nullable_integer(item[key], f"{field}.{key}")
    for key, limit in (("kind", 64), ("run_id", 64), ("source_sha", 64), ("detail", 160)):
        _optional_text(item[key], f"{field}.{key}", limit=limit)
    has_ack = item["last_confirmed_ack_at"] is not None
    evidence = (item["schema"], item["kind"], item["run_id"], item["source_sha"], item["objects"])
    if has_ack != all(value is not None for value in evidence):
        raise ValidationError(f"{field} has incomplete ACK evidence")
    if item["status"] == "ok" and not has_ack:
        raise ValidationError(f"{field} has unverified OK status")
    if name in {"career", "player", "archive"}:
        if has_ack and (item["cursor"] is None or item["records_acked_total"] is None or item["kind"] != "provider_archive_delta_v1" or item["schema"] != 6):
            raise ValidationError(f"{field} has invalid stream receipt")
    elif item["cursor"] is not None or item["records_acked_total"] is not None:
        raise ValidationError(f"{field} cannot expose a cursor")
