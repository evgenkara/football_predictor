"""Focus archived API-Football collection on actual upcoming-match Player Center.

No provider HTTP, no quota changes and no production writes. Select genuine
native fixture + squad IDs from saved source proof; enqueue at most a bounded
number of missing /players/squads tasks; promote only near-match biographies,
season discovery and every verified historical /players season.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from football.models import ExternalMatchId, RawMatchData

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveTask,
)
from provider_data.archive_plan import enqueue, task_key
from provider_data.management.commands.prioritize_active_player_careers import (
    _id, find_active_players,
)
from provider_data.models import Provider

TASK_PRIORITIES = {
    "/players/profiles": 23,
    "/players/teams": 25,
    "/players/seasons": 26,
    "/players": 27,
}
SQUAD_PRIORITY = 21
HISTORICAL_SEASON_PRIORITY = 29  # Exact native-ID season only.
BULK_TEAM_SEASON_PRIORITY = 28  # One /players page can enrich multiple players.



def _legacy_lineup_player_ids(fixtures, *, now, past_hours, hours):
    """Recover exact player IDs from already saved API-Football match lineups.

    A native ExternalMatchId must identify the same canonical match and the
    original response must echo that fixture and one of its native team IDs.
    Never join a player by name or accept unverified fixture identity.
    """
    fixture_by_id = {
        _id(row["external_match_id"]): row for row in fixtures
        if _id(row.get("external_match_id"))
    }
    if not fixture_by_id:
        return []
    aliases = ExternalMatchId.objects.filter(
        provider="api_football",
        external_id__in=fixture_by_id,
        match__start_timestamp__gte=now - timedelta(hours=past_hours),
        match__start_timestamp__lte=now + timedelta(hours=hours),
    ).values_list("match_id", "external_id", "match__start_timestamp")
    by_match = {}
    for match_id, external_id, kickoff in aliases.iterator(chunk_size=500):
        fid = _id(external_id)
        row = fixture_by_id.get(fid)
        if (row and abs((kickoff - row["match__start_timestamp"]).total_seconds())
                <= 3 * 3600):
            by_match[match_id] = fid
    if not by_match:
        return []
    players_by_fixture = defaultdict(set)
    raws = RawMatchData.objects.filter(
        match_id__in=by_match, provider="api_football", data_type="lineups",
    ).only("match_id", "data").iterator(chunk_size=100)
    for raw in raws:
        fid = by_match[raw.match_id]
        data = raw.data
        if not isinstance(data, dict):
            continue
        request = data.get("parameters")
        response = data.get("response")
        if (not isinstance(request, dict)
                or _id(request.get("fixture")) != fid
                or not isinstance(response, list)):
            continue
        fixture = fixture_by_id[fid]
        teams = {
            _id(fixture.get("external_home_team_id")),
            _id(fixture.get("external_away_team_id")),
        }
        teams.discard(None)
        for side in response:
            if not isinstance(side, dict):
                continue
            team = side.get("team")
            if (not isinstance(team, dict)
                    or _id(team.get("id")) not in teams):
                continue
            for field in ("startXI", "substitutes"):
                people = side.get(field)
                if not isinstance(people, list):
                    continue
                for item in people:
                    p = item.get("player") if isinstance(item, dict) else None
                    pid = _id(p.get("id")) if isinstance(p, dict) else None
                    if (pid and isinstance(p.get("name"), str)
                            and p["name"].strip()):
                        players_by_fixture[fid].add(pid)
    ordered = []
    seen = set()
    for fixture in fixtures:
        fid = _id(fixture["external_match_id"])
        for pid in sorted(players_by_fixture[fid], key=int):
            if pid not in seen:
                ordered.append(pid)
                seen.add(pid)
    return ordered


def _missing_player_tasks(provider, ordered_ids, maximum):
    """Plan only missing, source-verified player jobs, bounded and idempotent."""
    if not maximum:
        return []
    planned = []
    endpoints = (
        ("/players/teams", 25),
        ("/players/seasons", 26),
        ("/players/profiles", 23),
    )
    for start in range(0, len(ordered_ids), 100):
        batch = ordered_ids[start:start + 100]
        wanted = []
        for pid in batch:
            for endpoint, priority in endpoints:
                params = {"player": int(pid)}
                wanted.append((
                    task_key(endpoint, params), pid, endpoint, params, priority,
                ))
        existing = set(ProviderArchiveTask.objects.filter(
            provider=provider, request_hash__in=[row[0] for row in wanted],
        ).values_list("request_hash", flat=True))
        for key, pid, endpoint, params, priority in wanted:
            if key not in existing:
                planned.append((pid, endpoint, params, priority))
                if len(planned) == maximum:
                    return planned
    return planned


def _plan(*, provider, now, hours, past_hours, max_matches, max_players, max_new_squads,
          max_promotions, max_new_player_tasks):
    fixtures, team_ids, squad_sources, player_ids = find_active_players(
        provider, now=now, max_links=max_matches,
        max_players=max_players, max_squads=5000, horizon_hours=hours,
        past_hours=past_hours,
        balance_across_teams=True,
    )
    legacy_players = _legacy_lineup_player_ids(
        fixtures, now=now, past_hours=past_hours, hours=hours,
    ) if max_new_player_tasks else []
    for pid in legacy_players:
        if len(player_ids) >= max_players:
            break
        player_ids.add(pid)
    # Keep new-task selection within the *same* bounded selected player set.
    # Saved match lineups first; already-known squad IDs only fill remaining
    # slots. Do not fabricate a profile or requeue a terminal task.
    ordered_players = list(dict.fromkeys(
        [p for p in legacy_players if p in player_ids]
        + sorted(player_ids, key=int)
    ))[:max_players]
    new_player_tasks = _missing_player_tasks(
        provider, ordered_players, max_new_player_tasks,
    )
    first_kickoff = None
    team_first = {}
    for fixture in fixtures:
        kickoff = fixture["match__start_timestamp"]
        first_kickoff = min(first_kickoff, kickoff) if first_kickoff else kickoff
        for key in ("external_home_team_id", "external_away_team_id"):
            native_id = _id(fixture.get(key))
            if native_id:
                # Upcoming games ahead of retrospective catch-up, ordered
                # by proximity rather than the oldest chronological kickoff.
                rank = (0, (kickoff - now).total_seconds()) if kickoff >= now else (
                    1, (now - kickoff).total_seconds()
                )
                team_first[native_id] = min(
                    rank, team_first.get(native_id, rank),
                )

    ordered_teams = sorted(
        team_first, key=lambda team_id: (team_first[team_id], int(team_id)),
    )
    # Any already-successful, correctly owned and fresh saved roster means
    # we should not make a fresh request merely to rediscover its player IDs.
    active_rosters = set()
    if ordered_teams:
        qs = ProviderArchiveEntityObservation.objects.filter(
            provider=provider, entity_type="team_squad",
            external_id__in=ordered_teams,
            receipt__endpoint="/players/squads",
            receipt__http_status=200,
            observed_at__gte=now - timedelta(days=90),
            observed_at__lte=now,
        ).only("external_id", "data").order_by("-observed_at", "-pk")[:5000]
        for obs in qs.iterator(chunk_size=200):
            data = obs.data
            team = data.get("team") if isinstance(data, dict) else None
            people = data.get("players") if isinstance(data, dict) else None
            if (isinstance(team, dict)
                    and _id(team.get("id")) == obs.external_id
                    and isinstance(people, list)
                    and any(isinstance(p, dict) and _id(p.get("id"))
                            and isinstance(p.get("name"), str)
                            and p["name"].strip() for p in people)):
                active_rosters.add(obs.external_id)

    missing_rosters = [team_id for team_id in ordered_teams
                       if team_id not in active_rosters]
    hashes = {task_key("/players/squads", {"team": int(native)}): native
              for native in missing_rosters}
    squad_tasks = {}
    if hashes:
        for task in ProviderArchiveTask.objects.filter(
            provider=provider, request_hash__in=hashes,
        ).only("pk", "request_hash", "params", "endpoint",
               "resource_id", "resource_kind", "status", "priority"):
            squad_tasks[task.request_hash] = task

    grouped = defaultdict(list)
    squad_counts = Counter()
    new_squads = []
    for team_id in missing_rosters:
        key = task_key("/players/squads", {"team": int(team_id)})
        task = squad_tasks.get(key)
        if task is None:
            if len(new_squads) < max_new_squads:
                new_squads.append(team_id)
            else:
                squad_counts["deferred_by_cap"] += 1
            continue
        # Pre-existing task may carry a different resource owner despite
        # matching endpoint+params hash. Never mutate that task by guessing.
        if (task.endpoint != "/players/squads"
                or not isinstance(task.params, dict)
                or _id(task.params.get("team")) != team_id
                or task.resource_kind != "team"
                or task.resource_id != team_id):
            squad_counts["invalid_owner"] += 1
            continue
        squad_counts[task.status] += 1
        if task.status in ("pending", "retry") and task.priority > SQUAD_PRIORITY:
            grouped[SQUAD_PRIORITY].append(task.pk)

    tasks = ProviderArchiveTask.objects.filter(
        provider=provider, status__in=("pending", "retry"),
        resource_id__in=player_ids,
        resource_kind__in=("player", "player_season"),
        endpoint__in=TASK_PRIORITIES,
    ).only("pk", "endpoint", "resource_id", "resource_kind",
           "params", "priority")
    checked = 0
    historical_season_promotions = 0
    historical_season_pending = 0
    for task in tasks.iterator(chunk_size=500):
        checked += 1
        params, endpoint = task.params, task.endpoint
        if not isinstance(params, dict):
            continue
        if endpoint == "/players":
            if (task.resource_kind != "player_season"
                    or _id(params.get("id")) != task.resource_id
                    or type(params.get("season")) is not int
                    or not 1900 <= params["season"] <= now.year):
                continue
            if params["season"] < now.year - 1:
                historical_season_pending += 1
        elif (task.resource_kind != "player"
              or _id(params.get("player")) != task.resource_id):
            continue
        priority = (
            HISTORICAL_SEASON_PRIORITY
            if endpoint == "/players" and params["season"] < now.year - 1
            else TASK_PRIORITIES[endpoint]
        )
        if task.priority > priority:
            grouped[priority].append(task.pk)
            if endpoint == "/players" and params["season"] < now.year - 1:
                historical_season_promotions += 1

    # Reuse already enqueued, source-native team/season /players pages for
    # teams in the imminent fixtures. One bulk response can enrich several
    # exact provider-native player IDs at once; it is preferable to one
    # HTTP request for each player/year.
    bulk_checked = bulk_promotable = bulk_missing_owner = 0
    bulk_repairs = defaultdict(list)
    if team_ids:
        wanted = [int(tid) for tid in team_ids] + sorted(team_ids)
        bulk = ProviderArchiveTask.objects.filter(
            provider=provider, status__in=("pending", "retry"),
            resource_kind="team_season", endpoint="/players",
            params__team__in=wanted,
        ).only("pk", "params", "resource_id", "request_hash", "priority")
        for task in bulk.iterator(chunk_size=500):
            bulk_checked += 1
            p = task.params
            if not isinstance(p, dict):
                continue
            native = _id(p.get("team"))
            year, page = p.get("season"), p.get("page", 1)
            if (native not in team_ids
                    or type(year) is not int
                    or not 1900 <= year <= now.year
                    or type(page) is not int or not 1 <= page <= 1000
                    or task.request_hash != task_key("/players", p)):
                continue
            if task.resource_id == native:
                if task.priority > BULK_TEAM_SEASON_PRIORITY:
                    grouped[BULK_TEAM_SEASON_PRIORITY].append(task.pk)
                    bulk_promotable += 1
            elif task.resource_id == "" and page >= 2:
                # Historic pagination bug: a page-2 child lost its owner.
                # Repair ONLY matching request params for a verified native
                # team in the imminent fixture set; no identity by name.
                bulk_repairs[native].append(task.pk)
                bulk_missing_owner += 1

    promotable = (sum(len(ids) for ids in grouped.values())
                  + sum(len(ids) for ids in bulk_repairs.values()))
    match_days_kyiv = Counter(
        row["match__start_timestamp"].astimezone(
            ZoneInfo("Europe/Kyiv")
        ).date().isoformat()
        for row in fixtures
    )
    report = dict(
        mode="PREVIEW",
        upcoming_matches=len(fixtures),
        retrospective_matches=sum(
            f["match__start_timestamp"] < now for f in fixtures
        ),
        match_days_kyiv=dict(sorted(match_days_kyiv.items())),
        legacy_lineup_player_ids=len(legacy_players),
        new_player_tasks_planned=len(new_player_tasks),
        new_player_task_cap=max_new_player_tasks,
        first_kickoff=(
            first_kickoff.isoformat() if first_kickoff else None
        ), native_teams=len(team_ids), squad_sources=squad_sources,
        verified_recent_rosters=len(active_rosters),
        missing_rosters=len(missing_rosters), player_ids=len(player_ids),
        player_tasks_checked=checked, promotable=promotable,
        bulk_team_season_checked=bulk_checked,
        bulk_team_season_promotable=bulk_promotable,
        bulk_page_owners_repairable=bulk_missing_owner,
        historical_seasons_pending=historical_season_pending,
        historical_seasons_promotable=historical_season_promotions,
        player_selection_at_cap=len(player_ids) >= max_players,
        teams_without_recent_squad=max(0, len(team_ids) - len(active_rosters)),
        promotion_cap=max_promotions,
        over_promotion_cap=promotable > max_promotions,
        new_squad_tasks_planned=len(new_squads),
        new_squad_tasks_deferred=squad_counts["deferred_by_cap"],
        existing_squad_done=squad_counts["done"],
        existing_squad_pending=(squad_counts["pending"] + squad_counts["retry"]),
        squad_tasks_invalid_owner=squad_counts["invalid_owner"],
        http=0, quota_debits=0,
    )
    return grouped, new_squads, bulk_repairs, new_player_tasks, report


def focus_upcoming_player_careers(*, apply=False, hours=24, past_hours=0,
                                  max_new_player_tasks=0, max_matches=1000,
                                  max_players=20000, max_new_squads=500,
                                  max_promotions=100000, now=None):
    for name, value, ceiling in (
        ("hours", hours, 96), ("past_hours", past_hours, 96),
        ("max_new_player_tasks", max_new_player_tasks, 1500),
        ("max_matches", max_matches, 1000),
        ("max_players", max_players, 30000),
        ("max_new_squads", max_new_squads, 500),
        ("max_promotions", max_promotions, 150000),
    ):
        minimum = 0 if name in (
            "max_new_squads", "past_hours", "max_new_player_tasks"
        ) else 1
        if type(value) is not int or not minimum <= value <= ceiling:
            raise ValueError(f"{name} must be {minimum}..{ceiling}")
    provider = Provider.objects.filter(slug="api_football").first()
    if provider is None:
        raise ValueError("API-Football provider not registered")
    now = now or timezone.now()

    # All operations including preview use one transaction. Apply updates
    # only to due-safe pending/retry requests. Neither done/blocked nor
    # not_before, receipt bytes or quota debits are ever modified.
    with transaction.atomic():
        grouped, new_squads, bulk_repairs, new_player_tasks, report = _plan(
            provider=provider, now=now, hours=hours,
            past_hours=past_hours, max_new_player_tasks=max_new_player_tasks,
            max_matches=max_matches, max_players=max_players,
            max_new_squads=max_new_squads,
            max_promotions=max_promotions,
        )
        if apply:
            if report["over_promotion_cap"]:
                raise ValueError(
                    f"Promotion safety cap exceeded: "
                    f"{report['promotable']}>{max_promotions}; "
                    "no changes applied"
                )
            promoted = 0
            for priority, ids in grouped.items():
                for start in range(0, len(ids), 300):
                    promoted += ProviderArchiveTask.objects.filter(
                        provider=provider, pk__in=ids[start:start+300],
                        status__in=("pending", "retry"),
                        priority__gt=priority,
                    ).update(priority=priority)
            repaired = 0
            for native, ids in bulk_repairs.items():
                for start in range(0, len(ids), 300):
                    repaired += ProviderArchiveTask.objects.filter(
                        provider=provider, pk__in=ids[start:start+300],
                        status__in=("pending", "retry"),
                        endpoint="/players", resource_kind="team_season",
                        resource_id="",
                    ).update(resource_id=native, priority=BULK_TEAM_SEASON_PRIORITY)
            created = 0
            for team_id in new_squads:
                created += enqueue(
                    provider, "/players/squads",
                    {"team": int(team_id)},
                    priority=SQUAD_PRIORITY,
                    kind="team", resource_id=team_id,
                )
            player_created = 0
            for pid, endpoint, params, priority in new_player_tasks:
                player_created += enqueue(
                    provider, endpoint, params, priority=priority,
                    kind="player", resource_id=pid,
                )
            report.update(player_tasks_created=player_created)
            report.update(mode="APPLY", promoted=promoted,
                          bulk_page_owners_repaired=repaired, created=created)
        else:
            report["db_writes"] = 0
    return report


class Command(BaseCommand):
    help = "Focus source-verified full careers of players in imminent fixtures, no HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument(
            "--as-of", default="",
            help="Timezone-aware ISO timestamp for historical READ-ONLY preview",
        )
        parser.add_argument("--hours", type=int, default=24)
        parser.add_argument("--past-hours", type=int, default=0)
        parser.add_argument("--max-new-player-tasks", type=int, default=0)
        parser.add_argument("--max-matches", type=int, default=1000)
        parser.add_argument("--max-players", type=int, default=20000)
        parser.add_argument("--max-new-squads", type=int, default=500)
        parser.add_argument("--max-promotions", type=int, default=100000)

    def handle(self, *args, **options):
        try:
            # BaseCommand adds verbosity, settings, skip_checks, etc.
            # Pass only our declared CLI arguments to the business function.
            as_of = options["as_of"]
            if as_of and options["apply"]:
                raise ValueError("--as-of is read-only; remove --apply")
            snapshot = None
            if as_of:
                try:
                    snapshot = datetime.fromisoformat(
                        as_of.replace("Z", "+00:00")
                    )
                except ValueError as exc:
                    raise ValueError("Invalid --as-of ISO date") from exc
                if snapshot.tzinfo is None:
                    raise ValueError("--as-of must include a timezone")
                if snapshot > timezone.now() + timedelta(days=2):
                    raise ValueError("--as-of cannot be far in the future")
            report = focus_upcoming_player_careers(
                apply=options["apply"],
                now=snapshot,
                hours=options["hours"],
                past_hours=options["past_hours"],
                max_new_player_tasks=options["max_new_player_tasks"],
                max_matches=options["max_matches"],
                max_players=options["max_players"],
                max_new_squads=options["max_new_squads"],
                max_promotions=options["max_promotions"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("FOCUSED UPCOMING PLAYER CAREERS: " +
                          json.dumps(report, sort_keys=True))
        self.stdout.write("PROVIDER_HTTP=0 QUOTA_DEBITS=0 VPS=UNTOUCHED")
