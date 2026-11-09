"""Bounded season-fixture discovery for every active, source-identified league.

Never enumerates vendor leagues, guesses IDs or pays for unavailable seasons.
A completed (league, season) result is refreshed at most weekly. The existing
14-day global date collector remains authoritative for nearby fixtures.
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.quota import DailyQuota, QuotaPaused
from data_collector.api_football.global_collector import GlobalApiFootballCollector
from football.models import ExternalSeasonId, ExternalTournamentId


IDENTITY = re.compile(r"^([1-9][0-9]{0,9}):((?:19|20)[0-9]{2})$")
MAX_IDENTITIES = 4000
ALLOWED_STATUSES = {"NS", "PST"}  # Never publish provisional TBD kickoffs.


def select_active_seasons(now, *, limit=MAX_IDENTITIES):
    """Exact canonical league/season links, active within a bounded window."""
    rows = list(
        ExternalSeasonId.objects.filter(
            provider="api_football",
            season__matches__start_timestamp__gte=now - timedelta(days=120),
            season__matches__start_timestamp__lt=now + timedelta(days=45),
        ).order_by("external_id")
        .values_list("external_id", "season__tournament_id")
        .distinct()[:limit + 1]
    )
    if len(rows) > limit:
        raise CommandError("Season identity discovery cap exceeded; no HTTP")
    tournament_ids = {tournament_id for _, tournament_id in rows}
    mappings = dict(
        ExternalTournamentId.objects.filter(
            provider="api_football", tournament_id__in=tournament_ids,
        ).values_list("tournament_id", "external_id")
    )
    pairs = []
    for external, tournament_id in rows:
        match = IDENTITY.fullmatch(external)
        if not match or mappings.get(tournament_id) != match.group(1):
            continue  # No fuzzy matching or inferred season ownership.
        season = int(match.group(2))
        if now.year - 2 <= season <= now.year + 1:
            pairs.append((int(match.group(1)), season))
    return sorted(set(pairs))


def due_pairs(pairs, state, now, min_refresh_days):
    if not isinstance(state, dict) or state.get("version") != 1:
        raise CommandError("Invalid season calendar state; no requests")
    times = state.get("last_success")
    if not isinstance(times, dict):
        raise CommandError("Invalid season calendar success map")
    due = []
    for league, season in pairs:
        key = f"{league}:{season}"
        raw = times.get(key)
        last = None
        if raw is not None:
            if not isinstance(raw, str):
                raise CommandError("Invalid season calendar timestamp")
            try:
                last = parse_datetime(raw)
            except ValueError as exc:
                raise CommandError("Invalid season calendar timestamp") from exc
            if last is None or timezone.is_naive(last) or last > now + timedelta(minutes=5):
                raise CommandError("Invalid season calendar timestamp")
        if last is None or now - last >= timedelta(days=min_refresh_days):
            due.append((last or datetime.min.replace(tzinfo=dt_timezone.utc), league, season))
    due.sort()
    return [(league, season) for _, league, season in due]


def _read_state(path):
    try:
        if path.is_symlink() or path.stat().st_size > 512 * 1024:
            raise CommandError("Season calendar state is unsafe")
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "last_success": {}}
    except (OSError, ValueError) as exc:
        raise CommandError("Cannot read season calendar state") from exc
    return value


def _save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def future_fixtures(payload, *, league, season, now):
    """Validate provenance and project only dated future schedule rows."""
    if not isinstance(payload, dict) or payload.get("errors"):
        raise CommandError(f"Provider error for {league}:{season}")
    rows = payload.get("response")
    if not isinstance(rows, list) or len(rows) > 1500:
        raise CommandError(f"Invalid season fixture response for {league}:{season}")
    paging = payload.get("paging") or {}
    if not isinstance(paging, dict) or int(paging.get("total") or 1) != 1:
        raise CommandError(f"Partial season fixture response for {league}:{season}")
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            raise CommandError("Malformed fixture row")
        source = row.get("league") or {}
        if str(source.get("id")) != str(league) or source.get("season") != season:
            raise CommandError("Source league/season identity mismatch")
        fixture = row.get("fixture") or {}
        # Finished and TBD games may legitimately have no usable kickoff;
        # they are not season calendar candidates and must not abort the
        # whole league's otherwise valid upcoming schedule.
        if (fixture.get("status") or {}).get("short") not in ALLOWED_STATUSES:
            continue
        kickoff = parse_datetime(fixture.get("date") or "")
        if kickoff is None or timezone.is_naive(kickoff):
            raise CommandError("Invalid scheduled fixture kickoff")
        if now - timedelta(days=1) <= kickoff < now + timedelta(days=460):
            selected.append(row)
    return selected


class Command(BaseCommand):
    help = "Incrementally fill full-season schedules for all locally verified active leagues."

    def add_arguments(self, parser):
        parser.add_argument("--max-requests", type=int, default=20)
        parser.add_argument("--min-refresh-days", type=int, default=7)
        parser.add_argument("--max-runtime-seconds", type=int, default=180)
        parser.add_argument("--state-file", default="artifacts/season_calendar/last_success.json")

    def handle(self, *args, **options):
        maximum = options["max_requests"]
        refresh = options["min_refresh_days"]
        deadline = options["max_runtime_seconds"]
        if not 1 <= maximum <= 30 or not 1 <= refresh <= 30 or not 30 <= deadline <= 300:
            raise CommandError("Unsafe seasonal collection limits")
        quota = DailyQuota.from_environment()
        if quota is None or quota.consumer != "calendar" or quota.daily_limit != 75000:
            raise CommandError("Season collection requires paid confirmed calendar ledger")
        now = timezone.now()
        path = Path(options["state_file"])
        state = _read_state(path)
        pairs = select_active_seasons(now)
        queue = due_pairs(pairs, state, now, refresh)
        self.stdout.write(
            f"SEASON_CALENDAR eligible={len(pairs)} due={len(queue)} "
            f"limit={maximum} refresh_days={refresh}"
        )
        if not queue:
            return
        collector = GlobalApiFootballCollector(
            cursor=None, max_requests=maximum, daily_reserve=500,
            client=ApiFootballClient(max_retries=0), logger=self.stdout.write,
        )
        completed = created = refreshed = 0
        started = time.monotonic()
        try:
            for league, season in queue:
                if completed >= maximum or time.monotonic() - started >= deadline:
                    break
                if not collector.quota_available():
                    break
                try:
                    response = collector._request(
                        "fixtures", {"league": league, "season": season},
                        use_cache=False,
                    )
                except QuotaPaused as exc:
                    self.stdout.write(f"SEASON_CALENDAR PAUSED reason={exc.reason}")
                    break
                rows = future_fixtures(
                    response, league=league, season=season, now=now,
                )
                prev_created, prev_refreshed = collector.matches_created, collector.matches_existing
                with transaction.atomic():
                    for row in rows:
                        collector._upsert_fixture(row)
                created += collector.matches_created - prev_created
                refreshed += collector.matches_existing - prev_refreshed
                completed += 1
                state["last_success"][f"{league}:{season}"] = timezone.now().isoformat()
                _save_state(path, state)  # Only after complete transaction.
                self.stdout.write(
                    f"SEASON_CALENDAR league={league} season={season} "
                    f"source_rows={len(response['response'])} future={len(rows)}"
                )
        finally:
            collector.client.close()
        self.stdout.write(
            f"SEASON_CALENDAR RESULT eligible={len(pairs)} due={len(queue)} "
            f"checked={completed} created={created} refreshed={refreshed} "
            f"provider_http={collector.client.request_count}"
        )
