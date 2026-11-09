"""Bounded, read-only Control Center v3 telemetry sources.

This module deliberately reads only small local files and bounded systemd
metadata.  It never imports a provider client, runs a model report, or opens a
network connection.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


MAX_SMALL_JSON = 512 * 1024
PROVIDER_CONFIRMATION_FRESH = timedelta(minutes=30)

# Verified against the workstation installation on 2026-11-03.  A row is
# emitted only when systemd confirms that the service or timer is loaded.
COLLECTOR_REGISTRY = (
    ("match_center", "magicscore-match-center-sync.service", "magicscore-match-center-sync.timer", "scheduled"),
    ("calendar", "football-api-unattended.service", "football-api-unattended.timer", "scheduled"),
    ("api_archive", "magicscore-full-archive@player.service", None, "on_demand"),
    ("bsd", "magicscore-bsd-enrichment-safe.service", "magicscore-bsd-enrichment-safe.timer", "scheduled"),
    ("goal", "magicscore-goal.service", "magicscore-goal.timer", "policy_disabled"),
    ("free_odds", "magicscore-free-odds.service", "magicscore-free-odds.timer", "scheduled"),
    ("odds_retry", "magicscore-odds-retry.service", "magicscore-odds-retry.timer", "scheduled"),
    ("odds_late", "magicscore-odds-late.service", "magicscore-odds-late.timer", "scheduled"),
    ("m20_odds", "magicscore-m20-odds.service", "magicscore-m20-odds.timer", "scheduled"),
    ("t24_odds", "magicscore-t24-odds.service", "magicscore-t24-odds.timer", "scheduled"),
    ("t48_prematch", "magicscore-prematch-t48.service", "magicscore-prematch-t48.timer", "scheduled"),
    ("player_career", "magicscore-player-career-focus.service", "magicscore-player-career-focus.timer", "scheduled"),
    ("provider_delivery", "magicscore-provider-product-sync.service", "magicscore-provider-product-sync.timer", "scheduled"),
    ("incremental_product_sync", "magicscore-product-sync.service", "magicscore-product-sync.timer", "scheduled"),
    ("product_sync", "magicscore-full-product-sync.service", "magicscore-full-product-sync.timer", "scheduled"),
    ("product_context", "magicscore-product-context-sync.service", "magicscore-product-context-sync.timer", "scheduled"),
    ("results", "magicscore-results-refresh.service", "magicscore-results-refresh.timer", "scheduled"),
    ("standings", "magicscore-standings-sync.service", "magicscore-standings-sync.timer", "scheduled"),
)

MODEL_REPORTS = (
    ("m14_totals_25", "1", "TOTALS_2.5", "prospective", "artifacts/model_arena/totals_m14_v1/m14_25_prospective_report.json"),
    ("m15_double_chance", "1", "DOUBLE_CHANCE", "prospective", "artifacts/model_arena/double_chance_m15_v1/m15_prospective_report.json"),
    ("value_router", "1", "MULTI", "prospective", "artifacts/model_arena/value_router_v1/prospective_report.json"),
    ("unified_market_pairwise", "2", "MULTI", "prospective", "artifacts/model_arena/unified_market_pairwise_v2/prospective_report.json"),
    ("express_router", "1.2", "2_LEG_EXPRESS", "prospective", "artifacts/model_arena/express_router_v1_2/prospective_report.json"),
    ("m17_predictability_router", "3", "1X2", "prospective", "artifacts/model_arena/m17_v3_predictability_router_v1/prospective_report.json"),
    ("v091_frozen", "0.9.1", "1X2", "historical", "artifacts/model_lab/v091_modernization_v1/final_report.json"),
    ("deep_signal_m20", "1", "1X2", "backtest", "artifacts/model_arena/deep_signal_m20_v1/report.json"),
)


def _small_json(path, limit=MAX_SMALL_JSON):
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            return None, None
        return json.loads(path.read_text(encoding="utf-8")), datetime.fromtimestamp(
            path.stat().st_mtime, tz=timezone.utc
        ).isoformat()
    except (OSError, ValueError, json.JSONDecodeError):
        return None, None


def quota_v3(now, project_root):
    path_text = os.getenv("API_FOOTBALL_QUOTA_LEDGER", "")
    path = Path(path_text) if path_text else Path(project_root) / "logs/api_football_quota.json"
    value, modified = _small_json(path, 64 * 1024)
    empty = {
        "provider": "api_football", "status": "unknown",
        "provider_limit": None, "provider_used": None,
        "provider_remaining": None, "provider_confirmed_at": None,
        "provider_provenance": None, "ledger_day": None,
        "ledger_remaining": None, "ledger_used": None,
        "ledger_observed_at": modified, "discrepancy": None,
        "safety_reserve": 1000, "budgets": [],
        "detail": "локальный ledger недоступен",
    }
    if not isinstance(value, dict):
        return empty
    day = value.get("day")
    used = value.get("used")
    remaining = value.get("remaining")
    if (type(remaining) is not int or remaining < 0 or not isinstance(used, dict)
            or any(type(v) is not int or v < 0 for v in used.values())):
        return empty
    current = day == now.date().isoformat()
    charged = sum(v for k, v in used.items() if k not in {"player_career", "calendar"})
    confirmed_at = value.get("quota_status_baselined_utc")
    confirmed_dt = None
    try:
        confirmed_dt = datetime.fromisoformat(confirmed_at) if isinstance(confirmed_at, str) else None
        if confirmed_dt and confirmed_dt.utcoffset() is None:
            confirmed_dt = None
    except ValueError:
        confirmed_dt = None
    provider_limit = (
        value.get("confirmed_api_limit")
        if value.get("quota_status_baselined_day") == day
        and value.get("confirmed_api_limit") in (7500, 75000)
        else None
    )
    # The current ledger balance has been debited since /status.  The ledger
    # does not retain the balance observed by /status, so it must not be
    # relabelled as provider-confirmed or used for a fake discrepancy.
    status = "unknown"
    detail = "provider remaining/used не сохранены; показан отдельный local ledger"
    if provider_limit and confirmed_dt:
        status = "stale" if now - confirmed_dt > PROVIDER_CONFIRMATION_FRESH else "unknown"
    if not current:
        status, detail = "stale", "ledger относится к другому UTC-дню"
    archive_family = used.get("full_archive")
    odds = sum(used.get(key, 0) for key in ("odds", "odds_retry", "odds_m20"))
    budgets = [
        {"name": "live", "cap": 6500, "used": used.get("match_center")},
        {"name": "calendar", "cap": 1000, "used": None},
        {"name": "player", "cap": 56700, "used": None},
        {"name": "archive_family", "cap": None, "used": archive_family},
        {"name": "odds", "cap": 3600, "used": odds},
    ]
    return {
        **empty, "status": status, "provider_limit": provider_limit,
        "provider_confirmed_at": confirmed_dt.isoformat() if confirmed_dt else None,
        "provider_provenance": "/status" if provider_limit else None,
        "ledger_day": day, "ledger_remaining": remaining,
        "ledger_used": charged, "budgets": budgets, "detail": detail,
    }


def uninstrumented_quota_rows():
    rows = []
    details = {
        "bsd": "unlimited; pacing/HTTP throughput не инструментированы доверенным счётчиком",
        "goal": "not instrumented",
        "propline": "not instrumented",
        "the_odds_api": "not instrumented",
    }
    for provider, detail in details.items():
        rows.append({
            "provider": provider, "status": "unknown",
            "provider_limit": None, "provider_used": None,
            "provider_remaining": None, "provider_confirmed_at": None,
            "provider_provenance": None, "ledger_day": None,
            "ledger_remaining": None, "ledger_used": None,
            "ledger_observed_at": None, "discrepancy": None,
            "safety_reserve": 0, "budgets": [], "detail": detail,
        })
    return rows


def _parse_show(stdout):
    rows, current = {}, {}
    for line in stdout.splitlines() + [""]:
        if not line.strip():
            if current.get("Id"):
                rows[current["Id"]] = current
            current = {}
            continue
        key, sep, value = line.partition("=")
        if sep:
            current[key] = value
    return rows


def _systemd_metadata(units):
    properties = (
        "Id,LoadState,ActiveState,SubState,Result,ExecMainStatus,UnitFileState,"
        "ActiveEnterTimestampMonotonic,InactiveEnterTimestampMonotonic,"
        "ExecMainStartTimestampMonotonic,ExecMainExitTimestampMonotonic,"
        "CPUUsageNSec,MemoryCurrent,MemoryPeak,NRestarts,"
        "LastTriggerUSecMonotonic,NextElapseUSecMonotonic,NextElapseUSecRealtime"
    )
    try:
        result = subprocess.run(
            ["systemctl", "show", *units, "--no-pager", f"--property={properties}"],
            check=False, capture_output=True, text=True, timeout=4,
        )
        return _parse_show(result.stdout)
    except (OSError, subprocess.SubprocessError):
        return {}


def _mono_iso(raw, now, uptime):
    try:
        micros = int(raw)
        if micros <= 0 or uptime is None:
            return None
        return (now - timedelta(seconds=uptime) + timedelta(microseconds=micros)).isoformat()
    except (TypeError, ValueError):
        return None


def _uint(value):
    try:
        number = int(value)
        return number if number >= 0 else None
    except (TypeError, ValueError):
        return None


def _systemd_realtime(value):
    """Parse systemd's local `Tue YYYY-MM-DD HH:MM:SS ZONE` display."""
    if not isinstance(value, str):
        return None
    parts = value.split()
    if len(parts) < 4:
        return None
    try:
        # A naive datetime is interpreted in the host timezone; this is the
        # same timezone systemd used for the displayed value.
        return datetime.strptime(
            " ".join(parts[1:3]), "%Y-%m-%d %H:%M:%S"
        ).astimezone().isoformat()
    except ValueError:
        return None


