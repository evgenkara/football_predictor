from __future__ import annotations

import json
from uuid import UUID

from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime


SCHEMA_VERSIONS = {1, 2, 3}
SOURCE = "local_collector"
MAX_BODY_BYTES = 64 * 1024
MAX_RETAINED_SNAPSHOTS = 288
STATUSES = {"ok", "problem", "unknown", "stale", "disabled"}
COLLECTOR_NAMES = {"match_center", "calendar", "m20_odds"}
V3_COLLECTOR_NAMES = {
    "match_center", "calendar", "api_archive", "bsd", "goal", "free_odds",
    "odds_retry", "odds_late", "m20_odds", "t24_odds", "t48_prematch",
    "player_career", "provider_delivery", "incremental_product_sync",
    "product_sync", "product_context",
    "results", "standings",
}
QUOTA_PROVIDERS = {"api_football", "bsd", "goal", "propline", "the_odds_api"}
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


def _nullable_number(value, field):
    if value is not None and (type(value) not in (int, float) or value != value):
        raise ValidationError(f"{field} must be a finite number or null")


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
    payload_keys = {"collectors", "quotas", "delivery", "system"}
    if schema_version == 3:
        payload_keys |= {"data", "models"}
    _exact_keys(
        payload,
        payload_keys,
        payload_keys,
        "payload",
    )
    list_keys = ("collectors", "quotas", "delivery", "data", "models") if schema_version == 3 else ("collectors", "quotas", "delivery")
    if not all(isinstance(payload[key], list) for key in list_keys):
        raise ValidationError("telemetry sections must be arrays")
    collector_names = V3_COLLECTOR_NAMES if schema_version == 3 else COLLECTOR_NAMES
    if len(payload["collectors"]) > len(collector_names):
        raise ValidationError("too many collectors")
    if len(payload["quotas"]) > len(QUOTA_PROVIDERS):
        raise ValidationError("too many quotas")
    delivery_names = LEGACY_DELIVERY_NAMES if schema_version == 1 else V2_DELIVERY_NAMES
    if len(payload["delivery"]) > len(delivery_names):
        raise ValidationError("too many delivery rows")

    seen = set()
    for index, item in enumerate(payload["collectors"]):
        field = f"collectors[{index}]"
        if schema_version == 3:
            _validate_v3_collector(item, field, seen)
            continue
        _exact_keys(item, {"name", "status", "last_success_at", "last_error_at", "detail"}, {"name", "status", "last_success_at", "last_error_at", "detail"}, field)
        if item["name"] not in collector_names or item["name"] in seen:
            raise ValidationError(f"{field} has invalid name")
        seen.add(item["name"])
        _status(item["status"], field)
        _aware_datetime(item["last_success_at"], field, nullable=True)
        _aware_datetime(item["last_error_at"], field, nullable=True)
        _optional_text(item["detail"], field)

    seen = set()
    for index, item in enumerate(payload["quotas"]):
        field = f"quotas[{index}]"
        if schema_version == 3:
            _validate_v3_quota(item, field, seen)
            continue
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

    if schema_version == 3:
        _validate_v3_data(payload["data"])
        _validate_v3_models(payload["models"])
        _validate_v3_system(payload["system"])
        return json.loads(json.dumps(payload, ensure_ascii=False))

    system = payload["system"]
    _exact_keys(system, {"memory_available_bytes", "disk_free_bytes", "disk_total_bytes"}, {"memory_available_bytes", "disk_free_bytes", "disk_total_bytes"}, "system")
    for key in ("memory_available_bytes", "disk_free_bytes", "disk_total_bytes"):
        _nullable_integer(system[key], f"system.{key}")
    return json.loads(json.dumps(payload, ensure_ascii=False))


