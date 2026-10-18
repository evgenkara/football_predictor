"""Offline reconstruction of missing player/season tasks from saved native career.

Only exact API-Football player IDs observed in near-match verified native
squads/fixtures. No provider HTTP, no invented measurements, no quota edits.
Existing completed/blocked requests are never reset.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveTask,
)
from provider_data.archive_plan import enqueue, task_key
from provider_data.management.commands.prioritize_active_player_careers import (
    find_active_players, _id,
)
from provider_data.models import Provider


def _source_seasons(obs, pid, *, current_year):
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
        if type(year) is int and 1900 <= year < 2025 and year <= current_year
    }


class Command(BaseCommand):
    help = (
        "Seed real pre-2025 /players?id&season tasks for active players "
        "from saved /players/teams, without any HTTP."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-players", type=int, default=2500)
        parser.add_argument("--max-tasks", type=int, default=30000)

    def handle(self, *args, **opts):
        maximum, cap = opts["max_players"], opts["max_tasks"]
        if not 1 <= maximum <= 5000 or not 1 <= cap <= 100000:
            raise CommandError("Unsafe bounded player/task limits")
        provider = Provider.objects.filter(slug="api_football").first()
        if provider is None:
            raise CommandError("API-Football provider not registered")

        now = timezone.now()
        matches, _, sources, active = find_active_players(
            provider, now=now, max_players=maximum,
        )
        if not active:
            self.stdout.write(
                f"PLAYER PRE2025: matches={len(matches)} squad_sources={sources} "
                "active=0 missing_history=0 missing_tasks=0 HTTP=0 DB_WRITES=0"
            )
            return

        # Highest observation ID wins for each verified player. Read only
        # already projected, immutable source observations and their receipts.
        latest = {}
        qs = ProviderArchiveEntityObservation.objects.filter(
            provider=provider, entity_type="player_team_history",
            external_id__in=active, receipt__endpoint="/players/teams",
            receipt__http_status=200,
        ).select_related("receipt").order_by("-pk")
        for obs in qs.iterator(chunk_size=300):
            pid = obs.external_id
            if pid in latest:
                continue
            valid = _source_seasons(obs, pid, current_year=now.year)
            # Discard mismatching observations, not valid genuinely empty
            # career histories. These remain eligible for later refresh.
            if (_id(obs.data.get("player_id")) == pid
                    if isinstance(obs.data, dict) else False):
                if (_id(obs.receipt.params.get("player")) == pid
                        if isinstance(obs.receipt.params, dict) else False):
                    latest[pid] = valid

        specs = []
        for pid in sorted(active, key=int):
            if pid not in latest:
                specs.append(("/players/teams", {"player": int(pid)}, "player", pid, 30))
                continue
            for season in sorted(latest[pid], reverse=True):
                specs.append((
                    "/players", {"id": int(pid), "season": season},
                    "player_season", pid, 38,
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

        if not opts["apply"]:
            self.stdout.write(
                f"PLAYER PRE2025 DRY RUN: matches={len(matches)} "
                f"squad_sources={sources} active={len(active)} "
                f"saved_histories={len(latest)} "
                f"missing_history={len(active) - len(latest)} "
                f"verified_pre2025_seasons={len(specs) - len(active) + len(latest)} "
                f"missing_tasks={len(missing)} HTTP=0 DB_WRITES=0"
            )
            return

        created = 0
        for endpoint, params, kind, pid, priority in missing:
            created += enqueue(
                provider, endpoint, params, priority=priority,
                kind=kind, resource_id=pid,
            )
        self.stdout.write(self.style.SUCCESS(
            f"PLAYER PRE2025: active={len(active)} "
            f"saved_histories={len(latest)} "
            f"missing_tasks={len(missing)} created={created} "
            "HTTP=0 QUOTA_DEBITS=0 CURSOR_RESET=0"
        ))