def _scheduled_success_stale(now, success_at, trigger_at, next_run_at):
    """Expire successful exits against the actual systemd timer cadence.

    A new trigger after an old exit is evidence the reported last success
    no longer describes the latest scheduled execution. We never infer a
    cadence from a service's name.
    """
    if not success_at or not trigger_at:
        return False
    try:
        success = datetime.fromisoformat(success_at)
        trigger = datetime.fromisoformat(trigger_at)
        if trigger > success + timedelta(minutes=2):
            return True
        if not next_run_at:
            return False
        next_run = datetime.fromisoformat(next_run_at)
        interval = next_run - trigger
        if not timedelta(0) < interval < timedelta(days=35):
            return False
        return now - success > max(timedelta(minutes=10), interval * 2)
    except (TypeError, ValueError, OverflowError):
        return False


def collector_rows(now, uptime):
    units = []
    for _, service, timer, _ in COLLECTOR_REGISTRY:
        units.append(service)
        if timer:
            units.append(timer)
    metadata = _systemd_metadata(units)
    rows = []
    for name, service, timer, configured_mode in COLLECTOR_REGISTRY:
        s = metadata.get(service)
        t = metadata.get(timer) if timer else None
        if not s or s.get("LoadState") != "loaded":
            continue
        timer_enabled = bool(t and t.get("LoadState") == "loaded" and t.get("UnitFileState") not in {"disabled", "masked"})
        mode = configured_mode
        if timer and not timer_enabled:
            mode = "policy_disabled" if configured_mode == "policy_disabled" else "disabled"
        active = s.get("ActiveState") == "active"
        result = s.get("Result")
        completed = _mono_iso(s.get("ExecMainExitTimestampMonotonic"), now, uptime)
        started = _mono_iso(s.get("ExecMainStartTimestampMonotonic"), now, uptime)
        last_success = completed if not active and result == "success" and s.get("ExecMainStatus") in {"", "0"} else None
        last_error = completed if s.get("ActiveState") == "failed" or (result and result != "success") else None
        next_run_at = (
            _mono_iso(t.get("NextElapseUSecMonotonic"), now, uptime)
            or _systemd_realtime(t.get("NextElapseUSecRealtime"))
        ) if t else None
        last_trigger_at = _mono_iso(t.get("LastTriggerUSecMonotonic"), now, uptime) if t else None
        if mode in {"disabled", "policy_disabled"}:
            status, detail = "disabled", "выключено политикой/расписанием"
        elif s.get("ActiveState") == "failed" or result in {"timeout", "oom-kill", "watchdog"}:
            status, detail = "problem", f"systemd result: {result or 'failed'}"
        elif active:
            status, detail = "unknown", "unit работает; полезные данные отдельно не подтверждены"
        elif last_success:
            if mode == "scheduled" and _scheduled_success_stale(now, last_success, last_trigger_at, next_run_at):
                status, detail = "stale", "последний успешный запуск устарел относительно расписания timer"
            else:
                status, detail = "ok", None
        else:
            status, detail = "unknown", "завершённый успешный цикл не подтверждён"
        runtime = None
        if active and started:
            runtime = max(0, int((now - datetime.fromisoformat(started)).total_seconds()))
        rows.append({
            "name": name, "unit": service, "timer": timer, "mode": mode,
            "status": status, "unit_running": active,
            "last_completed_at": completed, "last_success_at": last_success,
            "last_error_at": last_error,
            "next_run_at": next_run_at,
            "process_started_at": started, "runtime_seconds": runtime,
            "cpu_usage_nsec": _uint(s.get("CPUUsageNSec")),
            "memory_current_bytes": _uint(s.get("MemoryCurrent")),
            "memory_peak_bytes": _uint(s.get("MemoryPeak")),
            "data_fresh_at": None, "detail": detail,
        })
    return rows


