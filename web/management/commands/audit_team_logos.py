from __future__ import annotations

import json
from datetime import datetime, time as datetime_time, timedelta
from pathlib import Path

import httpx
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Case, Count, IntegerField, Prefetch, When
from django.utils import timezone

from football.models import ExternalTeamId, Match, Team
from web.services.logo_audit import (
    HTTP_FORBIDDEN,
    NetworkLimitReached,
    NetworkProbe,
    RATE_LIMITED,
    build_team_record,
    fetch_logo,
    load_jsonl_checkpoint,
    summarize,
)
from web.services.logo_registry import TEAM_LOGO_REGISTRY
from web.services.media import UNAVAILABLE_TEAM_LOGOS


SCOPES = ("all", "active", "public", "today", "fallback", "curated")
MAX_NETWORK_URLS = 100
MIN_REQUEST_INTERVAL = 1.0


def _day_bounds(day):
    start = timezone.make_aware(
        datetime.combine(day, datetime_time.min),
        timezone.get_current_timezone(),
    )
    return start, start + timedelta(days=1)


def _match_team_ids(*, start, end):
    matches = Match.objects.filter(
        start_timestamp__gte=start,
        start_timestamp__lt=end,
    )
    return set(
        matches.values_list("home_team_id", flat=True)
    ) | set(
        matches.values_list("away_team_id", flat=True)
    )


def _public_priority_team_ids(*, limit):
    """Return frequently displayed teams without materializing Match rows."""
    now = timezone.now()
    matches = Match.objects.filter(
        start_timestamp__gte=now - timedelta(days=90),
        start_timestamp__lt=now + timedelta(days=45),
    )
    counts = {}
    for field in ("home_team_id", "away_team_id"):
        for row in (
            matches.values(field)
            .annotate(display_count=Count("id"))
            .iterator(chunk_size=500)
        ):
            team_id = row[field]
            counts[team_id] = counts.get(team_id, 0) + row["display_count"]
    return [
        team_id
        for team_id, _count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:limit]
    ]


def scoped_team_ids(scope, *, limit=None):
    now = timezone.now()

    if scope == "active":
        return _match_team_ids(
            start=now - timedelta(days=90),
            end=now + timedelta(days=30),
        )

    if scope == "today":
        start, end = _day_bounds(timezone.localdate())
        return _match_team_ids(start=start, end=end)

    if scope == "public":
        if limit is None:
            raise CommandError("--scope public requires --limit")
        return _public_priority_team_ids(limit=limit)

    if scope == "curated":
        return set(TEAM_LOGO_REGISTRY)

    if scope == "fallback":
        api_rows = ExternalTeamId.objects.filter(
            provider="api_football"
        )
        api_team_ids = set(
            api_rows.values_list("team_id", flat=True)
        )
        unavailable_team_ids = set(
            api_rows
            .filter(external_id__in=UNAVAILABLE_TEAM_LOGOS)
            .values_list("team_id", flat=True)
        )
        no_api_team_ids = set(
            Team.objects
            .exclude(pk__in=api_team_ids)
            .values_list("id", flat=True)
        )
        return no_api_team_ids | unavailable_team_ids

    return None


def team_queryset(*, scope, team_ids=None, resume_from=None, limit=None):
    queryset = Team.objects.order_by("id").prefetch_related(
        Prefetch(
            "external_ids",
            queryset=ExternalTeamId.objects.order_by("provider", "id"),
            to_attr="_audit_external_ids",
        )
    )

    selected_ids = set(team_ids or ()) if team_ids is not None else None
    scope_ids = scoped_team_ids(scope, limit=limit)

    if scope_ids is not None:
        selected_ids = (
            scope_ids
            if selected_ids is None
            else selected_ids & scope_ids
        )

    if selected_ids is not None:
        queryset = queryset.filter(pk__in=selected_ids)

    if scope == "public" and scope_ids:
        priority = Case(
            *[
                When(pk=team_id, then=position)
                for position, team_id in enumerate(scope_ids)
            ],
            output_field=IntegerField(),
        )
        queryset = queryset.order_by(priority)

    if resume_from is not None:
        queryset = queryset.filter(pk__gte=resume_from)

    return queryset


