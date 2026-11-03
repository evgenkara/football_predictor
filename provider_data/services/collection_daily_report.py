"""UTC-day read-only provider accounting for technical Telegram.

HTTP spent, saved RAW, typed data and VPS-ACK cursor *progress* are distinct.
Never imply that a cursor difference counts web-visible rows.
"""
import json
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone as UTC
from pathlib import Path

from django.db.models import Count, F, Max, Q, Sum

from football.models import Match, RawMatchData
from predictions.models import MagicscorePredictionSnapshot

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt, ProviderArchiveTask,
)
from provider_data.models import ProviderFetchRun, ProviderRawSnapshot

CURSORS = {
    "career": "career_pre2025_v1.cursor",
    "player": "player_priority_v1.cursor",
    "archive": "v1.cursor",
}


def _day_bounds(day):
    low = datetime.combine(day, time.min, tzinfo=UTC.utc)
    return low, low + timedelta(days=1)


def _integer(value):
    return value if type(value) is int and value >= 0 else 0


def quota_summary(day, ledger_path):
    """The retired ledger is authoritative; current-day counters are not."""
    path = Path(ledger_path).parent / "api_football_quota_days" / (day.isoformat() + ".json")
    if path.is_file():
        item = json.loads(path.read_text(encoding="utf-8"))
    else:
        # If there were NO provider calls after midnight, the old ledger
        # can still be the final previous-day state. Only accept the exact
        # requested date; never read today's counters as yesterday's total.
        live = Path(ledger_path)
        item = json.loads(live.read_text(encoding="utf-8")) if live.exists() else {}
        if item.get("day") != day.isoformat():
            return ["API-Football: итогового журнала квот нет (точный расход недоступен)"]
    if item.get("day") != day.isoformat() or not isinstance(item.get("used"), dict):
        raise ValueError("Invalid saved quota day")
    used = item["used"]
    if any(type(v) is not int or v < 0 for v in used.values()):
        raise ValueError("Invalid saved quota counts")
    total = item.get("confirmed_api_limit")
    remaining = item.get("remaining")
    verified = (
        total in (7500, 75000)
        and type(remaining) is int and 0 <= remaining <= total
        and item.get("quota_status_baselined_day") == day.isoformat()
    )
    # player_career and calendar are archive subcounters, not new HTTP.
    player = _integer(used.get("player_career", 0))
    calendar = _integer(used.get("calendar", 0))
    archive = _integer(used.get("full_archive", 0))
    other_archive = archive - player - calendar
    if other_archive < 0:
        raise ValueError("Double-counting in archive consumer ledger")
    lines = ["📊 API-Football · общий оплаченный лимит"]
    if verified:
        consumed = total - remaining
        lines.append(f"Израсходовано по заголовку провайдера: {consumed:,}/{total:,} · остаток {remaining:,}")
    else:
        lines.append("Суточная /status-подтверждённая квота: нет точного итога")
    lines.extend([
        f"LIVE / Match Center: {_integer(used.get('match_center', 0)):,}",
        f"Календарь: {calendar:,} · игроки: {player:,}",
        f"Прочий архив: {other_archive:,}",
    ])
    legacy = sum(_integer(n) for k, n in used.items() if k not in (
        "match_center", "full_archive", "player_career", "calendar",
    ))
    lines.append(f"Прочие учтённые потребители: {legacy:,}")
    if verified:
        managed = archive + _integer(used.get("match_center", 0)) + legacy
        gap = consumed - managed
        lines.append(
            f"Расхождение с учтёнными дебетами: {gap:+,}"
            " (до базовой сверки/другие обращения/коррекции)"
        )
    return lines


def read_cursors(root):
    directory = Path(root) / "artifacts/provider_product_delivery"
    result = {}
    for label, filename in CURSORS.items():
        path = directory / filename
        if not path.exists():
            result[label] = None
            continue
        value = path.read_text(encoding="utf-8").strip()
        if not value.isdecimal():
            raise ValueError("Malformed ACK cursor: " + filename)
        result[label] = int(value)
    return result


def _recent_delivery(day, root, state_dir):
    current = read_cursors(root)
    previous_path = Path(state_dir) / ((day - timedelta(days=1)).isoformat() + ".json")
    previous = {}
    if previous_path.is_file():
        previous = json.loads(previous_path.read_text(encoding="utf-8")).get("cursors", {})
    lines = ["🚚 Доставка на VPS (курсор ACK, не число объектов):"]
    for label in ("career", "player", "archive"):
        end = current[label]
        start = previous.get(label)
        if end is None:
            lines.append(f"{label}: курсор не найден")
        elif type(start) is int and end >= start:
            lines.append(f"{label}: {end:,} (сдвиг +{end-start:,} ID с прошлого отчёта)")
        else:
            lines.append(f"{label}: {end:,} (первый замер / сравнение недоступно)")
    lines.append("Отображение в браузере не измеряется этим отчётом.")
    return lines, current