def _calendar_coverage(marker, now):
    """Validate the marker against today's *complete* Kyiv-day horizon.

    Success on 15 UTC dates from a previous week is not current 14-day
    coverage. No database or network I/O; the existing marker is authoritative
    only for its explicitly dated window and successful date calls.
    """
    today = now.astimezone(ZoneInfo("Europe/Kyiv")).date()
    required_start = today + timedelta(days=1)
    required_end = required_start + timedelta(days=13)
    label = f"{required_start.isoformat()}…{required_end.isoformat()}"
    if not isinstance(marker, dict):
        return False, label, None
    try:
        first = date.fromisoformat(marker["local_start"])
        last = date.fromisoformat(marker["local_end"])
        utc_first = date.fromisoformat(marker["utc_start"])
        utc_last = date.fromisoformat(marker["utc_end"])
        completed = datetime.fromisoformat(
            marker["completed_at"].replace("Z", "+00:00")
        )
        calls = marker["successful_date_calls"]
        expected = (utc_last - utc_first).days + 1
    except (KeyError, TypeError, ValueError, AttributeError):
        return False, label, None
    verified = (
        marker.get("version") == 1
        and marker.get("timezone") == "Europe/Kyiv"
        and type(calls) is int and expected > 0 and calls == expected
        and completed.utcoffset() is not None
        and completed <= now + timedelta(minutes=5)
        and first == required_start and last == required_end
        and (last - first).days == 13
    )
    return verified, label, expected if expected > 0 else None


