"""Provider API inventory and deterministic full-archive discovery.

The raw HTTP contract is schema-less: these paths affect which requests are
made, never which fields survive storage. BSD /openapi.json is archived too.
All dates here are SOURCE FILTERS; real observation time is receipt.observed_at.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date, timedelta, timezone as UTC
from urllib.parse import parse_qs, urlparse

from django.utils import timezone

from provider_data.archive_models import ProviderArchiveTask


START_DATE = date(2026, 10, 1)
MIN_HISTORY_DATE = date(2000, 1, 1)
API_BASE = "https://v3.football.api-sports.io"
BSD_BASE = "https://sports.bzzoiro.com/api/v2"


API_STATIC = (
    "/status", "/timezone", "/countries", "/leagues", "/leagues/seasons",
    "/teams/countries", "/odds/bets", "/odds/bookmakers",
    "/odds/live/bets", "/odds/mapping", "/odds/live",
)
BSD_LIST = (
    "/leagues/", "/teams/", "/players/", "/managers/", "/referees/",
    "/venues/", "/transfers/", "/events/", "/events/live/",
    "/predictions/", "/odds/", "/odds/best/", "/bookmakers/",
    "/tv-channels/", "/broadcasts/", "/social/", "/worldcup/squads/",
)
BSD_EVENT_RESOURCES = (
    "stats", "lineups", "incidents", "player-stats", "h2h",
    "odds", "odds/comparison", "polymarket", "prediction",
    "metadata", "availability", "broadcasts", "social",
)
BSD_PLAYER_RESOURCES = ("stats", "transfers", "career", "national-team", "social")
BSD_TEAM_RESOURCES = ("squad", "fixtures", "form", "social")
BSD_MANAGER_RESOURCES = ("career", "matches", "social")
BSD_REFEREE_RESOURCES = ("matches",)
BSD_VENUE_RESOURCES = ("competitions",)
BSD_CHANNEL_RESOURCES = ("broadcasts",)
API_FIXTURE_RESOURCES = (
    "/fixtures/events", "/fixtures/lineups", "/fixtures/statistics",
    "/fixtures/players", "/predictions", "/odds", "/injuries",
)
API_LIVE_DETAIL_RESOURCES = (
    "/fixtures/events", "/fixtures/lineups",
    "/fixtures/statistics", "/fixtures/players",
)
BSD_LIVE_DETAIL_RESOURCES = (
    "stats", "lineups", "incidents", "player-stats",
)
BSD_AVAILABILITY_CHILDREN = (
    ("stats", "stats"), ("lineups", "lineups"),
    ("incidents", "incidents"), ("player_stats", "player-stats"),
    ("prediction", "prediction"), ("odds", "odds"),
    ("broadcasts", "broadcasts"),
)


def _match_centric_bsd():
    """Opt-in; leave queued tasks and saved receipts intact."""
    return os.getenv("MAGICSCORE_BSD_AVAILABILITY_FIRST", "0") == "1"


def _active_player_priority():
    """Never change career queue priorities without an explicit cutover."""
    return os.getenv("MAGICSCORE_ACTIVE_PLAYER_PRIORITY", "0") == "1"


FUTURE_CALENDAR_DAYS = 14


def _utc_today():
    return timezone.now().astimezone(UTC.utc).date()


def _date_priority(day, *, today=None):
    """Upcoming calendar, current matches, then latest historical dates."""
    today = today or _utc_today()
    if day > today:
        return 5
    if day == today:
        return 6
    # Always process historical date discoveries before the huge entity
    # detail queue (priority >= 50); older days are enqueued newest-first.
    return 20 + min(29, (today - day).days)


def _live_details_enabled():
    # Explicit cutover. An increased live cap alone never adds traffic.
    return os.getenv("MAGICSCORE_ARCHIVE_LIVE_DETAILS", "0") == "1"



def _value(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def task_key(endpoint, params):
    # Query-string 200 and "200" are the SAME provider HTTP request.
    # Normalize only its hash, never the stored original request parameters.
    normalized = {
        str(k): (
            "true" if v is True else "false" if v is False else str(v)
        )
        for k, v in params.items() if v is not None
    }
    body = json.dumps(
        [endpoint, normalized], sort_keys=True, ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _refresh_seconds(provider, endpoint, params):
    """Live/current provider facts are revisited; old date windows are not."""
    today = _utc_today().isoformat()
    if provider.slug == "api_football":
        if endpoint == "/fixtures" and params.get("live") == "all":
            return 120 if _live_details_enabled() else 600
        if endpoint == "/fixtures" and params.get("date"):
            return 300 if params["date"] == today else (
                86400 if str(params["date"]) > today else 0
            )
        if endpoint == "/odds/live":
            return 600
        if endpoint == "/odds":
            # Historical settled fixtures must not poll every hour forever.
            # Existing M20 handles time-series pre-match snapshots separately.
            return 0
        if endpoint in ("/leagues", "/leagues/seasons", "/countries"):
            return 86400
    if provider.slug == "bsd_football":
        if endpoint in ("/events/live/", "/fixtures/changes/"):
            return 120 if _live_details_enabled() else 600
        if endpoint in ("/odds/", "/predictions/"):
            return 3600
        if endpoint in ("/leagues/", "/coverage/", "/__openapi__"):
            return 86400
        if endpoint == "/events/" and params.get("date_to"):
            return 300 if params["date_to"] == today else (
                86400 if str(params["date_to"]) > today else 0
            )
    return 0


def enqueue(provider, endpoint, params=None, *, priority=100,
            source_since=START_DATE, kind="", resource_id="",
            live_detail=False):
    """Safe deduplication by provider-native GET path + exact parameters."""
    params = dict(params or {})
    if not endpoint.startswith("/") or "//" in endpoint or "://" in endpoint:
        raise ValueError("Invalid archive endpoint")
    if any(isinstance(v, (dict, list)) for v in params.values()):
        raise ValueError("Archive query parameters must be scalar")
    key = task_key(endpoint, params)
    frequency = 600 if live_detail else _refresh_seconds(
        provider, endpoint, params,
    )
    if live_detail:
        priority, kind = 2, "live_detail"
    obj, created = ProviderArchiveTask.objects.get_or_create(
        provider=provider, request_hash=key,
        defaults={
            "endpoint": endpoint, "params": params, "priority": priority,
            "refresh_seconds": frequency,
            "source_since": source_since, "resource_kind": kind,
            "resource_id": str(resource_id or ""),
        },
    )
    retry_early_404_in_live = (
        live_detail and obj.status == "blocked"
        and obj.last_http_status in (400, 404)
        and obj.resource_kind != "live_detail"
    )
    if not created and (
        obj.status not in ("blocked", "running", "skipped")
        or retry_early_404_in_live
    ):
        updates = []
        if live_detail and _live_details_enabled():
            # Upgrade previously collected standard detail once, but keep
            # due-times for an already cycling live detail.
            already_live = (
                obj.resource_kind == "live_detail"
                and obj.refresh_seconds == frequency
            )
            if obj.priority != 2:
                obj.priority = 2
                updates.append("priority")
            if obj.refresh_seconds != 600:
                obj.refresh_seconds = 600
                updates.append("refresh_seconds")
            if obj.resource_kind != "live_detail":
                obj.resource_kind = "live_detail"
                updates.append("resource_kind")
            if obj.resource_id != str(resource_id):
                obj.resource_id = str(resource_id)
                updates.append("resource_id")
            if obj.status == "done" or not already_live:
                obj.status = "pending"
                obj.not_before = timezone.now()
                updates.extend(("status", "not_before"))
        elif endpoint in ("/events/live/", "/fixtures/changes/") or (
            endpoint == "/fixtures" and params.get("live") == "all"
        ):
            if obj.refresh_seconds != frequency:
                obj.refresh_seconds = frequency
                updates.append("refresh_seconds")
                if obj.status == "done":
                    obj.status = "pending"
                    updates.append("status")
                obj.not_before = timezone.now()
                updates.append("not_before")
        elif ((
            _active_player_priority()
            or (
                # This request is already focused by a verified native
                # /players/teams or /players/seasons response. A pre-existing
                # priority=48 task must inherit that priority even if the
                # global ACTIVE_PLAYER_PRIORITY opt-in is disabled.
                endpoint == "/players" and kind == "player_season"
                and priority == 29
                and type(params.get("id")) is int
                and str(params["id"]) == str(resource_id)
                and type(params.get("season")) is int
                and 1900 <= params["season"] <= _utc_today().year
            )
        ) and kind in ("player", "player_season")
              and obj.status in ("pending", "retry")
              and priority < obj.priority):
            # Exact native player ID + params already determine task identity.
            # Never reopen blocked, completed or skipped archive work.
            obj.priority = priority
            updates.append("priority")
        elif kind == "date":
            # Existing future/current calendar pages must be refreshed when
            # their due date arrives, not remain permanently marked done.
            if obj.priority != priority:
                obj.priority = priority
                updates.append("priority")
            if obj.refresh_seconds != frequency:
                old_frequency = obj.refresh_seconds
                obj.refresh_seconds = frequency
                updates.append("refresh_seconds")
                if frequency and (
                    obj.status == "done"
                    or old_frequency > frequency
                ):
                    obj.status = "pending"
                    obj.not_before = timezone.now()
                    updates.extend(("status", "not_before"))
        if updates:
            obj.save(update_fields=(*set(updates), "updated_at"))
    return int(created)


def seed(provider, *, start=START_DATE, end=None):
    end = end or _utc_today()
    if start < MIN_HISTORY_DATE or end < start:
        raise ValueError("Historical archive dates must be >= 2000-01-01")
    count = 0
    if provider.slug == "api_football":
        for endpoint in API_STATIC:
            count += enqueue(
                provider, endpoint,
                priority=0 if endpoint == "/odds/live" else 10,
                source_since=start,
            )
        # API-Football's /fixtures?date collects all competitions for that date.
        # Historical listing does not recreate the old live/odds observations.
        day = start
        while day <= end:
            count += enqueue(
                provider, "/fixtures", {"date": day.isoformat()},
                priority=_date_priority(day), source_since=start, kind="date",
                resource_id=str(day),
            )
            day += timedelta(days=1)
        count += enqueue(
            provider, "/fixtures", {"live": "all"},
            priority=0, source_since=start, kind="live",
        )
    elif provider.slug == "bsd_football":
        current_only = os.getenv("MAGICSCORE_ARCHIVE_CURRENT_ONLY", "0") == "1"
        modern_indices = {
            "/leagues/", "/teams/", "/players/", "/events/",
            "/events/live/", "/predictions/",
        }
        for endpoint in BSD_LIST:
            if current_only and endpoint not in modern_indices:
                continue
            # Global lists are paged; the response will queue further pages.
            params = {"limit": 200, "offset": 0} if endpoint not in (
                "/events/live/", "/bookmakers/",
            ) else {}
            if endpoint == "/events/":
                # The unfiltered global event catalogue includes fixtures
                # older than the user-defined Oct-1 historical boundary.
                # BSD documents date_from for /events/.
                params["date_from"] = start.isoformat()
            count += enqueue(
                provider, endpoint, params,
                priority=(
                    0 if endpoint == "/events/live/" else
                    60 if current_only and endpoint in ("/players/", "/teams/") else
                    35 if current_only and endpoint == "/predictions/" else
                    20 if current_only else 10
                ),
                source_since=start, kind="index",
            )
        day = start
        while day <= end:
            date_params = {"date_from": str(day), "date_to": str(day),
                           "limit": 200, "offset": 0}
            for endpoint in (("/events/",) if current_only else
                             ("/events/", "/transfers/", "/broadcasts/")):
                count += enqueue(
                    provider, endpoint, date_params,
                    priority=_date_priority(day), source_since=start,
                    kind="date", resource_id=str(day),
                )
            day += timedelta(days=1)
        if current_only:
            # Existing global pages retain old priority=10 after a change
            # of policy. Reprioritize them only once and let already
            # discovered player details (priority=50) run between pages.
            for ep in ("/players/", "/teams/"):
                ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint=ep, resource_kind="index",
                    priority__lt=60,
                ).update(priority=60)
        # Machine-readable full endpoint catalog, do not modify or filter.
        count += enqueue(
            provider, "/__openapi__", priority=1, source_since=start,
            kind="api_schema",
        )
        count += enqueue(
            provider, "/coverage/", priority=5, source_since=start,
        )
    else:
        raise ValueError("Only API-Football and BSD football are supported")
    return count


def seed_future_calendar(provider, *, today=None, days=None):
    """Upcoming fixtures with bounded daily refresh; preserve Oct history."""
    if days is None:
        raw = os.getenv(
            "MAGICSCORE_ARCHIVE_FUTURE_DAYS", str(FUTURE_CALENDAR_DAYS),
        )
        if raw not in ("14", "30", "60", "90"):
            raise ValueError("Archive future horizon must be 14, 30, 60 or 90")
        days = int(raw)
    today = today or _utc_today()
    total = 0
    for delta in range(1, days + 1):
        day = today + timedelta(days=delta)
        if provider.slug == "api_football":
            total += enqueue(
                provider, "/fixtures", {"date": day.isoformat()},
                priority=_date_priority(day, today=today),
                kind="date", resource_id=str(day),
            )
        elif provider.slug == "bsd_football":
            total += enqueue(
                provider, "/events/", {
                    "date_from": str(day), "date_to": str(day),
                    "limit": 200, "offset": 0,
                },
                priority=_date_priority(day, today=today),
                kind="date", resource_id=str(day),
            )
    return total


def seed_older_history(provider, *, today=None, max_days=7):
    """Add a bounded backwards date slice; no new polling of old live odds.

    Uses existing queued dates as a durable cursor, no new model/migration.
    Default historical floor stays 2026-10-01 until paid-mode opt-in.
    """
    raw = os.getenv("MAGICSCORE_ARCHIVE_HISTORY_EARLIEST", START_DATE.isoformat())
    try:
        target = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("Invalid archive history earliest date") from exc
    if not MIN_HISTORY_DATE <= target <= START_DATE:
        raise ValueError("History earliest date must be 2000-01-01..2026-10-01")
    first = ProviderArchiveTask.objects.filter(
        provider=provider, resource_kind="date",
    ).order_by("resource_id").values_list("resource_id", flat=True).first()
    try:
        lowest = date.fromisoformat(first) if first else START_DATE
    except ValueError:
        lowest = START_DATE
    if lowest <= target:
        return 0
    total = 0
    end = lowest - timedelta(days=1)
    start = max(target, end - timedelta(days=max_days - 1))
    for offset in range((end - start).days + 1):
        day = end - timedelta(days=offset)
        if provider.slug == "api_football":
            total += enqueue(
                provider, "/fixtures", {"date": day.isoformat()},
                priority=_date_priority(day, today=today), source_since=day,
                kind="date", resource_id=str(day),
            )
        elif provider.slug == "bsd_football":
            total += enqueue(
                provider, "/events/", {
                    "date_from": str(day), "date_to": str(day),
                    "limit": 200, "offset": 0,
                },
                priority=_date_priority(day, today=today), source_since=day,
                kind="date", resource_id=str(day),
            )
    return total


def reprioritize_date_backlog(provider, *, today=None):
    """Latest-first calendar, with no endless polling after a date expires."""
    today = today or _utc_today()
    now = timezone.now()
    qs = ProviderArchiveTask.objects.filter(
        provider=provider, resource_kind="date",
        status__in=("pending", "retry", "done"),
    ).only(
        "id", "priority", "resource_id", "refresh_seconds",
        "status", "not_before", "endpoint", "params",
    )
    changed = []
    fields = ("priority", "refresh_seconds", "status", "not_before")
    for task in qs.iterator(chunk_size=500):
        try:
            day = date.fromisoformat(task.resource_id)
        except (TypeError, ValueError):
            continue
        dirty = False
        new_priority = _date_priority(day, today=today)
        if task.priority != new_priority:
            task.priority = new_priority
            dirty = True
        # Future listings once/day, current listing every five minutes,
        # past dates exactly one final time, then stop.
        interval = _refresh_seconds(
            provider, task.endpoint, task.params,
        )
        if task.refresh_seconds != interval:
            was_refreshing = bool(task.refresh_seconds)
            task.refresh_seconds = interval
            dirty = True
            if task.status == "done" and interval:
                task.status = "pending"
                task.not_before = now
            elif was_refreshing and task.status == "pending":
                task.not_before = now
        if dirty:
            changed.append(task)
            if len(changed) >= 250:
                ProviderArchiveTask.objects.bulk_update(
                    changed, fields, batch_size=250,
                )
                changed.clear()
    if changed:
        ProviderArchiveTask.objects.bulk_update(
            changed, fields, batch_size=250,
        )


def expire_live_details(provider, active_native_ids):
    """After a current live listing, allow one final nonlive detail fetch.

    Avoid endless polling of finished fixtures; never discard saved RAW.
    Running tasks are intentionally not interrupted.
    """
    ProviderArchiveTask.objects.filter(
        provider=provider, resource_kind="live_detail",
        status__in=("pending", "retry"), refresh_seconds__gt=0,
    ).exclude(resource_id__in=[str(x) for x in active_native_ids]).update(
        refresh_seconds=0, priority=8, not_before=timezone.now(),
    )


def _rows(payload):
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for name in ("response", "results", "data", "items", "seasons", "players", "matches", "events"):
        rows = payload.get(name)
        if isinstance(rows, list):
            return rows
    return []


def _id(row, *names):
    if not isinstance(row, dict):
        return None
    for name in names:
        val = row.get(name)
        if _value(val):
            return val
    return None


def _bsd_event_date(row):
    """Only skip old matches when BSD gives an unambiguous source date.

    The full list reply is ALWAYS archived regardless of date; this controls
    whether new per-event HTTP requests consume the current budget.
    """
    if not isinstance(row, dict):
        return None
    candidates = [row.get(k) for k in (
        "event_date", "start_date", "start_time", "start_at", "kickoff_at",
        "kickoff", "date", "utc_date", "startDate",
    )]
    tm = row.get("time")
    if isinstance(tm, dict):
        candidates.extend(tm.get(k) for k in (
            "kickoff_at", "date", "start_time",
        ))
    for value in candidates:
        if isinstance(value, str):
            try:
                return date.fromisoformat(value[:10])
            except ValueError:
                continue
    return None


def expand(provider, task, payload):
    """Schedule children from provider-native IDs, never fuzzy name matching."""
    if not isinstance(payload, (dict, list)):
        return 0
    created = 0
    endpoint = task.endpoint
    since = task.source_since or START_DATE

    def add(path, params=None, *, priority=50, kind="", rid=""):
        nonlocal created
        created += enqueue(
            provider, path, params, priority=priority,
            source_since=since, kind=kind, resource_id=rid,
        )

    if provider.slug == "api_football":
        # API-Football pagination is 1-based. Preserve the original filters.
        paging = payload.get("paging", {}) if isinstance(payload, dict) else {}
        if isinstance(paging, dict):
            current, total = paging.get("current"), paging.get("total")
            if _value(current) and _value(total) and current < total:
                # Preserve source-native owner across pages. Otherwise page 2+
                # of /players?team&season becomes category=other and cannot
                # consume the protected player-data allocation.
                add(endpoint, {**task.params, "page": current + 1},
                    priority=task.priority, kind=task.resource_kind,
                    rid=getattr(task, "resource_id", ""))
        rows = _rows(payload)
        if endpoint == "/leagues":
            for row in rows:
                league = row.get("league") or {}
                lid = _id(league, "id")
                if not lid:
                    continue
                add("/leagues", {"id": lid}, kind="league", rid=lid)
                for season in row.get("seasons") or []:
                    year = season.get("year") if isinstance(season, dict) else None
                    if not _value(year):
                        continue
                    # Historical range includes the 2025/26 and 2026 seasons.
                    if year < since.year - 1:
                        continue
                    args = {"league": lid, "season": year}
                    for ep in (
                        "/teams", "/standings", "/fixtures",
                        "/fixtures/rounds", "/injuries",
                        "/players/topscorers", "/players/topassists",
                        "/players/topyellowcards", "/players/topredcards",
                    ):
                        add(ep, args, kind="league_season", rid=lid)
                    add("/players", {"league": lid, "season": year,
                                     "page": 1}, kind="league_season", rid=lid)
                    # No API-Football /referees resource exists. The referee
                    # is provided as fixture.referee; BSD has referee detail.
        if endpoint == "/teams":
            for row in rows:
                team = row.get("team") if isinstance(row, dict) else None
                venue = row.get("venue") if isinstance(row, dict) else None
                tid = _id(team, "id")
                if tid:
                    add("/players/squads", {"team": tid}, kind="team", rid=tid)
                    add("/teams/seasons", {"team": tid},
                        kind="team", rid=tid)
                    for ep in ("/transfers", "/coachs", "/injuries"):
                        add(ep, {"team": tid}, kind="team", rid=tid)
                    if "season" in task.params:
                        add("/players", {"team": tid,
                                         "season": task.params["season"],
                                         "page": 1},
                            kind="team_season", rid=tid)
                        add("/teams/statistics", {
                            "team": tid, "league": task.params.get("league"),
                            "season": task.params["season"],
                        }, kind="team_season", rid=tid)
                vid = _id(venue, "id")
                if vid:
                    add("/venues", {"id": vid}, kind="venue", rid=vid)
        if endpoint == "/fixtures":
            for row in rows:
                if not isinstance(row, dict):
                    continue
                fixture = row.get("fixture") or {}
                fid = _id(fixture, "id")
                if not fid:
                    continue
                # Historical match data is in scope starting 2026-10-01.
                # Do not waste live/odds capacity on fixtures already settled
                # or on pre-Oct-1 matches returned by season-wide listings.
                from datetime import datetime, timezone as dt_timezone
                stamp = fixture.get("date")
                kickoff = None
                if isinstance(stamp, str):
                    try:
                        kickoff = datetime.fromisoformat(
                            stamp.replace("Z", "+00:00")
                        )
                    except ValueError:
                        pass
                if kickoff is not None and kickoff.tzinfo is not None:
                    if kickoff.astimezone(dt_timezone.utc).date() < since:
                        continue
                status = fixture.get("status") or {}
                short = str(status.get("short") or "").upper() if isinstance(status, dict) else ""
                live_states = {"1H", "HT", "2H", "ET", "BT", "P", "INT", "LIVE"}
                live_now = short in live_states
                from django.utils import timezone as dj_timezone
                recent_enough_for_odds = (
                    kickoff is not None and kickoff.tzinfo is not None
                    and kickoff >= dj_timezone.now() - timedelta(days=7)
                )
                for ep in API_FIXTURE_RESOURCES:
                    # Do not spend quota on empty matchday statistics months
                    # before kickoff. Live/current/settled pages enqueue them.
                    if (ep in API_LIVE_DETAIL_RESOURCES
                            and not live_now and (
                                short in ("NS", "TBD", "PST", "CANC", "ABD")
                                or (kickoff is not None
                                    and kickoff > dj_timezone.now())
                            )):
                        continue
                    if ep == "/odds/live" and not live_now:
                        continue
                    if ep == "/odds" and not recent_enough_for_odds:
                        continue
                    if (live_now and task.params.get("live") == "all"
                            and ep in API_LIVE_DETAIL_RESOURCES
                            and _live_details_enabled()):
                        created += enqueue(
                            provider, ep, {"fixture": fid},
                            source_since=since, kind="live_detail",
                            resource_id=fid, live_detail=True,
                        )
                    else:
                        add(ep, {"fixture": fid},
                            priority=0 if ep == "/odds/live" else 50,
                            kind="fixture", rid=fid)
                teams = row.get("teams") or {}
                home = _id(teams.get("home"), "id")
                away = _id(teams.get("away"), "id")
                if home and away:
                    add("/fixtures/headtohead", {"h2h": f"{home}-{away}"},
                        kind="team_pair", rid=fid)
                # Referee strings already live inside fixture JSON; never
                # fabricate a provider referee-ID lookup from their names.
                venue_id = _id(fixture.get("venue"), "id")
                if venue_id:
                    add("/venues", {"id": venue_id}, kind="venue", rid=venue_id)
        if (endpoint == "/fixtures" and task.params.get("live") == "all"
                and _live_details_enabled()):
            expire_live_details(
                provider, [
                    _id(row.get("fixture"), "id")
                    for row in rows if isinstance(row, dict)
                    and _id(row.get("fixture"), "id")
                ],
            )
        if endpoint in ("/players", "/players/squads",
                        "/fixtures/lineups", "/fixtures/players"):
            from_fixture = (
                _active_player_priority()
                and os.getenv("MAGICSCORE_ARCHIVE_CURRENT_ONLY", "0") == "1"
                and endpoint in ("/fixtures/lineups", "/fixtures/players")
                and task.resource_kind in ("fixture", "live_detail")
                and isinstance(task.params, dict)
                and _value(task.params.get("fixture"))
            )
            for row in rows:
                players = []
                if endpoint == "/players/squads":
                    players = row.get("players") or [] if isinstance(row, dict) else []
                elif endpoint == "/fixtures/lineups":
                    for team_row in rows:
                        if isinstance(team_row, dict):
                            players += [
                                item.get("player") for group in ("startXI", "substitutes")
                                for item in (team_row.get(group) or [])
                                if isinstance(item, dict)
                            ]
                    # Process once instead of once per team.
                    if row is not rows[0]:
                        continue
                elif endpoint == "/fixtures/players":
                    players = [p.get("player") for p in row.get("players") or []
                               if isinstance(p, dict)] if isinstance(row, dict) else []
                else:
                    players = [row.get("player")] if isinstance(row, dict) else []
                for player in players:
                    pid = _id(player, "id")
                    if pid:
                        priority = 14 if from_fixture else 50
                        add("/players/profiles", {"player": pid},
                            priority=priority, kind="player", rid=pid)
                        for ep in ("/transfers", "/sidelined", "/trophies",
                                   "/players/seasons", "/players/teams"):
                            add(ep, {"player": pid}, priority=priority,
                                kind="player", rid=pid)
        if endpoint in ("/players/teams", "/players/seasons"):
            # Both official career endpoints can reveal confirmed seasons.
            # /players/teams supplies memberships; /players/seasons may
            # include seasons absent from the current club list. Queue only
            # seasons actually returned for this exact native player ID.
            player_id = task.params.get("player") if isinstance(task.params, dict) else None
            echoed = payload.get("parameters") if isinstance(payload, dict) else None
            if (str(player_id or "").isdigit() and int(player_id) > 0
                    and not (isinstance(payload, dict) and payload.get("errors"))
                    and (not isinstance(echoed, dict)
                         or echoed.get("player") is None
                         or str(echoed["player"]) == str(player_id))):
                years = (
                    [
                        year for entry in rows if isinstance(entry, dict)
                        for year in (
                            entry.get("seasons")
                            if isinstance(entry.get("seasons"), list) else []
                        )
                    ]
                    if endpoint == "/players/teams"
                    else [year for year in rows if type(year) is int]
                )
                verified_years = sorted({
                    year for year in years
                    if type(year) is int and 1900 <= year <= _utc_today().year
                }, reverse=True)
                current_year = _utc_today().year
                for year in verified_years:
                    add("/players", {"id": int(player_id), "season": year},
                        priority=(
                            18 if (_active_player_priority()
                                   and task.priority <= 14)
                            else 29 if task.priority <= 26 else 48
                        ),
                        kind="player_season", rid=str(player_id))
                    # A fixture-level injury listing cannot cover the
                    # player's season-wide absence history. API-Football
                    # explicitly requires season with a player filter.
                    # Bound this to two source-confirmed recent seasons,
                    # never derive missing years from age or team names.
                    if year >= current_year - 1:
                        add("/injuries", {
                            "player": int(player_id), "season": year,
                        }, priority=34 if task.priority <= 34 else 48,
                            kind="player", rid=str(player_id))
                if endpoint == "/players/teams":
                    # The list does NOT expose a reliable club/national flag.
                    # Backfill missing /teams?id=... classifications from the
                    # exact native team IDs already returned by this player.
                    # One request per previously unobserved team, deduplicated
                    # globally by (endpoint, params); never per player/season.
                    from provider_data.archive_models import (
                        ProviderArchiveEntityObservation,
                    )
                    candidates = {
                        int(team["id"]) for entry in rows[:100]
                        for team in [entry.get("team") if isinstance(entry, dict) else None]
                        if isinstance(team, dict)
                        and type(team.get("id")) is int and team["id"] > 0
                        and type(team.get("national")) is not bool
                    }
                    if candidates:
                        found = {
                            int(native_team_id)
                            for native_team_id in (
                                ProviderArchiveEntityObservation.objects.filter(
                                    provider=provider,
                                    entity_type="team",
                                    external_id__in=[str(n) for n in candidates],
                                    data__team__national__isnull=False,
                                ).values_list("external_id", flat=True)
                            )
                        }
                        for native_team_id in sorted(candidates - found):
                            add("/teams", {"id": native_team_id},
                                priority=32, kind="player_team_classification",
                                rid=str(native_team_id))
        if endpoint == "/coachs":
            for row in rows:
                cid = _id(row, "id")
                if cid:
                    for ep in ("/coachs", "/trophies"):
                        add(ep, {"id" if ep == "/coachs" else "coach": cid},
                            kind="coach", rid=cid)
    elif provider.slug == "bsd_football":
        # Machine-readable BSD OpenAPI is the endpoint catalog of record.
        # Add every parameterless documented GET automatically, even if a
        # future BSD release introduces a previously unknown resource.
        if endpoint == "/__openapi__" and isinstance(payload, dict):
            paths = payload.get("paths") or {}
            if isinstance(paths, dict):
                for spec_path, operations in paths.items():
                    if (not isinstance(spec_path, str)
                            or not spec_path.startswith("/api/v2/")
                            or not isinstance(operations, dict)
                            or not isinstance(operations.get("get"), dict)):
                        continue
                    if "{" in spec_path or "}" in spec_path:
                        continue
                    parameters = (
                        (operations.get("parameters") or [])
                        + (operations["get"].get("parameters") or [])
                    )
                    required_query = any(
                        isinstance(p, dict) and p.get("in") == "query"
                        and p.get("required")
                        for p in parameters
                    )
                    if not required_query:
                        add(spec_path[len("/api/v2"):], kind="openapi_get",
                            priority=30)
        if isinstance(payload, dict):
            # BSD count/next/offset pagination; no arbitrary page cap.
            nxt = payload.get("next")
            if isinstance(nxt, str) and nxt:
                parsed = urlparse(nxt)
                if parsed.hostname in ("sports.bzzoiro.com", None):
                    args = {k: values[-1] for k, values in
                            parse_qs(parsed.query).items() if values}
                    if args and args != task.params:
                        add(endpoint, args, priority=task.priority,
                            kind=task.resource_kind)
        resource_roots = {
            "/leagues/": ("league", "leagues"),
            "/teams/": ("team", "teams"),
            "/players/": ("player", "players"),
            "/managers/": ("manager", "managers"),
            "/referees/": ("referee", "referees"),
            "/venues/": ("venue", "venues"),
            "/tv-channels/": ("tv", "tv-channels"),
            "/events/": ("event", "events"),
            "/predictions/": ("prediction", "predictions"),
        }
        if endpoint in resource_roots:
            from provider_data.archive_openapi import discover_entity_gets
            kind, base = resource_roots[endpoint]
            for row in _rows(payload):
                rid = _id(row, "id", "event_id",
                          f"{kind}_id")
                if not rid:
                    continue
                if kind == "event":
                    kickoff_date = _bsd_event_date(row)
                    if _match_centric_bsd():
                        # Current-only cannot expand a million historical
                        # events using a common seed source_since (Oct 1).
                        # Unknown dates are kept in RAW, not guessed current.
                        cutoff = _utc_today() - timedelta(days=2)
                        if kickoff_date is None or kickoff_date < cutoff:
                            continue
                    elif kickoff_date is not None and kickoff_date < since:
                        continue
                add(f"/{base}/{rid}/", kind=kind, rid=rid)
                # For current match discovery, OpenAPI enumeration must not
                # bypass the availability gate by inserting all subresources.
                if not (_match_centric_bsd() and kind == "event"):
                    discover_entity_gets(provider, kind, rid, add)
                if kind == "event":
                    if _match_centric_bsd():
                        # Preserve resource_kind=event: the existing
                        # CURRENT_ONLY/verified-link filter must protect
                        # these tasks as well as ordinary match details.
                        add(f"/events/{rid}/availability/",
                            priority=35, kind="event", rid=rid)
                    else:
                        for sub in BSD_EVENT_RESOURCES:
                            add(f"/events/{rid}/{sub}/",
                                kind="event", rid=rid)
                elif kind == "team":
                    for sub in BSD_TEAM_RESOURCES:
                        add(f"/teams/{rid}/{sub}/", kind="team", rid=rid)
                    for ep in (
                        "/transfers/", "/transfers/ledger/",
                        "/transfers/routes/",
                    ):
                        add(ep, {"team_id": rid}, kind="team", rid=rid)
                elif kind == "player":
                    for sub in BSD_PLAYER_RESOURCES:
                        add(f"/players/{rid}/{sub}/", kind="player", rid=rid)
                elif kind == "manager":
                    for sub in BSD_MANAGER_RESOURCES:
                        add(f"/managers/{rid}/{sub}/", kind="manager", rid=rid)
                elif kind == "referee":
                    for sub in BSD_REFEREE_RESOURCES:
                        add(f"/referees/{rid}/{sub}/",
                            kind="referee", rid=rid)
                elif kind == "venue":
                    for sub in BSD_VENUE_RESOURCES:
                        add(f"/venues/{rid}/{sub}/", kind="venue", rid=rid)
                elif kind == "tv":
                    add(f"/tv-channels/{rid}/broadcasts/", kind="tv", rid=rid)
                elif kind == "league":
                    for sub in ("seasons", "season"):
                        add(f"/leagues/{rid}/{sub}/",
                            kind="league", rid=rid)
        # Query only observed capabilities, never manufacture an empty
        # lineup/statistic from an absent or negative availability response.
        if _match_centric_bsd():
            match = re.fullmatch(r"/events/([0-9]+)/availability/", endpoint)
            if match is not None and isinstance(payload, dict):
                rid = match.group(1)
                available = payload.get("available")
                if isinstance(available, dict):
                    for flag, part in BSD_AVAILABILITY_CHILDREN:
                        if available.get(flag) is True:
                            if (_live_details_enabled()
                                    and payload.get("status") == "live"
                                    and part in BSD_LIVE_DETAIL_RESOURCES):
                                created += enqueue(
                                    provider, f"/events/{rid}/{part}/",
                                    source_since=since, kind="live_detail",
                                    resource_id=rid, live_detail=True,
                                )
                            else:
                                add(f"/events/{rid}/{part}/",
                                    priority=40, kind="event", rid=rid)
        if endpoint.endswith("/seasons/") and endpoint.startswith("/leagues/"):
            try:
                league_id = int(endpoint.split("/")[2])
            except (IndexError, ValueError):
                league_id = None
            if league_id:
                for item in _rows(payload):
                    sid = _id(item, "id", "season_id")
                    if not sid:
                        continue
                    add(f"/leagues/{league_id}/standings/",
                        {"season_id": sid}, kind="season", rid=sid)
                    add(f"/leagues/{league_id}/venues/",
                        {"season_id": sid}, kind="season", rid=sid)
                    add(f"/leagues/{league_id}/bestxi/{sid}/",
                        kind="season", rid=sid)
                    add(f"/leagues/{league_id}/seasons/{sid}/venues/",
                        kind="season", rid=sid)
                    # Matchday best XI is its own documented endpoint.
                    stages = item.get("stages") if isinstance(item, dict) else []
                    for stage in stages or []:
                        rounds = stage.get("rounds") if isinstance(stage, dict) else 0
                        if _value(rounds):
                            for number in range(1, rounds + 1):
                                add(f"/leagues/{league_id}/bestxi/{sid}/{number}/",
                                    kind="season_round", rid=sid)
                    add("/events/", {"season_id": sid,
                                     "limit": 200, "offset": 0},
                        kind="season", rid=sid)
                    for stat in ("scorers", "assists", "yellowcards",
                                 "redcards", "fouls"):
                        add(f"/leagues/{league_id}/top/{stat}/",
                            {"season_id": sid}, kind="season", rid=sid)
        if endpoint == "/events/live/":
            active_ids = []
            for row in _rows(payload):
                fid = _id(row, "id", "event_id")
                if fid:
                    active_ids.append(fid)
                    if _live_details_enabled():
                        created += enqueue(
                            provider, f"/events/{fid}/",
                            source_since=since, kind="live_detail",
                            resource_id=fid, live_detail=True,
                        )
                        parts = (
                            ("availability", "incidents")
                            if _match_centric_bsd() else BSD_LIVE_DETAIL_RESOURCES
                        )
                        for part in parts:
                            created += enqueue(
                                provider, f"/events/{fid}/{part}/",
                                source_since=since, kind="live_detail",
                                resource_id=fid, live_detail=True,
                            )
                    else:
                        add(f"/events/{fid}/", kind="event", rid=fid)
            if _live_details_enabled():
                expire_live_details(provider, active_ids)
        if endpoint == "/worldcup/squads/":
            for row in _rows(payload):
                tid = _id(row, "team_id", "id")
                if tid:
                    add(f"/worldcup/squads/{tid}/",
                        kind="worldcup_team", rid=tid)
    return created