class Command(BaseCommand):
    help = "Audit team-logo coverage without modifying canonical data."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--active-only", action="store_true")
        parser.add_argument("--limit", type=int)
        parser.add_argument("--resume-from", type=int)
        parser.add_argument("--request-interval", type=float, default=1.0)
        parser.add_argument("--output", default="logo-audit.jsonl")
        parser.add_argument("--no-network", action="store_true")
        parser.add_argument("--scope", choices=SCOPES, default="all")
        parser.add_argument(
            "--team-ids",
            help="Comma-separated canonical Team IDs for a bounded pilot.",
        )

    def handle(self, *args, **options):
        scope = "active" if options["active_only"] else options["scope"]
        limit = options["limit"]
        if limit is not None and limit < 1:
            raise CommandError("--limit must be positive")

        request_interval = options["request_interval"]
        if not options["no_network"] and request_interval < MIN_REQUEST_INTERVAL:
            raise CommandError(
                "Network audits require --request-interval >= 1.0 seconds"
            )

        team_ids = None
        if options.get("team_ids"):
            try:
                team_ids = {
                    int(value.strip())
                    for value in options["team_ids"].split(",")
                    if value.strip()
                }
            except ValueError as error:
                raise CommandError("--team-ids must contain integers") from error

        queryset = team_queryset(
            scope=scope,
            team_ids=team_ids,
            resume_from=options["resume_from"],
            limit=limit,
        )

        if options["dry_run"]:
            selected = queryset.count()
            if limit is not None:
                selected = min(selected, limit)
            self.stdout.write(
                json.dumps(
                    {
                        "dry_run": True,
                        "scope": scope,
                        "selected_teams": selected,
                        "network": not options["no_network"],
                        "request_interval": request_interval,
                        "output": options["output"],
                    },
                    sort_keys=True,
                )
            )
            return

        output_path = Path(options["output"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        completed, fresh_by_url = load_jsonl_checkpoint(output_path)
        records = []
        selected = 0
        skipped_checkpoint = 0
        stop_reason = None

        client = None
        if not options["no_network"]:
            client = httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(20.0),
                headers={
                    "Accept": "image/*",
                    "User-Agent": "MagicscoreLogoAuditor/1.0",
                },
            )

        probe = (
            NetworkProbe(
                lambda record: fetch_logo(client, record),
                request_interval=request_interval,
                max_requests=MAX_NETWORK_URLS,
                initial_cache=fresh_by_url,
            )
            if client is not None
            else None
        )

        try:
            with output_path.open("a", encoding="utf-8") as output:
                for team in queryset.iterator(chunk_size=500):
                    record = build_team_record(team)

                    if scope == "fallback" and not (
                        record.audit_status in {
                            "KNOWN_PLACEHOLDER",
                            "NO_SOURCE",
                            "WRONG_IDENTITY",
                        }
                    ):
                        continue

                    selected += 1
                    if limit is not None and selected > limit:
                        break

                    previous = completed.get(team.pk)
                    can_resume = bool(
                        previous
                        and previous.get("provider_team_id")
                        == record.provider_team_id
                        and previous.get("candidate_logo_url")
                        == record.candidate_logo_url
                        and (
                            options["no_network"]
                            or previous.get("audit_status") in {
                                "VERIFIED_VALID",
                                "NO_SOURCE",
                                "WRONG_IDENTITY",
                            }
                            or record.candidate_logo_url in fresh_by_url
                        )
                    )
                    if can_resume:
                        skipped_checkpoint += 1
                        records.append(previous)
                        continue

                    should_fetch = bool(
                        probe
                        and record.candidate_logo_url
                        and record.resolution_source != "verified_hosted"
                        and record.audit_status != "WRONG_IDENTITY"
                    )

                    if should_fetch:
                        try:
                            record = probe.inspect(record)
                        except NetworkLimitReached:
                            stop_reason = "MAX_NETWORK_URLS"
                            break

                    payload = record.to_dict()
                    output.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    output.flush()
                    records.append(payload)

                    if record.audit_status in {RATE_LIMITED, HTTP_FORBIDDEN}:
                        stop_reason = record.audit_status
                        break
        finally:
            if client is not None:
                client.close()

        report = {
            "scope": scope,
            "network": not options["no_network"],
            "network_requests": probe.request_count if probe else 0,
            "selected": selected,
            "written": len(records) - skipped_checkpoint,
            "skipped_checkpoint": skipped_checkpoint,
            "stop_reason": stop_reason,
            "output": str(output_path),
            "summary": summarize(records),
        }
        self.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True))