def attach_data_freshness(rows, project_root, *, now=None):
    """Attach only explicit useful-data markers; leave every other row unknown."""
    root = Path(project_root)
    now = now or datetime.now(timezone.utc)
    evidence = {}
    calendar, _ = _small_json(root / "logs/api_football_recent_calendar_success.json", 16 * 1024)
    covered, required, _ = _calendar_coverage(calendar, now)
    if isinstance(calendar, dict) and isinstance(calendar.get("completed_at"), str):
        evidence["calendar"] = calendar["completed_at"]
    try:
        raw = (root / "logs/magicscore_live_delta_checkpoint.txt").read_text(encoding="utf-8").strip()
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.utcoffset() is not None:
            evidence["match_center"] = parsed.isoformat()
    except (OSError, ValueError):
        pass
    for row in rows:
        row["data_fresh_at"] = evidence.get(row["name"])
        if row["name"] == "calendar" and not covered and row["status"] not in {"disabled", "problem"}:
            row["status"] = "stale"
            last = (
                f'{calendar.get("local_start", "?")}…{calendar.get("local_end", "?")}'
                if isinstance(calendar, dict) else "нет"
            )
            row["detail"] = f"Нет подтверждённого сбора {required}; последнее покрытие: {last}"
    return rows


def _season_collection_summary(root, now):
    """Read only the bounded season completion ledger; no DB or provider I/O."""
    state, _ = _small_json(Path(root) / "artifacts/season_calendar/last_success.json", 512 * 1024)
    if not isinstance(state, dict) or state.get("version") != 1:
        return "сезонный сбор: нет подтверждения"
    stamps = state.get("last_success")
    if not isinstance(stamps, dict):
        return "сезонный сбор: недоступен"
    fresh = 0
    for raw in stamps.values():
        try:
            dt = datetime.fromisoformat(raw)
            if dt.utcoffset() is not None and timedelta(0) <= now - dt < timedelta(days=7):
                fresh += 1
        except (TypeError, ValueError, AttributeError):
            pass
    return f"сезонные лиги: {fresh} проверено за 7д"