def _validate_v3_collector(item, field, seen):
    keys = {
        "name", "unit", "timer", "mode", "status", "unit_running",
        "last_completed_at", "last_success_at", "last_error_at", "next_run_at",
        "process_started_at", "runtime_seconds", "cpu_usage_nsec",
        "memory_current_bytes", "memory_peak_bytes", "data_fresh_at", "detail",
    }
    _exact_keys(item, keys, keys, field)
    if item["name"] not in V3_COLLECTOR_NAMES or item["name"] in seen:
        raise ValidationError(f"{field} has invalid name")
    seen.add(item["name"])
    _status(item["status"], field)
    if item["mode"] not in {"scheduled", "on_demand", "disabled", "policy_disabled"}:
        raise ValidationError(f"{field} has invalid mode")
    if type(item["unit_running"]) is not bool:
        raise ValidationError(f"{field}.unit_running must be boolean")
    _optional_text(item["unit"], field, 100)
    _optional_text(item["timer"], field, 100)
    for key in ("last_completed_at", "last_success_at", "last_error_at", "next_run_at", "process_started_at", "data_fresh_at"):
        _aware_datetime(item[key], f"{field}.{key}", nullable=True)
    for key in ("runtime_seconds", "cpu_usage_nsec", "memory_current_bytes", "memory_peak_bytes"):
        _nullable_integer(item[key], f"{field}.{key}")
    _optional_text(item["detail"], field)


def _validate_v3_quota(item, field, seen):
    keys = {
        "provider", "status", "provider_limit", "provider_used", "provider_remaining",
        "provider_confirmed_at", "provider_provenance", "ledger_day",
        "ledger_remaining", "ledger_used", "ledger_observed_at", "discrepancy",
        "safety_reserve", "budgets", "detail",
    }
    _exact_keys(item, keys, keys, field)
    if item["provider"] not in QUOTA_PROVIDERS or item["provider"] in seen:
        raise ValidationError(f"{field} has invalid provider")
    seen.add(item["provider"])
    _status(item["status"], field)
    for key in ("provider_limit", "provider_used", "provider_remaining", "ledger_remaining", "ledger_used", "safety_reserve"):
        _nullable_integer(item[key], f"{field}.{key}")
    if item["discrepancy"] is not None and type(item["discrepancy"]) is not int:
        raise ValidationError(f"{field}.discrepancy must be integer or null")
    for key in ("provider_confirmed_at", "ledger_observed_at"):
        _aware_datetime(item[key], f"{field}.{key}", nullable=True)
    for key, limit in (("provider_provenance", 32), ("ledger_day", 10), ("detail", 160)):
        _optional_text(item[key], f"{field}.{key}", limit)
    if not isinstance(item["budgets"], list) or len(item["budgets"]) > 8:
        raise ValidationError(f"{field}.budgets invalid")
    names = set()
    for index, budget in enumerate(item["budgets"]):
        bf = f"{field}.budgets[{index}]"
        _exact_keys(budget, {"name", "cap", "used"}, {"name", "cap", "used"}, bf)
        if budget["name"] not in {"live", "calendar", "player", "archive_family", "odds"} or budget["name"] in names:
            raise ValidationError(f"{bf}.name invalid")
        names.add(budget["name"])
        _nullable_integer(budget["cap"], f"{bf}.cap")
        _nullable_integer(budget["used"], f"{bf}.used")


def _validate_v3_data(rows):
    if len(rows) > 16:
        raise ValidationError("too many data rows")
    names = set()
    keys = {"name", "status", "observed_at", "value", "total", "detail", "provenance"}
    for index, item in enumerate(rows):
        field = f"data[{index}]"
        _exact_keys(item, keys, keys, field)
        if item["name"] not in {
            "calendar_14d", "live_delta_local", "provider_daily_report",
            "schedule_upcoming_14d", "prematch_analytics_14d", "live_score",
            "live_events", "live_statistics", "live_lineups",
            "player_useful_daily", "player_queue", "player_capability_coverage",
            "vps_publication",
            "provider_http_2xx", "provider_http_errors", "provider_http_429",
        } or item["name"] in names:
            raise ValidationError(f"{field}.name invalid")
        names.add(item["name"])
        if item["status"] not in {"confirmed", "local", "estimated", "missing"}:
            raise ValidationError(f"{field}.status invalid")
        _aware_datetime(item["observed_at"], f"{field}.observed_at", nullable=True)
        _nullable_integer(item["value"], f"{field}.value")
        _nullable_integer(item["total"], f"{field}.total")
        _optional_text(item["detail"], f"{field}.detail")
        _optional_text(item["provenance"], f"{field}.provenance", 64)


