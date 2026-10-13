"""Offline, identity-verified projection from saved BSD squad snapshots.

Never calls provider HTTP. Never promotes an unverified BSD team link.
Incomplete (<11) or ambiguous squad payloads stay RAW, not a fake club roster.
Only moves the per-team saved timestamp forward.
"""
from __future__ import annotations

from collections import Counter
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from football.models import Team
from provider_data.models import ProviderRawSnapshot
from provider_data.management.commands.collect_bsd_auxiliary import (
    _verified_team, squad_from_response,
)
from provider_data.services.bsd_team_identity_bridge import recover_saved_squad_identities

VERSION = "bsd_roster_product_bridge_v1"


def project_saved_rosters(*, apply=False, limit=100):
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    qs = (ProviderRawSnapshot.objects.filter(
        provider__slug="bsd_football", semantic_status="success",
        collector_version="bsd_auxiliary_roster_form_v1",
    ).filter(
        Q(request_key__startswith="bsd:aux:squad:") |
        Q(request_key__startswith="bsd:aux:players:")
    ).select_related("provider").order_by("-fetched_at", "-pk")[:limit])
    summary = Counter()
    identity = recover_saved_squad_identities(apply=apply,max_snapshots=limit)
    for key, value in identity.items():
        summary["identity." + key] = value
    for snapshot in qs:
        native_id = str(snapshot.external_team_id or "")
        canonical_id = _verified_team(snapshot.provider, native_id) if native_id else None
        if canonical_id is None:
            summary["unverified"] += 1
            continue
        normalized = squad_from_response(
            snapshot.payload, team_external_id=native_id,
            captured_at=snapshot.fetched_at,
        )
        if not normalized:
            summary["incomplete"] += 1
            continue
        team = Team.objects.get(pk=canonical_id)
        old = (team.raw_data or {}).get("bsd_current_squad") or {}
        if old.get("captured_at") and old["captured_at"] >= normalized["captured_at"]:
            summary["already_current"] += 1
            continue
        summary["ready"] += 1
        if not apply:
            continue
        with transaction.atomic():
            team = Team.objects.select_for_update().get(pk=canonical_id)
            raw = dict(team.raw_data or {})
            prior = raw.get("bsd_current_squad") or {}
            if prior.get("captured_at") and prior["captured_at"] >= normalized["captured_at"]:
                summary["concurrently_updated"] += 1
                continue
            raw["bsd_current_squad"] = normalized
            team.raw_data = raw
            team.save(update_fields=["raw_data"])
            summary["saved"] += 1
            summary["players"] += len(normalized["players"])
    summary["http"] = 0
    return dict(summary)


class Command(BaseCommand):
    help = "Project already saved verified BSD club rosters to Team Center; zero HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **opts):
        result = project_saved_rosters(apply=opts["apply"], limit=opts["limit"])
        self.stdout.write("BSD ROSTER BRIDGE: " + repr(result))