def data_rows(project_root, *, now=None):
    root = Path(project_root)
    now = now or datetime.now(timezone.utc)
    rows = []
    calendar, observed = _small_json(root / "logs/api_football_recent_calendar_success.json", 16 * 1024)
    covered, required, expected = _calendar_coverage(calendar, now)
    season_summary = _season_collection_summary(root, now)
    last = (
        f'{calendar.get("local_start", "?")}…{calendar.get("local_end", "?")}'
        if isinstance(calendar, dict) else "нет"
    )
    rows.append({
        "name": "calendar_14d", "status": "confirmed" if covered else "missing",
        "observed_at": (calendar.get("completed_at") or observed) if isinstance(calendar, dict) else None,
        "value": calendar["successful_date_calls"] if covered else None,
        "total": expected if covered else None,
        "detail": (
            f"UTC date-вызовы за {required}; {season_summary}; VPS отдельно"
            if covered else f"Нет сбора {required}; последний: {last}; {season_summary}"
        ),
        "provenance": "recent_calendar_success" if covered else "missing",
    })
    live_path = root / "logs/magicscore_live_delta_checkpoint.txt"
    try:
        raw = live_path.read_text(encoding="utf-8").strip()
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.utcoffset() is not None:
            rows.append({
                "name": "live_delta_local", "status": "local",
                "observed_at": parsed.isoformat(), "value": None, "total": None,
                "detail": "локальный checkpoint; VPS ACK не подтверждён",
                "provenance": "live_delta_checkpoint",
            })
    except (OSError, ValueError):
        pass
    # The daily report is an existing bounded aggregate.  It proves only the
    # three cursor observations it contains, not website publication.
    reports = root / "logs/magicscore_provider_daily_reports"
    try:
        candidates = sorted(reports.glob("????-??-??.json"), reverse=True)
        report, report_time = _small_json(candidates[0], 64 * 1024) if candidates else (None, None)
    except OSError:
        report, report_time = None, None
    summary = report.get("summary") if isinstance(report, dict) and isinstance(report.get("summary"), dict) else None
    if isinstance(report, dict):
        rows.append({
            "name": "provider_daily_report", "status": "local",
            "observed_at": report.get("sent_at_utc") or report_time,
            "value": None, "total": None,
            "detail": "готовый суточный агрегат; непредставленные coverage не заменены нулями",
            "provenance": "provider_daily_report",
        })
    product = summary.get("product") if isinstance(summary, dict) and isinstance(summary.get("product"), dict) else {}
    # A completed calendar run has already counted this exact local Kyiv window.
    # Prefer that bounded evidence to yesterday's general product report.
    calendar_match_count = (
        calendar.get("local_db_upcoming")
        if covered and isinstance(calendar, dict)
        and type(calendar.get("local_db_upcoming")) is int else None
    )
    player = summary.get("player") if isinstance(summary, dict) and isinstance(summary.get("player"), dict) else {}
    providers = summary.get("providers") if isinstance(summary, dict) and isinstance(summary.get("providers"), dict) else {}
    provider_total = sum(v.get("n", 0) for v in providers.values() if isinstance(v, dict) and type(v.get("n", 0)) is int)
    provider_success = sum(v.get("success", 0) for v in providers.values() if isinstance(v, dict) and type(v.get("success", 0)) is int)
    provider_errors = sum(v.get("errors", 0) for v in providers.values() if isinstance(v, dict) and type(v.get("errors", 0)) is int)
    provider_429 = sum(v.get("rate_limited", 0) for v in providers.values() if isinstance(v, dict) and type(v.get("rate_limited", 0)) is int)
    observed_at = product.get("observed_at") or (report.get("sent_at_utc") if isinstance(report, dict) else None)
    definitions = (
        ("schedule_upcoming_14d", calendar_match_count if calendar_match_count is not None else product.get("upcoming_14d"), None,
         "последний завершённый 14-дневный календарный сбор (локальная БД); VPS отдельно"
         if calendar_match_count is not None else "локальный суточный отчёт; не текущее число матчей на VPS"),
        ("prematch_analytics_14d", product.get("upcoming_with_prematch_analytics"), product.get("upcoming_14d"), "матчи с causal pre-match snapshot"),
        ("live_score", product.get("live_score"), product.get("live_matches"), "LIVE со счётом local DB"),
        ("live_events", product.get("live_events"), product.get("live_matches"), "LIVE с непустыми events local DB"),
        ("live_statistics", product.get("live_statistics"), product.get("live_matches"), "LIVE с непустой statistics local DB"),
        ("live_lineups", product.get("live_lineups"), product.get("live_matches"), "LIVE с непустыми lineups local DB"),
        ("player_useful_daily", player.get("new_unique_seasons"), player.get("useful_player_season_pairs"), "новые уникальные player×season / полезные receipts"),
        ("player_queue", player.get("queue_pending_retry"), None, "pending+retry; PROFILE/BIO/TRANSFERS/INJURIES breakdown пока не инструментирован"),
        ("player_capability_coverage", None, None, "PROFILE/BIO/SEASON_STATS/CLUB_CAREER/TRANSFERS/INJURIES: not instrumented"),
        ("provider_http_2xx", provider_success if providers else None, provider_total if providers else None, "готовые суточные archive receipts; источники не суммируются с другими fetch counters"),
        ("provider_http_errors", provider_errors if providers else None, provider_total if providers else None, "не-2xx archive receipts за завершённые UTC-сутки"),
        ("provider_http_429", provider_429 if providers else None, provider_total if providers else None, "HTTP 429 в archive receipts за завершённые UTC-сутки"),
        ("vps_publication", None, None, "публикация измеряется только отдельными Delivery ACK; raw local не равен VPS"),
    )
    for name, value, total, detail in definitions:
        available = type(value) is int or type(total) is int
        from_current_calendar = name == "schedule_upcoming_14d" and calendar_match_count is not None
        rows.append({
            "name": name, "status": "local" if available else "missing",
            "observed_at": (calendar.get("completed_at") or observed) if from_current_calendar
                           else observed_at if available else None,
            "value": value if type(value) is int else None,
            "total": total if type(total) is int else None,
            "detail": detail,
            "provenance": "recent_calendar_success" if from_current_calendar else
                          "provider_daily_report.summary" if available else "missing",
        })
    return rows