def _product_snapshot():
    """Small indexed current-product aggregate, executed by the daily timer."""
    now = datetime.now(UTC.utc)
    end = now + timedelta(days=14)
    upcoming = Match.objects.filter(start_timestamp__gte=now, start_timestamp__lt=end)
    upcoming_count = upcoming.count()
    analytics = MagicscorePredictionSnapshot.objects.filter(
        match__start_timestamp__gte=now,
        match__start_timestamp__lt=end,
        generated_at__lt=F("kickoff"),
    ).values("match_id").distinct().count()
    live_ids = list(Match.objects.filter(
        start_timestamp__gte=now - timedelta(days=1),
        start_timestamp__lt=now + timedelta(days=1),
        status__in=("LIVE", "1H", "HT", "2H", "ET", "P", "BT", "INT"),
    ).values_list("id", flat=True)[:5000])
    coverage = {}
    freshness = {}
    if live_ids:
        for row in RawMatchData.objects.filter(
            match_id__in=live_ids,
            provider="api_football",
            data_type__in=("event", "statistics", "lineups"),
        ).exclude(data={}).values("data_type").annotate(
            fixtures=Count("match_id", distinct=True), latest=Max("fetched_at"),
        ).order_by():
            coverage[row["data_type"]] = row["fixtures"]
            freshness[row["data_type"]] = row["latest"].isoformat() if row["latest"] else None
    score_count = Match.objects.filter(id__in=live_ids, home_score__isnull=False, away_score__isnull=False).count() if live_ids else 0
    return {
        "observed_at": now.isoformat(), "upcoming_14d": upcoming_count,
        "upcoming_with_prematch_analytics": analytics,
        "live_matches": len(live_ids), "live_score": score_count,
        "live_events": coverage.get("event"),
        "live_statistics": coverage.get("statistics"),
        "live_lineups": coverage.get("lineups"),
        "freshness": freshness,
    }