def _validate_v3_models(rows):
    if len(rows) > 16:
        raise ValidationError("too many model rows")
    keys = {
        "model_id", "version", "freeze_sha", "market", "policy", "cohort",
        "data_status", "interval_start", "interval_end", "generated_at",
        "latest_settlement_at", "provenance", "predictions", "eligible_frozen",
        "settled", "wins", "losses", "pushes", "voids", "pending", "excluded",
        "excluded_reason", "real_priced", "unpriced", "unique_fixtures", "accuracy",
        "accuracy_n", "baseline_accuracy", "brier", "brier_n", "log_loss",
        "log_loss_n", "ece", "market_brier", "roi", "roi_n", "net_units",
        "average_odds", "clv", "sample_warning",
    }
    seen = set()
    for index, item in enumerate(rows):
        field = f"models[{index}]"
        _exact_keys(item, keys, keys, field)
        identity = (item["model_id"], item["version"], item["policy"], item["cohort"])
        if identity in seen or item["cohort"] not in {"prospective", "historical", "backtest"}:
            raise ValidationError(f"{field} invalid identity/cohort")
        seen.add(identity)
        for key, limit in (("model_id", 64), ("version", 24), ("freeze_sha", 64), ("market", 32), ("policy", 64), ("data_status", 32), ("provenance", 160), ("excluded_reason", 160)):
            _optional_text(item[key], f"{field}.{key}", limit)
        for key in ("interval_start", "interval_end", "generated_at", "latest_settlement_at"):
            _aware_datetime(item[key], f"{field}.{key}", nullable=True)
        for key in ("predictions", "eligible_frozen", "settled", "wins", "losses", "pushes", "voids", "pending", "excluded", "real_priced", "unpriced", "unique_fixtures", "accuracy_n", "brier_n", "log_loss_n", "roi_n"):
            _nullable_integer(item[key], f"{field}.{key}")
        for key in ("accuracy", "baseline_accuracy", "brier", "log_loss", "ece", "market_brier", "roi", "net_units", "average_odds", "clv"):
            _nullable_number(item[key], f"{field}.{key}")
        if type(item["sample_warning"]) is not bool:
            raise ValidationError(f"{field}.sample_warning invalid")


def _validate_v3_system(system):
    keys = {"host", "memory_available_bytes", "memory_total_bytes", "disk_free_bytes", "disk_total_bytes", "load_average", "temperature_celsius", "uptime_seconds", "vps_observed_at", "vps_status"}
    _exact_keys(system, keys, keys, "system")
    if system["host"] != "local_workstation" or system["vps_status"] not in {"missing", "confirmed", "stale"}:
        raise ValidationError("system identity/status invalid")
    for key in ("memory_available_bytes", "memory_total_bytes", "disk_free_bytes", "disk_total_bytes", "uptime_seconds"):
        _nullable_integer(system[key], f"system.{key}")
    _nullable_number(system["temperature_celsius"], "system.temperature_celsius")
    if system["load_average"] is not None:
        if not isinstance(system["load_average"], list) or len(system["load_average"]) != 3:
            raise ValidationError("system.load_average invalid")
        for value in system["load_average"]:
            _nullable_number(value, "system.load_average")
    _aware_datetime(system["vps_observed_at"], "system.vps_observed_at", nullable=True)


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
    if name == "live_delta" and has_ack:
        if item["schema"] != 5 or item["kind"] != "live_delta_v1":
            raise ValidationError(f"{field} has invalid LIVE Delta import receipt")
