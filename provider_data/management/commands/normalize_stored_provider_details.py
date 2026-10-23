"""Bounded offline RAW -> typed facts -> verified Match Center projections.

Consumes only already archived GOAL and J.League SFMS02 responses.
Reuses existing provider-specific, field-tested normalizers. Does not call
external HTTP, change immutable RAW, alter canonical scores, or promote
unverified provider links. Safe for scheduled incremental execution.
"""
from __future__ import annotations

from collections import Counter
from io import StringIO

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from provider_data.management.commands.normalize_goal_api_details import (
    Command as GoalNormalizer,
)
from provider_data.models import (
    ProviderMatchLink,
    ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation,
    ProviderRawSnapshot,
    ProviderSnapshotProcessing,
)

VERSION = "stored_provider_details_v1"
MAX_PER_CYCLE = 80
KINDS = ("team_match_stats", "lineups")


def candidates(slug, limit, *, newest_first=True):
    """SQL-select actionable RAW before applying the Python row limit."""
    if not 0 <= limit <= MAX_PER_CYCLE:
        raise ValueError("Invalid per-provider limit")
    if limit == 0:
        return []
    safe = ProviderMatchLink.objects.filter(
        provider_id=OuterRef("provider_id"),
        external_match_id=OuterRef("external_match_id"),
        is_safe=True,
        source_kickoff__isnull=False,
    )
    qs = (
        ProviderRawSnapshot.objects
        .filter(provider__slug=slug, semantic_status="success")
        .exclude(external_match_id="")
        .annotate(safe_match=Exists(safe))
        .filter(safe_match=True)
        .filter(
            Q(processing__isnull=True)
            | Q(processing__metadata__offline_queue_error_version__isnull=True)
            | ~Q(processing__metadata__offline_queue_error_version=VERSION)
        )
    )
    if slug == "goal_api":
        qs = qs.filter(capability__in=KINDS).filter(
            Q(capability="team_match_stats",
              normalized_match_statistics__isnull=True)
            | Q(capability="lineups", normalized_lineup__isnull=True)
        )
    elif slug == "jleague_official":
        qs = qs.filter(
            collector_version__in=(
                "jleague_sfms02_backfill_v1",
                "jleague_sfms02_recent_v1",
            ),
        ).filter(
            Q(normalized_match_statistics__isnull=True)
            | Q(normalized_lineup__isnull=True)
        )
    else:
        raise ValueError("Unsupported offline normalizer")
    qs = qs.select_related("provider")
    if newest_first:
        qs = qs.order_by("-fetched_at", "-pk")
    else:
        qs = qs.order_by("fetched_at", "pk")
    return list(qs[:limit])


def exact_safe_link(snapshot):
    """Never normalize ambiguous native IDs onto a guessed canonical match."""
    links = list(
        ProviderMatchLink.objects.filter(
            provider_id=snapshot.provider_id,
            external_match_id=snapshot.external_match_id,
            is_safe=True,
            source_kickoff__isnull=False,
        ).select_related("match")[:2]
    )
    if len(links) != 1:
        return None
    link = links[0]
    if (
        not link.match.start_timestamp
        or abs((link.source_kickoff - link.match.start_timestamp).total_seconds()) > 300
    ):
        return None
    return link


def record_failure(snapshot, exc):
    """Versioned skip of malformed RAW; new normalizer versions can retry."""
    progress, _ = ProviderSnapshotProcessing.objects.get_or_create(
        snapshot=snapshot
    )
    progress.normalization_status = "error"
    progress.attempts += 1
    progress.error = str(exc)[:600]
    progress.last_attempt_at = timezone.now()
    progress.metadata = {
        **(progress.metadata or {}),
        "offline_queue_error_version": VERSION,
    }
    progress.save()


class Command(BaseCommand):
    help = (
        "Offline, incremental GOAL/J.League normalization and verified "
        "Match Center projection. Zero provider HTTP."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=40)
        parser.add_argument("--no-project", action="store_true")
        parser.add_argument(
            "--provider", choices=("goal_api", "jleague_official"),
            help="M2: select one independently scheduled offline provider lane",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= MAX_PER_CYCLE:
            raise CommandError("limit must be 1..80")

        if options.get("provider") is not None:
            slug = options["provider"]
            planned = [(slug, snap) for snap in candidates(slug, limit)]
        else:
            # Existing mixed scheduled job retains its fair GOAL/J.League split.
            goal_limit = (limit + 1) // 2
            jleague_limit = limit - goal_limit
            planned = [
                ("goal_api", snap)
                for snap in candidates("goal_api", goal_limit)
            ] + [
                ("jleague_official", snap)
                for snap in candidates("jleague_official", jleague_limit)
            ]
            spare = limit - len(planned)
            if spare:
                first = {snap.pk for slug, snap in planned if slug == "goal_api"}
                second = {snap.pk for slug, snap in planned if slug == "jleague_official"}
                for slug, seen in (("goal_api", first), ("jleague_official", second)):
                    if not spare:
                        break
                    for snap in candidates(slug, min(limit, spare + len(seen))):
                        if snap.pk not in seen:
                            planned.append((slug, snap))
                            spare -= 1
                            if not spare:
                                break

        output = Counter()
        output["selected"] = len(planned)
        goal = GoalNormalizer()
        for slug, snapshot in planned:
            link = exact_safe_link(snapshot)
            if link is None:
                output["ambiguous_identity"] += 1
                if options["apply"]:
                    record_failure(snapshot, "Ambiguous native ID or kickoff")
                continue
            if not options["apply"]:
                output[f"{slug}.ready"] += 1
                continue
            try:
                if slug == "goal_api":
                    normalized = Counter()
                    if snapshot.capability == "team_match_stats":
                        goal.normalize_stats(
                            snapshot.provider, link, snapshot, normalized,
                            dry_run=False, force=False,
                        )
                    else:
                        goal.normalize_lineup(
                            snapshot.provider, link, snapshot, normalized,
                            dry_run=False, force=False,
                        )
                    output["goal_api.saved"] += 1
                    output.update({
                        "goal_api." + key: value
                        for key, value in normalized.items()
                    })
                else:
                    # Existing official HTML parser performs schema quality
                    # checks before atomic writes; do not loosen those gates.
                    call_command(
                        "normalize_jleague_data_details",
                        snapshot_ids=[snapshot.pk],
                        apply=True,
                        stdout=StringIO(),
                    )
                    output["jleague_official.saved"] += 1
            except Exception as exc:
                output[f"{slug}.failed"] += 1
                record_failure(snapshot, exc)

        if options["apply"] and not options["no_project"]:
            from provider_data.services.multisource_match_center import (
                project_multisource_details,
            )
            # Existing projection verifies is_safe AND is_verified and
            # refreshes only bounded match windows; no provider HTTP.
            materialized = project_multisource_details(
                limit=300, apply=True,
            )
            for key, count in materialized.items():
                if key.endswith(".updated"):
                    output["project." + key] = count

        self.stdout.write(
            "OFFLINE PROVIDER NORMALIZE: mode=%s HTTP=0 %s" % (
                "APPLY" if options["apply"] else "PREVIEW",
                dict(sorted(output.items())),
            )
        )
