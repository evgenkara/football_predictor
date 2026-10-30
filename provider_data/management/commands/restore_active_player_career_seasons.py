"""Offline reconstruction of missing player/season tasks from saved native career.

Only exact API-Football player IDs observed in near-match verified native
squads/fixtures. No provider HTTP, no invented measurements, no quota edits.
Existing completed/blocked requests are never reset.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.archive_plan import enqueue, task_key
from provider_data.management.commands.prioritize_active_player_careers import (
    find_active_players, _id,
)
from provider_data.models import Provider


def _source_seasons(obs, pid, *, current_year, max_year=2024):
    """Never read a career under a mismatching provider-native identity."""
    data = obs.data
    params = obs.receipt.params
    if (not isinstance(data, dict)
            or not isinstance(params, dict)
            or _id(data.get("player_id")) != pid
            or _id(params.get("player")) != pid
            or obs.external_id != pid):
        return set()
    teams = data.get("teams")
    if not isinstance(teams, list):
        return set()
    return {
        year
        for entry in teams[:100] if isinstance(entry, dict)
        for year in (entry.get("seasons") if isinstance(entry.get("seasons"), list) else [])
        if type(year) is int and 1900 <= year <= min(max_year, current_year)
    }


def _saved_raw_seasons(receipt, pid, year, *, max_year=2024):
    """Read immutable /players/teams or /players/seasons, verifying owner."""
    params = receipt.params
    task_params = receipt.task.params
    if (not isinstance(params, dict) or not isinstance(task_params, dict)
            or _id(params.get("player")) != pid
            or _id(task_params.get("player")) != pid
            or receipt.task.resource_id != pid):
        return None
    try:
        payload = receipt.json()
    except (ValueError, TypeError, OSError, EOFError):
        return None
    if not isinstance(payload, dict) or payload.get("errors"):
        return None
    echo = payload.get("parameters")
    if isinstance(echo, dict) and echo.get("player") is not None:
        if _id(echo["player"]) != pid:
            return None
    response = payload.get("response")
    if not isinstance(response, list):
        return None
    if receipt.endpoint == "/players/teams":
        if not all(isinstance(row, dict) for row in response):
            return None
        years = (
            candidate
            for row in response[:100]
            for candidate in (
                row.get("seasons")
                if isinstance(row.get("seasons"), list) else []
            )
        )
    elif receipt.endpoint == "/players/seasons":
        years = iter(response)
    else:
        return None
    return (
        {x for x in years if type(x) is int and 1900 <= x <= min(year, max_year)},
        payload,
    )


class Command(BaseCommand):
    help = (
        "Seed real pre-2025 /players?id&season tasks for active players "
        "from saved /players/teams, without any HTTP."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-players", type=int, default=2500)
        parser.add_argument("--max-tasks", type=int, default=30000)
        parser.add_argument(
            "--focus-matchdays", action="store_true",
            help=("Use exact source-native fixtures within +/-48h, prioritize "
                  "confirmed lineups ahead of club rosters, HTTP=0"),
        )
        parser.add_argument(
            "--complete-current-career", action="store_true",
            help=("Recover exact current/previous player season statistics and "
                  "season-scoped injuries from saved verified career history; "
                  "HTTP=0, no completed task reset"),
        )

    def handle(self, *args, **opts):
        maximum, cap = opts["max_players"], opts["max_tasks"]
        if not 1 <= maximum <= 5000 or not 1 <= cap <= 100000:
            raise CommandError("Unsafe bounded player/task limits")
        provider = Provider.objects.filter(slug="api_football").first()
        if provider is None:
            raise CommandError("API-Football provider not registered")

        now = timezone.now()
        complete_current = opts["complete_current_career"]
        focused = opts["focus_matchdays"]
        if focused and not complete_current:
            raise CommandError(
                "--focus-matchdays requires --complete-current-career"
            )
        matches, _, sources, active = find_active_players(
            provider, now=now, max_players=maximum,
            **({
                "horizon_hours": 48, "past_hours": 48,
                "balance_across_teams": True,
            } if focused else {}),
        )
        lineup_ids = []
        if focused:
            from provider_data.management.commands.focus_upcoming_player_careers import (
                _legacy_lineup_player_ids,
            )
            lineup_ids = _legacy_lineup_player_ids(
                matches, now=now, past_hours=48, hours=48,
            )
            # As with matchday priority, an XI player must not be evicted
            # merely because 5,000 wide club roster IDs were discovered first.
            active = set(dict.fromkeys(
                lineup_ids + sorted(active, key=int)
            ).keys())
            if len(active) > maximum:
                active = set(list(dict.fromkeys(
                    lineup_ids + sorted(active, key=int)
                ))[:maximum])
        if not active:
            self.stdout.write(
                f"PLAYER PRE2025: matches={len(matches)} squad_sources={sources} "
                "active=0 missing_history=0 missing_tasks=0 HTTP=0 DB_WRITES=0"
            )
            return

        # Highest observation ID wins for each verified player. Read only
        # already projected, immutable source observations and their receipts.
        latest = {}
        recent = {}
        qs = ProviderArchiveEntityObservation.objects.filter(
            provider=provider, entity_type="player_team_history",
            external_id__in=active, receipt__endpoint="/players/teams",
            receipt__http_status=200,
        ).select_related("receipt").order_by("-pk")
        for obs in qs.iterator(chunk_size=300):
            pid = obs.external_id
            if pid in latest:
                continue
            verified_years = _source_seasons(
                obs, pid, current_year=now.year,
                max_year=now.year if complete_current else 2024,
            )
            valid = {year for year in verified_years if year < 2025}
            # Discard mismatching observations, not valid genuinely empty
            # career histories. These remain eligible for later refresh.
            if (_id(obs.data.get("player_id")) == pid
                    if isinstance(obs.data, dict) else False):
                if (_id(obs.receipt.params.get("player")) == pid
                        if isinstance(obs.receipt.params, dict) else False):
                    latest[pid] = valid
                    if complete_current:
                        recent[pid] = {
                            year for year in verified_years
                            if year >= now.year - 1
                        }

        projected_players = set(latest)

        # Older archive revisions stored complete gzip receipts before the
        # searchable player_team_history projection existed. Recover from
        # these original bytes instead of issuing duplicate provider requests.
        raw_latest = {}
        raw_to_project = []
        raw_seen = 0
        candidate_receipts = ProviderArchiveReceipt.objects.filter(
            provider=provider, http_status=200, payload_json_valid=True,
            endpoint__in=("/players/teams", "/players/seasons"),
            task__resource_id__in=active,
        ).select_related("task").order_by("-pk")[:50000]
        for receipt in candidate_receipts.iterator(chunk_size=200):
            raw_seen += 1
            params = receipt.params
            pid = _id(params.get("player")) if isinstance(params, dict) else None
            if pid not in active:
                continue
            tag = (pid, receipt.endpoint)
            if tag in raw_latest:
                continue
            result = _saved_raw_seasons(
                receipt, pid, now.year,
                max_year=now.year if complete_current else 2024,
            )
            if result is None:
                continue
            years, payload = result
            raw_latest[tag] = {year for year in years if year < 2025}
            if receipt.endpoint == "/players/teams":
                raw_to_project.append((receipt, pid, payload["response"]))
            latest.setdefault(pid, set()).update(raw_latest[tag])
            if complete_current:
                recent.setdefault(pid, set()).update(
                    year for year in years if year >= now.year - 1
                )

        # We must not invent old seasons for players without source history.
        # Their existing lookup tasks need scheduling priority, not duplicate
        # tasks. A /players/seasons fallback can discover earlier years even
        # when /players/teams was previously empty.
        specs = []
        for pid in sorted(active, key=int):
            if (pid not in projected_players
                    and (pid, "/players/teams") not in raw_latest):
                specs.append(("/players/teams", {"player": int(pid)}, "player", pid,
                              25 if focused else 30))
            # A known club history can be only a partial career.
            # Require independent /players/seasons discovery in the explicit
            # focused full-career mode, preserving historical default behavior.
            if ((focused or pid not in latest)
                    and (pid, "/players/seasons") not in raw_latest):
                specs.append(("/players/seasons", {"player": int(pid)}, "player", pid,
                              26 if focused else 30))
            for season in sorted(latest.get(pid, ()), reverse=True):
                specs.append((
                    "/players", {"id": int(pid), "season": season},
                    "player_season", pid, 29 if focused else 38,
                ))
            if complete_current:
                for season in sorted(recent.get(pid, ()), reverse=True):
                    specs.append((
                        "/players", {"id": int(pid), "season": season},
                        "player_season", pid, 27 if focused else 31,
                    ))
                    specs.append((
                        "/injuries", {"player": int(pid), "season": season},
                        "player", pid, 34,
                    ))
            if len(specs) > cap:
                raise CommandError(
                    "Safety cap exceeded BEFORE changes; increase --max-tasks carefully"
                )

        if len(specs) > cap:
            raise CommandError("Safety cap exceeded; no queue changes applied")

        # Identify genuinely missing tasks in bounded SQL batches. Existing
        # done/blocked/running tasks are respected and never modified.
        keys = [task_key(endpoint, params) for endpoint, params, _, _, _ in specs]
        existing = set()
        for offset in range(0, len(keys), 500):
            existing.update(ProviderArchiveTask.objects.filter(
                provider=provider, request_hash__in=keys[offset:offset + 500],
            ).values_list("request_hash", flat=True))
        missing = [
            spec for spec, key in zip(specs, keys) if key not in existing
        ]

        # Promote only pending/retry native-ID requests. Completed and
        # blocked rows must never be reopened. Include previously queued old
        # /players season tasks even if membership RAW has not been indexed.
        pending = ProviderArchiveTask.objects.filter(
            provider=provider, status__in=("pending", "retry"),
            resource_id__in=active,
        ).filter(
            endpoint__in=(
                ("/players/teams", "/players/seasons", "/players", "/injuries")
                if complete_current else
                ("/players/teams", "/players/seasons", "/players")
            )
        ).only("pk", "params", "endpoint", "resource_kind",
               "resource_id", "priority")
        priorities = ({25: [], 26: [], 27: [], 29: [], 34: []}
                      if focused else {30: [], 38: []})
        if complete_current and not focused:
            priorities.update({31: [], 34: []})
        existing_due = 0
        for task in pending.iterator(chunk_size=500):
            existing_due += 1
            if existing_due > cap:
                raise CommandError("Active player backlog exceeds --max-tasks; no writes")
            params = task.params
            pid = task.resource_id
            if not isinstance(params, dict):
                continue
            if (task.resource_kind == "player"
                    and task.endpoint in ("/players/teams", "/players/seasons")
                    and _id(params.get("player")) == pid):
                target = (25 if task.endpoint == "/players/teams" else 26) if focused else 30
                if task.priority > target:
                    priorities[target].append(task.pk)
            elif (task.resource_kind == "player_season"
                  and task.endpoint == "/players"
                  and _id(params.get("id")) == pid
                  and type(params.get("season")) is int):
                season = params["season"]
                if (complete_current and season in recent.get(pid, ())
                        and task.priority > (27 if focused else 31)):
                    priorities[27 if focused else 31].append(task.pk)
                elif 1900 <= season < 2025 and task.priority > (29 if focused else 38):
                    priorities[29 if focused else 38].append(task.pk)
            elif (complete_current and task.resource_kind == "player"
                  and task.endpoint == "/injuries"
                  and _id(params.get("player")) == pid
                  and type(params.get("season")) is int
                  and params["season"] in recent.get(pid, ())
                  and task.priority > 34):
                priorities[34].append(task.pk)

        promoted_plan = sum(len(xs) for xs in priorities.values())
        seasons_count = sum(len(xs) for xs in latest.values())
        if not opts["apply"]:
            self.stdout.write(
                f"PLAYER PRE2025 DRY RUN: matches={len(matches)} "
                f"squad_sources={sources} active={len(active)} "
                f"saved_histories={len(latest)} "
                f"focused_lineup_players={len(lineup_ids)} "
                f"raw_receipts_scanned={raw_seen} "
                f"missing_history={len(active) - len(latest)} "
                f"verified_pre2025_seasons={seasons_count} "
                f"verified_recent_seasons={sum(map(len, recent.values()))} "
                f"missing_tasks={len(missing)} priority_promotable={promoted_plan} "
                "HTTP=0 DB_WRITES=0"
            )
            return

        projected = 0
        for receipt, pid, teams in raw_to_project:
            # Older local archive workers may not yet support the newer
            # projection code. Create the exact versioned native observation
            # directly, with its original immutable receipt as provenance.
            _, inserted = ProviderArchiveEntityObservation.objects.get_or_create(
                provider=provider, receipt=receipt,
                entity_type="player_team_history", external_id=pid,
                source_pointer="/response",
                defaults={
                    "observed_at": receipt.observed_at,
                    "data": {"player_id": int(pid), "teams": teams},
                },
            )
            projected += int(inserted)
        created = 0
        for endpoint, params, kind, pid, priority in missing:
            created += enqueue(
                provider, endpoint, params, priority=priority,
                kind=kind, resource_id=pid,
            )
        promoted = 0
        for priority, ids in priorities.items():
            for offset in range(0, len(ids), 500):
                promoted += ProviderArchiveTask.objects.filter(
                    pk__in=ids[offset:offset + 500], status__in=("pending", "retry"),
                    priority__gt=priority,
                ).update(priority=priority)
        self.stdout.write(self.style.SUCCESS(
            f"PLAYER PRE2025: active={len(active)} "
            f"saved_histories={len(latest)} "
            f"focused_lineup_players={len(lineup_ids)} "
            f"verified_pre2025_seasons={seasons_count} "
            f"verified_recent_seasons={sum(map(len, recent.values()))} "
            f"missing_tasks={len(missing)} created={created} "
            f"promoted={promoted} source_reprojected={projected} "
            "HTTP=0 QUOTA_DEBITS=0 CURSOR_RESET=0"
        ))
