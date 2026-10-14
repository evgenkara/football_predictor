"""Publish official PFL 1 / 2A / 2B club logos from SAVED standings RAW.

No network, provider enabling, fuzzy matching, model writes or migrations.
Resolve PFL team ID via independently corroborated canonical fixture links.
"""
from __future__ import annotations

import re
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from football.models import Team
from provider_data.models import Provider, ProviderEntityLink, ProviderRawSnapshot
from provider_data.management.commands.collect_pfl_team_rosters import corroborated_team
from web.services.media import (
    PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS,
    official_pfl_logo_source,
)

GROUPS = ("1", "2a", "2b")
LOGO_RE = re.compile(
    r"^https://pfl\.ua/upload/tv/(1|2a|2b)/([1-9][0-9]*)\.png$"
)
MAX_SOURCE_AGE_DAYS = 21


def _validated_rows(provider, now):
    """Reject stale/duplicate/conflicting club IDs before any writes."""
    native = {}
    for group in GROUPS:
        path = "/standing-json-tv/" + group
        snap = ProviderRawSnapshot.objects.filter(
            provider=provider, endpoint=path,
            semantic_status="success",
            fetched_at__gte=now - timedelta(days=MAX_SOURCE_AGE_DAYS),
        ).order_by("-fetched_at", "-pk").first()
        if snap is None or not isinstance(snap.payload, list):
            continue
        rows = snap.payload
        if not 5 <= len(rows) <= 30:
            continue
        unique = set()
        valid = []
        for row in rows:
            if not isinstance(row, dict):
                valid = []
                break
            team_id = str(row.get("teamId") or "")
            logo = str(row.get("logo") or "").strip()
            match = LOGO_RE.fullmatch(logo)
            if (not match or match.group(1) != group
                    or match.group(2) != team_id or team_id in unique):
                valid = []
                break
            unique.add(team_id)
            valid.append((team_id, logo))
        for team_id, logo in valid:
            # A duplicated native ID in another competition is quarantined.
            if team_id in native:
                native[team_id] = None
            else:
                # Only PFL ID=1577 uses a verified crest from its
                # official club page; it still must appear in the current
                # 2B standings and pass exact canonical fixture identity.
                selected = PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS.get(
                    (group, team_id), logo
                )
                native[team_id] = {
                    "url": selected,
                    "group": group,
                    "captured_at": snap.fetched_at.isoformat(),
                    "source": official_pfl_logo_source(
                        group, team_id, selected
                    ),
                }
    return {k: v for k, v in native.items() if v is not None}


def project(*, apply=False):
    provider = Provider.objects.filter(slug="pfl_official").first()
    if provider is None or provider.is_enabled:
        return {"status": "PFL_STAGING_GATE", "http": 0}
    now = timezone.now()
    rows = _validated_rows(provider, now)
    ctype = ContentType.objects.get_for_model(Team)
    links = ProviderEntityLink.objects.filter(
        provider=provider,
        entity_type="team",
        canonical_content_type=ctype,
        decision="accepted",
        external_id__in=rows,
    ).order_by("external_id")

    candidates = []
    used_teams = set()
    for link in links:
        if not corroborated_team(provider, link):
            continue
        if link.canonical_object_id in used_teams:
            continue
        used_teams.add(link.canonical_object_id)
        candidates.append((link.canonical_object_id, link.external_id,
                           rows[link.external_id]))
    outcome = {"status": "PREVIEW" if not apply else "APPLIED",
               "http": 0, "source_logos": len(rows),
               "matched": len(candidates), "updated": 0,
               "unchanged": 0}
    if not apply:
        return outcome
    for team_id, native_id, info in candidates:
        with transaction.atomic():
            team = Team.objects.select_for_update().filter(pk=team_id).first()
            if not team:
                continue
            raw = dict(team.raw_data or {})
            previous = raw.get("pfl_official_logo") or {}
            if not isinstance(previous, dict):
                previous = {}
            if previous.get("captured_at", "") > info["captured_at"]:
                outcome["unchanged"] += 1
                continue
            logo = {
                "provider": "pfl_official",
                "team_external_id": native_id,
                "url": info["url"],
                "group": info["group"],
                "captured_at": info["captured_at"],
                "identity_verified": True,
                "source": info["source"],
            }
            if previous == logo:
                outcome["unchanged"] += 1
                continue
            raw["pfl_official_logo"] = logo
            team.raw_data = raw
            team.save(update_fields=["raw_data"])
            outcome["updated"] += 1
    return outcome


class Command(BaseCommand):
    help = "Fill official PFL team logos from saved standings JSON (HTTP=0)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        self.stdout.write("PFL TEAM LOGOS: " + repr(project(apply=options["apply"])))
