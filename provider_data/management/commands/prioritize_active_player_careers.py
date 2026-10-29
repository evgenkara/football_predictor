"""Prioritize existing API-Football career tasks for players in upcoming matches.

Source-only: recent saved squads and near-match API-Football-native fixtures
from immutable RAW, plus verified canonical fixture links when available.
No HTTP, new archive tasks, quota edits, name-identity joins or due-date edits.
"""
from datetime import datetime, timedelta, timezone as utc

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt, ProviderArchiveTask,
)
from provider_data.archive_projection import fixture_player_cards
from provider_data.models import Provider, ProviderMatchLink

CAREER_ENDPOINTS = (
    "/players", "/players/teams", "/players/seasons",
    "/players/profiles", "/transfers", "/sidelined", "/trophies",
    "/injuries",
)
PENDING = ("pending", "retry")


def _id(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return str(int(value))
    return None


def _target_priority(task, player_ids, year):
    """Never infer identity solely from an unverified resource_id."""
    if task.resource_id not in player_ids:
        return None
    params = task.params
    if not isinstance(params, dict):
        return None
    if task.resource_kind == "player_season" and task.endpoint == "/players":
        if _id(params.get("id")) != task.resource_id:
            return None
        season = params.get("season")
        if type(season) is not int or not 1900 <= season <= year:
            return None
        return 31 if season >= year - 1 else 38
    if task.resource_kind != "player" or task.endpoint not in CAREER_ENDPOINTS:
        return None
    if task.endpoint == "/players":
        return None  # Only exact season-scoped tasks, never league-wide pages.
    if _id(params.get("player")) != task.resource_id:
        return None
    if task.endpoint == "/injuries":
        # Provider requires season with a player lookup. Never promote
        # malformed/unscoped requests or old retrospective years into
        # today's active-player queue.
        if (type(params.get("season")) is not int
                or params["season"] not in (year - 1, year)):
            return None
    return 30 if task.endpoint in ("/players/teams", "/players/seasons") else 34


def _fixture_priority(kickoff, now):
    """Upcoming first by earliest kickoff; then nearest recently finished."""
    return (0, (kickoff - now).total_seconds()) if kickoff >= now else (
        1, (now - kickoff).total_seconds()
    )


def _recent_raw_fixture_rows(provider, *, now, max_links, scan_limit=8000,
                             horizon_hours=None, past_hours=0):
    """Exact API-Football fixture IDs for imminent squads, HTTP=0.

    Date-scoped, successful /fixtures receipts are a better source than the
    newest N *arbitrary* archived match observations: hundreds of historical
    observations can push all of today's matches beyond that recent slice.
    Work directly from their already-normalized observations. No canonical
    alias inference and no RAW re-fetch.
    """
    rows, seen = [], set()
    oldest = now - timedelta(days=30)
    first_kickoff = (now - timedelta(hours=past_hours)
                     if horizon_hours is not None else now - timedelta(days=2))
    last_kickoff = (
        now + timedelta(hours=horizon_hours) if horizon_hours is not None
        else now + timedelta(days=14)
    )

    def accept(obs):
        data = obs.data
        fixture = data.get("fixture") if isinstance(data, dict) else None
        teams = data.get("teams") if isinstance(data, dict) else None
        if not isinstance(fixture, dict) or not isinstance(teams, dict):
            return
        fid = _id(fixture.get("id"))
        home, away = teams.get("home"), teams.get("away")
        hid = _id(home.get("id")) if isinstance(home, dict) else None
        aid = _id(away.get("id")) if isinstance(away, dict) else None
        if (fid is None or fid != obs.external_id or fid in seen
                or not hid or not aid or hid == aid):
            return
        stamp = fixture.get("date")
        if not isinstance(stamp, str):
            return
        try:
            kickoff = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return
        if kickoff.tzinfo is None:
            return
        kickoff = kickoff.astimezone(utc.utc)
        if not first_kickoff <= kickoff <= last_kickoff:
            return
        seen.add(fid)
        rows.append({
            "external_match_id": fid,
            "external_home_team_id": hid,
            "external_away_team_id": aid,
            "match__start_timestamp": kickoff,
        })

    # One latest successful date-scoped receipt per UTC day (no old status
    # assumption: queue may already be pending for its next scheduled refresh).
    # Read today first so an index containing millions of old archive rows
    # cannot starve the actual upcoming games. Maximum 15 * 2,500 source rows.
    utc_day = now.astimezone(utc.utc).date()
    scoped_receipts = set()
    covered_days = set()
    # The day-scoped source archive must cover the previous matchdays too.
    if horizon_hours is None:
        offsets = range(15)
    else:
        before = (past_hours + 23) // 24
        offsets = (list(range(0, (horizon_hours + 23) // 24 + 2))
                   + list(range(-1, -before - 2, -1)))
    for offset in offsets:
        day = (utc_day + timedelta(days=offset)).isoformat()
        receipt_id = (ProviderArchiveReceipt.objects.filter(
            provider=provider, task__provider=provider,
            task__endpoint="/fixtures",
            endpoint="/fixtures", params__date=day,
            task__params__date=day, http_status=200,
            payload_json_valid=True,
            observed_at__gte=oldest, observed_at__lte=now,
        ).order_by("-observed_at", "-pk")
         .values_list("pk", flat=True).first())
        if receipt_id is None:
            continue
        scoped_receipts.add(receipt_id)
        covered_days.add(day)
        observations = (
            ProviderArchiveEntityObservation.objects.filter(
                provider=provider, entity_type="match", receipt_id=receipt_id,
                observed_at__gte=oldest, observed_at__lte=now,
            ).only("external_id", "data").order_by("pk")[:2500]
        )
        for obs in observations.iterator(chunk_size=500):
            accept(obs)

    # Preserve independently recorded fixture-headtohead and other archived
    # observations for dates not yet present as successful day receipts.
    # Only use this coarse recency scan as fallback, never as the sole source.
    if len(rows) < max_links:
        fallback = (
            ProviderArchiveEntityObservation.objects.filter(
                provider=provider, entity_type="match",
                receipt__endpoint__in=("/fixtures", "/fixtures/headtohead"),
                receipt__http_status__gte=200,
                receipt__http_status__lt=300,
                observed_at__gte=oldest, observed_at__lte=now,
            ).exclude(receipt_id__in=scoped_receipts)
             .exclude(
                 receipt__endpoint="/fixtures",
                 receipt__params__date__in=covered_days,
                 receipt__task__endpoint="/fixtures",
             )
             .only("external_id", "data")
             .order_by("-observed_at", "-pk")[:scan_limit]
        )
        for obs in fallback.iterator(chunk_size=500):
            accept(obs)

    ordered = sorted(
        rows, key=lambda row: (
            _fixture_priority(row["match__start_timestamp"], now),
            int(row["external_match_id"]),
        ),
    )
    if past_hours:
        # IMPORTANT: cap each source before merging with canonical links.
        # Without this reservation, 1,000 future RAW fixtures consume the
        # full raw budget and yesterday's 29 Oct matches never reach focus.
        upcoming_budget = max_links - max(1, max_links // 4)
        future = [r for r in ordered if r["match__start_timestamp"] >= now]
        recent = [r for r in ordered if r["match__start_timestamp"] < now]
        return (future[:upcoming_budget]
                + recent[:max_links - min(upcoming_budget, len(future))])
    return ordered[:max_links]

def find_active_players(provider, *, now, max_links=600, max_squads=500,
                        max_players=2500, horizon_hours=None,
                        balance_across_teams=False, past_hours=0):
    """Near-match exact native team IDs -> real recent squad/player IDs.

    horizon_hours restricts to genuinely upcoming fixtures only; default
    preserves the existing past-2d/future-14d career-priority behavior.
    """
    if horizon_hours is not None and (
        type(horizon_hours) is not int or not 1 <= horizon_hours <= 96
    ):
        raise ValueError("horizon_hours must be an integer in 1..96")
    if (type(past_hours) is not int or not 0 <= past_hours <= 96
            or (horizon_hours is None and past_hours)):
        raise ValueError("past_hours must be 0..96 with a finite horizon_hours")
    start = (now - timedelta(hours=past_hours)
             if horizon_hours is not None else now - timedelta(days=2))
    end = (now + timedelta(hours=horizon_hours)
           if horizon_hours is not None else now + timedelta(days=14))
    # Bounded two-bucket canonical selection. A large backlog of recently
    # FINISHED matches must not fill the 600-row cap before future kickoffs.
    verified = ProviderMatchLink.objects.filter(
        provider=provider, is_safe=True, is_verified=True,
        match__start_timestamp__gte=start,
        match__start_timestamp__lte=end,
    )
    fields = (
        "external_match_id", "external_home_team_id",
        "external_away_team_id", "match__start_timestamp",
    )
    upcoming = list(verified.filter(
        match__start_timestamp__gte=now,
    ).order_by("match__start_timestamp", "pk").values(*fields)[:max_links])
    space = max_links - len(upcoming)
    past = (list(verified.filter(
        match__start_timestamp__lt=now,
    ).order_by("-match__start_timestamp", "pk").values(*fields)[:space])
            if space and (horizon_hours is None or past_hours) else [])

    # RAW-only fixtures are independent evidence. Merge *before* applying
    # the shared cap; otherwise all 600 canonical links can starve RAW-only
    # upcoming games. Native fixture IDs are never fuzzy-matched.
    combined = {}
    for row in upcoming + past + _recent_raw_fixture_rows(
        provider, now=now, max_links=max_links,
        horizon_hours=horizon_hours, past_hours=past_hours,
    ):
        native = _id(row["external_match_id"])
        if native:
            combined.setdefault(native, row)  # Prefer independently linked.
    ordered = sorted(
        combined.values(), key=lambda row: (
            _fixture_priority(row["match__start_timestamp"], now),
            int(row["external_match_id"]),
        ),
    )
    if past_hours:
        # Reserve 25% of the bounded matchday focus for recently played
        # fixtures: a busy future calendar must never starve past lineups.
        upcoming_budget = max_links - max(1, max_links // 4)
        future = [r for r in ordered if r["match__start_timestamp"] >= now]
        recent = [r for r in ordered if r["match__start_timestamp"] < now]
        link_rows = (future[:upcoming_budget]
                     + recent[:max_links - min(upcoming_budget, len(future))])
    else:
        link_rows = ordered[:max_links]

    team_ids, recent_fixtures, team_priority = set(), set(), {}
    for row in link_rows:
        priority = _fixture_priority(row["match__start_timestamp"], now)
        for field in ("external_home_team_id", "external_away_team_id"):
            native = _id(row[field])
            if native:
                team_ids.add(native)
                team_priority[native] = min(
                    priority, team_priority.get(native, priority),
                )
        if row["match__start_timestamp"] >= now - timedelta(days=2):
            native_fixture = _id(row["external_match_id"])
            if native_fixture:
                recent_fixtures.add(native_fixture)

    player_ids = set()
    sources = 0
    if team_ids:
        squads = ProviderArchiveEntityObservation.objects.filter(
            provider=provider, entity_type="team_squad",
            external_id__in=team_ids,
            receipt__endpoint="/players/squads",
            receipt__http_status__gte=200,
            receipt__http_status__lt=300,
            observed_at__gte=now - timedelta(days=90),
        ).order_by("-observed_at", "-pk")[:max_squads]
        latest_squads = {}
        for obs in squads:
            if obs.external_id in latest_squads:
                continue
            data = obs.data
            team = data.get("team") if isinstance(data, dict) else None
            if (not isinstance(team, dict)
                    or _id(team.get("id")) != obs.external_id):
                continue
            latest_squads[obs.external_id] = obs

        # Preserve entire source-native squads. With a bounded near-match
        # sprint, distribute player slots across ALL verified upcoming clubs
        # before giving another slot to the earliest club. Without this, the
        # first ~100 squads use all 2,500 slots and evening Serie A teams
        # can receive no priority at all despite having saved RAW.
        ordered_squads = sorted(
            latest_squads.values(),
            key=lambda row: (team_priority[row.external_id], int(row.external_id)),
        )
        if balance_across_teams:
            rosters = []
            for obs in ordered_squads:
                sources += 1
                people = obs.data.get("players")
                if not isinstance(people, list):
                    continue
                valid = [
                    pid for person in people
                    if isinstance(person, dict)
                    for pid in [_id(person.get("id"))]
                    if pid and isinstance(person.get("name"), str)
                    and person["name"].strip()
                ]
                if valid:
                    rosters.append(valid)
            for slot in range(max(map(len, rosters), default=0)):
                for roster in rosters:
                    if slot >= len(roster):
                        continue
                    player_ids.add(roster[slot])
                    if len(player_ids) >= max_players:
                        return link_rows, team_ids, sources, player_ids
        else:
            for obs in ordered_squads:
                sources += 1
                people = obs.data.get("players")
                if not isinstance(people, list):
                    continue
                for person in people:
                    if not isinstance(person, dict):
                        continue
                    pid = _id(person.get("id"))
                    if (pid and isinstance(person.get("name"), str)
                            and person["name"].strip()):
                        player_ids.add(pid)
                        if len(player_ids) >= max_players:
                            return link_rows, team_ids, sources, player_ids

    # Recent verified match details may cover club players whose squad index
    # has not yet arrived. fixture_player_cards checks the recorded native IDs.
    if recent_fixtures:
        details = ProviderArchiveEntityObservation.objects.filter(
            provider=provider,
            entity_type__in=("match_lineups", "match_players"),
            external_id__in=recent_fixtures,
            observed_at__gte=now - timedelta(days=2),
            receipt__http_status__gte=200,
            receipt__http_status__lt=300,
        ).select_related("receipt", "provider").order_by("-observed_at", "-pk")[:max_squads]
        for obs in details:
            if (not isinstance(obs.data, dict)
                    or _id(obs.data.get("fixture_id")) != obs.external_id):
                continue
            for pid, _, _ in fixture_player_cards(obs.receipt, obs.data):
                player_ids.add(pid)
                if len(player_ids) >= max_players:
                    return link_rows, team_ids, sources, player_ids
    return link_rows, team_ids, sources, player_ids


class Command(BaseCommand):
    help = "Prioritize near-match players' already queued careers; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-players", type=int, default=2500)
        parser.add_argument("--max-tasks", type=int, default=30000)

    def handle(self, *args, **opts):
        maximum = opts["max_players"]
        max_tasks = opts["max_tasks"]
        if not 1 <= maximum <= 5000 or not 1 <= max_tasks <= 100000:
            raise CommandError("Unsafe priority limits")
        provider = Provider.objects.filter(slug="api_football").first()
        if provider is None:
            raise CommandError("API-Football provider not registered")

        now = timezone.now()
        matches, teams, sources, players = find_active_players(
            provider, now=now, max_players=maximum,
        )
        if not players:
            self.stdout.write(
                f"ACTIVE PLAYER CAREERS: matches={len(matches)} "
                f"native_teams={len(teams)} squad_sources={sources} "
                "players=0 promoted=0 HTTP=0"
            )
            return

        tasks = ProviderArchiveTask.objects.filter(
            provider=provider, status__in=PENDING,
            resource_id__in=players,
            resource_kind__in=("player", "player_season"),
            endpoint__in=CAREER_ENDPOINTS,
        ).only("id", "params", "resource_id", "resource_kind",
               "endpoint", "priority")
        changes = {30: [], 31: [], 34: [], 38: []}
        scanned = 0
        for task in tasks.iterator(chunk_size=500):
            scanned += 1
            if scanned > max_tasks:
                raise CommandError(
                    f"Safety cap {max_tasks} reached; no queue changes applied"
                )
            target = _target_priority(task, players, now.year)
            if target is not None and task.priority > target:
                changes[target].append(task.pk)

        if not opts["apply"]:
            self.stdout.write(
                f"ACTIVE PLAYER CAREERS DRY RUN: matches={len(matches)} "
                f"native_teams={len(teams)} squad_sources={sources} "
                f"players={len(players)} queued={scanned} "
                f"promotable={sum(map(len, changes.values()))} "
                "HTTP=0 DB_WRITES=0"
            )
            return

        updated = 0
        # Existing queue entries only: leave running/done/blocked records,
        # all deadlines and every legacy provider quota guard untouched.
        for priority, ids in changes.items():
            for offset in range(0, len(ids), 500):
                updated += ProviderArchiveTask.objects.filter(
                    pk__in=ids[offset:offset + 500],
                    status__in=PENDING, priority__gt=priority,
                ).update(priority=priority)

        self.stdout.write(self.style.SUCCESS(
            f"ACTIVE PLAYER CAREERS: matches={len(matches)} "
            f"native_teams={len(teams)} squad_sources={sources} "
            f"players={len(players)} queued={scanned} "
            f"promoted={updated} HTTP=0 NEW_TASKS=0"
        ))