def build_report(day, *, ledger_path, root, state_dir, include_summary=False):
    low, high = _day_bounds(day)
    lines = [f"⚽ MAGICSCORE · СБОР ДАННЫХ · {day.isoformat()} UTC", ""]
    lines.extend(quota_summary(day, ledger_path))
    lines.append("")
    rows = list(
        ProviderArchiveReceipt.objects.filter(
            observed_at__gte=low, observed_at__lt=high,
        ).values("provider__slug", "endpoint").annotate(
            n=Count("id"),
            success=Count("id", filter=Q(http_status__gte=200, http_status__lt=300)),
            rate_limited=Count("id", filter=Q(http_status=429)),
            errors=Count("id", filter=Q(http_status__lt=200) | Q(http_status__gte=300)),
        ).order_by()
    )
    sources = defaultdict(lambda: {"n": 0, "success": 0, "rate_limited": 0, "errors": 0})
    api_endpoints = defaultdict(int)
    for row in rows:
        slug = row["provider__slug"]
        sources[slug]["n"] += row["n"]
        sources[slug]["success"] += row["success"]
        sources[slug]["rate_limited"] += row["rate_limited"]
        sources[slug]["errors"] += row["errors"]
        if slug == "api_football":
            api_endpoints[row["endpoint"]] += row["n"]
    lines.append("🌐 HTTP в архивном пайплайне (фактические квитанции):")
    if not sources:
        lines.append("Нет квитанций за период")
    for slug in sorted(sources):
        pair = sources[slug]
        lines.append(f"{slug}: {pair['n']:,} HTTP, {pair['success']:,} ответов 2xx")
    if api_endpoints:
        top = sorted(api_endpoints.items(), key=lambda z: (-z[1], z[0]))
        lines.append("API-Football по endpoint: " +
                     ", ".join(f"{k}={n:,}" for k, n in top[:8]))
        if len(top) > 8:
            lines.append(f"Ещё endpoint: {len(top)-8}")
        productive = dict(
            ProviderArchiveEntityObservation.objects.filter(
                provider__slug="api_football",
                receipt__observed_at__gte=low,
                receipt__observed_at__lt=high,
            ).values("receipt__endpoint").annotate(
                n=Count("receipt_id", distinct=True),
            ).values_list("receipt__endpoint", "n")
        )
        # A receipt is 'yielding' if any typed archive entity was projected;
        # a 200/empty response is not automatically useful.
        nonyielding = [
            (endpoint, total - min(total, productive.get(endpoint, 0)), total)
            for endpoint, total in top if total >= 10
        ]
        if nonyielding:
            lines.append(
                "HTTP без типизированных данных: " + ", ".join(
                    f"{ep}={empty:,}/{all_:,}" for ep, empty, all_
                    in sorted(nonyielding, key=lambda x: -x[1])[:5]
                )
            )
    # Separate non-archive fetch-run counters and RAW: they may overlap
    # with archival receipts, so they are never summed into an HTTP grand total.
    fetches = list(ProviderFetchRun.objects.filter(
        started_at__gte=low, started_at__lt=high,
    ).values("provider__slug").annotate(
        req=Sum("request_count"), runs=Count("id"),
        successful=Sum("success_count"), empty=Sum("empty_count"),
        failed=Sum("error_count"),
    ).order_by())
    snapshots = list(ProviderRawSnapshot.objects.filter(
        fetched_at__gte=low, fetched_at__lt=high,
    ).values("provider__slug").annotate(n=Count("id")).order_by())
    if fetches or snapshots:
        lines.extend(["", "📡 Другие сборщики (отдельные счётчики, НЕ суммируются):"])
        for row in fetches:
            lines.append(
                f"{row['provider__slug']}: {row['req'] or 0:,} запросов "
                f"({row['successful'] or 0:,} успешных, "
                f"{row['empty'] or 0:,} пустых, {row['failed'] or 0:,} ошибок)"
                f" / {row['runs']:,} запусков"
            )
        lines.append("Сохранённые RAW snapshots: " + (
            ", ".join(f"{r['provider__slug']}={r['n']:,}" for r in snapshots)
            if snapshots else "0"
        ))
    typed = list(
        ProviderArchiveEntityObservation.objects.filter(
            observed_at__gte=low, observed_at__lt=high,
        ).values("provider__slug", "entity_type").annotate(
            n=Count("id"),
        ).order_by("-n")[:20]
    )
    lines.extend(["", "🧩 RAW → типизированные данные для продукта:"])
    if typed:
        lines.extend(f"{r['provider__slug']} {r['entity_type']}: {r['n']:,}"
                     for r in typed[:12])
        if len(typed) > 12:
            lines.append("Остальные типы: в журнале архива")
    else:
        lines.append("Новых типизированных наблюдений нет")
    # A season is counted only when the provider returned real statistics;
    # one unique (native player, season), not one HTTP call or league row.
    base_seasons = ProviderArchiveEntityObservation.objects.filter(
        provider__slug="api_football",
        entity_type="player", receipt__endpoint="/players",
        receipt__task__resource_kind="player_season",
        observed_at__gte=low, observed_at__lt=high,
    ).exclude(data__statistics=[]).exclude(data__statistics__isnull=True)
    today_pairs = set(base_seasons.values_list(
        "external_id", "receipt__params__season",
    ).distinct())
    earlier_pairs = set()
    if today_pairs:
        players = {pid for pid, _ in today_pairs}
        earlier_pairs = set(ProviderArchiveEntityObservation.objects.filter(
            provider__slug="api_football",
            entity_type="player", receipt__endpoint="/players",
            receipt__task__resource_kind="player_season",
            external_id__in=players, observed_at__lt=low,
        ).exclude(data__statistics=[]).exclude(data__statistics__isnull=True).values_list(
            "external_id", "receipt__params__season",
        ).distinct())
    new_seasons = len(today_pairs - earlier_pairs)
    history_rows = ProviderArchiveEntityObservation.objects.filter(
        provider__slug="api_football", entity_type="player_team_history",
        observed_at__gte=low, observed_at__lt=high,
    ).exclude(data__teams=[])
    history_ids = set(history_rows.values_list("external_id", flat=True).distinct())
    already_history_ids = set(
        ProviderArchiveEntityObservation.objects.filter(
            provider__slug="api_football", entity_type="player_team_history",
            external_id__in=history_ids, observed_at__lt=low,
        ).exclude(data__teams=[]).values_list("external_id", flat=True).distinct()
    )
    new_histories = len(history_ids - already_history_ids)
    queue = list(ProviderArchiveTask.objects.filter(
        provider__slug="api_football",
        resource_kind__in=("player", "player_season"),
    ).values("status").annotate(n=Count("id")).order_by())
    pending = sum(x["n"] for x in queue if x["status"] in ("pending", "retry"))
    lines.extend(["", "👤 Полная карьера игроков:",
                  f"Впервые заполнено игрок×сезон со статистикой: {new_seasons:,}",
                  f"Получено/обновлено таких пар за сутки: {len(today_pairs):,}",
                  f"Впервые появились истории клубов игроков: {new_histories:,}",
                  f"Остаток очереди player/player_season: {pending:,}"])
    transport, cursors = _recent_delivery(day, root, state_dir)
    lines.extend(["", *transport])
    if not new_seasons:
        lines.append("⚠ За сутки впервые заполненных сезонных записей нет")
    if not sources.get("api_football", {}).get("n"):
        lines.append("⚠ Нет архивных HTTP API-Football за сутки")
    lines.append("HTTP/RAW/проекция/ACK — разные стадии; пустой ответ не считается карьерой.")
    if not include_summary:
        return "\n".join(lines), cursors
    summary = {
        "schema": 1,
        "product": _product_snapshot(),
        "providers": {slug: dict(values) for slug, values in sorted(sources.items())},
        "player": {
            "new_unique_seasons": new_seasons,
            "useful_player_season_pairs": len(today_pairs),
            "new_club_histories": new_histories,
            "queue_pending_retry": pending,
        },
        "typed_observations": [
            {"provider": row["provider__slug"], "entity_type": row["entity_type"], "count": row["n"]}
            for row in typed[:20]
        ],
    }
    return "\n".join(lines), cursors, summary
