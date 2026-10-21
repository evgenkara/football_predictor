"""Queue only missing historical corner/card statistics through existing budgeted archive.

One small bounded, offline queue update, never direct HTTP. Historical fixtures
must have exact native fixture and league IDs; completed labels stay UNKNOWN
until real source JSON proves them. The existing archive runner owns quota,
reserve, pacing, and producer-wide request scheduling.
"""
from collections import Counter, defaultdict
from datetime import date, timedelta
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from football.models import ExternalMatchId, ExternalTournamentId, Match
from predictions.services.pro_set_piece_counts import (
    HISTORY_DAYS, TARGETS, _valid_count,
)
from predictions.services.pro_set_piece_history import FINISHED, load_set_piece_rows
from provider_data.archive_models import ProviderArchiveTask
from provider_data.archive_plan import enqueue, task_key
from provider_data.models import Provider

# Exact provider IDs, never guesses from translated league/team names.
# Big Five divisions 1+2, plus Ukrainian Premier League.
PRIORITY_NATIVE_LEAGUES = (
    "39", "40", "140", "141", "78", "79",
    "135", "136", "61", "62", "333",
)
ARCHIVE_PRIORITY = 49  # after live, calendar and player priority; before generic fixture=50


def _positive_native(value):
    raw = str(value or "")
    return raw if raw.isdigit() and int(raw) > 0 else None


def planned_missing_stat_tasks(*, max_candidates=5000, max_tasks=25, now=None):
    """Returns task intents and coverage counts; no writes or HTTP."""
    if not 1 <= max_candidates <= 10000 or not 1 <= max_tasks <= 100:
        raise ValueError("bounded candidates/tasks required")
    now = now or timezone.now()
    league_map = dict(ExternalTournamentId.objects.filter(
        provider="api_football", external_id__in=PRIORITY_NATIVE_LEAGUES,
    ).values_list("tournament_id", "external_id"))
    if not league_map:
        return [], {"reason": "NO_VERIFIED_PRIORITY_LEAGUES", "cohort": 0}

    matches = list(Match.objects.filter(
        tournament_id__in=list(league_map),
        status__in=FINISHED,
        home_score__isnull=False, away_score__isnull=False,
        start_timestamp__gte=now - timedelta(days=HISTORY_DAYS),
        start_timestamp__lt=now - timedelta(hours=5),
    ).order_by("-start_timestamp", "-pk")
      .only("id", "tournament_id", "start_timestamp", "home_team_id",
            "away_team_id")[:max_candidates])

    if not matches:
        return [], {"reason": "NO_FINISHED_MATCHES", "cohort": 0}
    match_ids = [m.pk for m in matches]
    native_by_match = {
        mid: str(native) for mid, native in ExternalMatchId.objects.filter(
            match_id__in=match_ids, provider="api_football",
        ).values_list("match_id", "external_id")
    }
    covered, _ = load_set_piece_rows(
        matches, limit=len(matches),
    )
    by_id = {r["match_id"]: r for r in covered}
    missing = defaultdict(list)
    counters = Counter()
    for match in matches:
        canonical = _positive_native(native_by_match.get(match.pk))
        if not canonical:
            counters["no_native_fixture_id"] += 1
            continue
        row = by_id.get(match.pk) or {}
        missing_metrics = [
            metric for metric, (hf, af, _) in TARGETS.items()
            if not (_valid_count(row.get(hf), metric=metric)
                    and _valid_count(row.get(af), metric=metric))
        ]
        if not missing_metrics:
            counters["fully_covered"] += 1
            continue
        counters["missing_corner" if "corners" in missing_metrics else "corner_covered"] += 1
        counters["missing_yellow" if "yellow_cards" in missing_metrics else "yellow_covered"] += 1
        missing[match.tournament_id].append((match, canonical, tuple(missing_metrics)))

    # First classify the WHOLE missing cohort against the existing queue.
    # Otherwise the first 25 missing matches may all have already-completed
    # tasks, and each run would select the same 25 unproductive slots.
    hashes = {
        task_key("/fixtures/statistics", {"fixture": int(native)})
        for items in missing.values()
        for _, native, _ in items
    }
    existing_by_hash = {
        row["request_hash"]: row
        for row in ProviderArchiveTask.objects.filter(
            provider__slug="api_football",
            request_hash__in=hashes,
        ).values("request_hash", "status", "priority", "resource_kind",
                 "resource_id")
    }
    actionable = defaultdict(list)
    for league, items in missing.items():
        for match, native, metrics in items:
            key = task_key("/fixtures/statistics", {"fixture": int(native)})
            old = existing_by_hash.get(key)
            if old is None:
                action = "create"
            elif old["status"] not in ("pending", "retry"):
                counters["skipped_done_blocked_or_running"] += 1
                continue
            elif old["priority"] == ARCHIVE_PRIORITY:
                counters["already_prioritized"] += 1
                continue
            elif old["priority"] < ARCHIVE_PRIORITY:
                counters["higher_priority_already"] += 1
                continue
            elif (old["resource_kind"] != "fixture"
                  or old["resource_id"] != native):
                # CURRENT_ONLY exception is deliberately restricted to
                # exact canonical fixture tasks. Do not promote ill-typed
                # tasks that the archive runner would still filter out.
                counters["invalid_existing_task_identity"] += 1
                continue
            else:
                action = "promote"
            actionable[league].append((match, native, metrics, action))
    counters["actionable_candidates"] = sum(map(len, actionable.values()))

    # Deterministic round-robin across leagues to avoid consuming a whole
    # tranche on a single competition; newest first within each league.
    planned = []
    league_order = sorted(
        actionable, key=lambda league: (
            PRIORITY_NATIVE_LEAGUES.index(league_map[league]), league
        ),
    )
    index = 0
    while len(planned) < max_tasks and league_order:
        remain = []
        for league in league_order:
            group = actionable[league]
            if index < len(group):
                match, native, metrics, action = group[index]
                planned.append({
                    "match_id": match.pk, "native_fixture": native,
                    "league_native": league_map[league],
                    "missing": metrics, "action": action,
                    "kickoff": match.start_timestamp.date().isoformat(),
                })
                if len(planned) >= max_tasks:
                    break
            if index + 1 < len(group):
                remain.append(league)
        league_order = remain
        index += 1
    return planned, {"cohort": len(matches), **dict(counters)}