def _policy_metrics(value):
    policies = value.get("policies")
    if not isinstance(policies, dict) or not policies:
        return None, None
    # Display one explicitly named policy, never merge policy cohorts.
    name = sorted(policies)[0]
    metrics = policies[name]
    return name, metrics if isinstance(metrics, dict) else None


def _model_row(model_id, version, market, cohort, path, value, modified):
    policy, metrics = _policy_metrics(value)
    counts = value.get("counts") if isinstance(value.get("counts"), dict) else {}
    metrics = metrics or {}
    selected = metrics.get("selected")
    settled = metrics.get("settled")
    pending = metrics.get("pending")
    freeze = value.get("freeze_sha256") or value.get("freeze_sha")
    generated = value.get("generated_at") or value.get("updated_at") or modified
    status = "real_prospective" if cohort == "prospective" else cohort
    wins = None
    if type(settled) is int and type(metrics.get("accuracy")) in (int, float):
        raw_wins = settled * metrics["accuracy"]
        if abs(raw_wins - round(raw_wins)) < 1e-6:
            wins = round(raw_wins)
    row = {
        "model_id": model_id, "version": version, "freeze_sha": freeze,
        "market": market, "policy": policy, "cohort": cohort,
        "data_status": status, "interval_start": value.get("prospective_start"),
        "interval_end": None, "generated_at": generated,
        "latest_settlement_at": None, "provenance": path,
        "predictions": selected or counts.get("candidate_rows"),
        "eligible_frozen": selected, "settled": settled,
        "wins": wins, "losses": settled - wins if wins is not None else None,
        "pushes": None, "voids": value.get("void"),
        "pending": pending if pending is not None else value.get("pending"),
        "excluded": None, "excluded_reason": None,
        "real_priced": settled if metrics.get("average_odds") is not None else None,
        "unpriced": None, "unique_fixtures": counts.get("candidate_matches"),
        "accuracy": metrics.get("accuracy"), "accuracy_n": settled,
        "baseline_accuracy": None, "brier": metrics.get("brier"),
        "brier_n": settled if metrics.get("brier") is not None else None,
        "log_loss": metrics.get("logloss"),
        "log_loss_n": settled if metrics.get("logloss") is not None else None,
        "ece": None, "market_brier": None, "roi": metrics.get("roi"),
        "roi_n": settled if metrics.get("average_odds") is not None else None,
        "net_units": metrics.get("profit_units"),
        "average_odds": metrics.get("average_odds"), "clv": None,
        "sample_warning": settled is None or settled < 100,
    }
    if model_id == "value_router" and isinstance(value.get("primary_single"), dict):
        m = value["primary_single"]
        n = m.get("n")
        row.update({
            "policy": "PRIMARY_SINGLE", "predictions": value.get("primary_single_candidates"),
            "eligible_frozen": value.get("primary_single_candidates"), "settled": n,
            "wins": m.get("wins"),
            "losses": n - m["wins"] if type(n) is int and type(m.get("wins")) is int else None,
            "voids": value.get("void"), "pending": value.get("pending"),
            "excluded": value.get("no_pick_candidates"),
            "excluded_reason": "frozen NO PICK policy", "real_priced": n,
            "accuracy": m.get("accuracy"), "accuracy_n": n,
            "roi": m.get("roi"), "roi_n": n, "net_units": m.get("profit"),
            "average_odds": m.get("avg_odds"), "sample_warning": n is None or n < 100,
        })
    elif model_id == "unified_market_pairwise" and isinstance(value.get("overall"), dict):
        m = value["overall"]
        n = m.get("n")
        accuracy = m.get("selector_accuracy")
        wins = round(n * accuracy) if type(n) is int and type(accuracy) in (int, float) else None
        row.update({
            "policy": "ALWAYS_ROUTE", "predictions": value.get("candidates"),
            "eligible_frozen": value.get("candidates"), "settled": n,
            "wins": wins, "losses": n - wins if wins is not None else None,
            "voids": value.get("void"), "pending": value.get("pending"),
            "accuracy": accuracy, "accuracy_n": n,
            "baseline_accuracy": m.get("best_static_accuracy"),
            "sample_warning": n is None or n < 100,
        })
    elif model_id == "express_router" and isinstance(value.get("performance"), dict):
        m = value["performance"]
        n = m.get("n_resolved")
        wins = m.get("wins")
        row.update({
            "policy": "OPEN_2LEG_AND_REPORTED", "predictions": value.get("expresses"),
            "eligible_frozen": value.get("expresses"), "settled": n,
            "wins": wins, "losses": n - wins - m.get("n_refunded", 0) if type(n) is int and type(wins) is int else None,
            "pushes": m.get("n_refunded"), "pending": value.get("pending"),
            "real_priced": n, "accuracy": m.get("hit_rate_ex_refunds"),
            "accuracy_n": n, "roi": m.get("roi_per_resolved_1u_stake"),
            "roi_n": n, "net_units": m.get("total_profit_1u_stake"),
            "average_odds": m.get("avg_original_odds"),
            "sample_warning": n is None or n < 100,
        })
    elif model_id == "m17_predictability_router" and isinstance(value.get("population"), dict):
        p = value["population"]
        baseline = value.get("market_baseline") if isinstance(value.get("market_baseline"), dict) else {}
        row.update({
            "policy": "TRUST_TIERS_DESCRIPTIVE", "predictions": p.get("candidates"),
            "eligible_frozen": p.get("candidates"), "settled": p.get("finished"),
            "voids": p.get("void"), "pending": p.get("unsettled"),
            "baseline_accuracy": baseline.get("accuracy"),
            "sample_warning": p.get("finished") is None or p.get("finished") < 100,
        })
    elif model_id == "v091_frozen":
        frozen = value.get("frozen_v091") if isinstance(value.get("frozen_v091"), dict) else {}
        reconciliation = frozen.get("reconciliation") if isinstance(frozen.get("reconciliation"), dict) else {}
        m = reconciliation.get("historical_cohort") if isinstance(reconciliation.get("historical_cohort"), dict) else {}
        n = m.get("n")
        accuracy = m.get("accuracy")
        wins = round(n * accuracy) if type(n) is int and type(accuracy) in (int, float) else None
        row.update({
            "freeze_sha": value.get("base_commit"), "policy": "ALWAYS",
            "data_status": "historical_aligned", "predictions": n,
            "eligible_frozen": n, "settled": n, "wins": wins,
            "losses": n - wins if wins is not None else None,
            "unique_fixtures": n, "accuracy": accuracy, "accuracy_n": n,
            "brier": m.get("brier"), "brier_n": n if m.get("brier") is not None else None,
            "log_loss": m.get("log_loss"), "log_loss_n": n if m.get("log_loss") is not None else None,
            "ece": m.get("ece_10"), "sample_warning": n is None or n < 100,
            "provenance": path + "#frozen_v091.reconciliation.historical_cohort",
        })
    elif model_id == "deep_signal_m20":
        results = value.get("results") if isinstance(value.get("results"), dict) else {}
        holdout = results.get("HOLDOUT") if isinstance(results.get("HOLDOUT"), dict) else {}
        m = holdout.get("SELECTED") if isinstance(holdout.get("SELECTED"), dict) else {}
        baseline = holdout.get("MARKET_T6") if isinstance(holdout.get("MARKET_T6"), dict) else {}
        n = m.get("n")
        accuracy = m.get("accuracy")
        wins = round(n * accuracy) if type(n) is int and type(accuracy) in (int, float) else None
        row.update({
            "policy": "SELECTED_HOLDOUT", "data_status": "backtest_holdout",
            "predictions": n, "eligible_frozen": n, "settled": n,
            "wins": wins, "losses": n - wins if wins is not None else None,
            "unique_fixtures": n, "accuracy": accuracy, "accuracy_n": n,
            "baseline_accuracy": baseline.get("accuracy"),
            "brier": m.get("brier"), "brier_n": n if m.get("brier") is not None else None,
            "log_loss": m.get("ll"), "log_loss_n": n if m.get("ll") is not None else None,
            "market_brier": baseline.get("brier"),
            "sample_warning": n is None or n < 100,
            "provenance": path + "#results.HOLDOUT.SELECTED",
        })
    return row


def model_rows(project_root):
    rows = []
    root = Path(project_root)
    for model_id, version, market, cohort, relative in MODEL_REPORTS:
        value, modified = _small_json(root / relative)
        if not isinstance(value, dict):
            continue
        rows.append(_model_row(model_id, version, market, cohort, relative, value, modified))
    return rows


def system_v3(project_root, uptime):
    try:
        disk = shutil.disk_usage(project_root)
        free, total = disk.free, disk.total
    except OSError:
        free = total = None
    available = total_memory = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, _, tail = line.partition(":")
            if key in {"MemAvailable", "MemTotal"}:
                value = int(tail.split()[0]) * 1024
                if key == "MemAvailable":
                    available = value
                else:
                    total_memory = value
    except (OSError, ValueError, IndexError):
        pass
    load = None
    try:
        load = [round(v, 3) for v in os.getloadavg()]
    except OSError:
        pass
    temperature = None
    try:
        values = []
        for path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
            raw = int(path.read_text(encoding="ascii").strip())
            celsius = raw / 1000 if raw > 1000 else raw
            if 0 <= celsius <= 150:
                values.append(celsius)
        temperature = round(max(values), 1) if values else None
    except (OSError, ValueError):
        pass
    return {
        "host": "local_workstation", "memory_available_bytes": available,
        "memory_total_bytes": total_memory, "disk_free_bytes": free,
        "disk_total_bytes": total, "load_average": load,
        "temperature_celsius": temperature, "uptime_seconds": int(uptime) if uptime is not None else None,
        "vps_observed_at": None, "vps_status": "missing",
    }