class Command(BaseCommand):
    help = "Prioritize <=100 targeted historical /fixtures/statistics tasks; no HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--max-candidates", type=int, default=5000)
        parser.add_argument("--max-tasks", type=int, default=25)
        parser.add_argument("--apply", action="store_true",
                            help="Queue tasks; never sends HTTP or consumes quota itself")

    def handle(self, *args, **opts):
        limit = opts["max_tasks"]
        cohort_limit = opts["max_candidates"]
        if not 1 <= cohort_limit <= 10000 or not 1 <= limit <= 100:
            raise CommandError("Bounded --max-candidates 1..10000, --max-tasks 1..100")

        provider = Provider.objects.filter(slug="api_football").first()
        if provider is None:
            raise CommandError("Existing API-Football provider registry required")

        planned, counts = planned_missing_stat_tasks(
            max_candidates=cohort_limit, max_tasks=limit,
        )
        outcome = Counter()
        outcome["planned"] = len(planned)
        with transaction.atomic():
            for plan in planned:
                native = int(plan["native_fixture"])
                params = {"fixture": native}
                key = task_key("/fixtures/statistics", params)
                existing = ProviderArchiveTask.objects.filter(
                    provider=provider, request_hash=key,
                ).first()
                if existing is not None:
                    if existing.status in ("pending", "retry"):
                        if opts["apply"] and existing.priority > ARCHIVE_PRIORITY:
                            existing.priority = ARCHIVE_PRIORITY
                            existing.save(update_fields=("priority", "updated_at"))
                            outcome["promoted"] += 1
                        else:
                            outcome["already_queued"] += 1
                    else:
                        outcome["already_done_blocked_or_running"] += 1
                    continue
                outcome["new_task_candidates"] += 1
                if opts["apply"]:
                    created = enqueue(
                        provider, "/fixtures/statistics", params,
                        priority=ARCHIVE_PRIORITY, kind="fixture",
                        resource_id=str(native),
                        source_since=date.fromisoformat(plan["kickoff"]),
                    )
                    outcome["created"] += created

        self.stdout.write(json.dumps({
            "mode": "QUEUE_ONLY" if opts["apply"] else "DRY_RUN",
            "selected": planned[:min(5, len(planned))],
            "coverage": counts, "tasks": dict(outcome),
            "provider_http": 0, "quota_debited": 0,
            "forecast_model_unchanged": True, "vps_unchanged": True,
        }, ensure_ascii=False, sort_keys=True))
