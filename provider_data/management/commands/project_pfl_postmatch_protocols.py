"""Offline official postmatch PFL RAW -> verified Match Center lineups.

No provider requests, no event classification by minute/icon guessing,
no canonical fixture mutations. The original print HTML stays immutable.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from football.models import RawMatchData
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.pfl_postmatch_protocol import (
    VERSION, match_lineup_response, verified_finished_link,
)

PUBLIC_NORMALIZER = "verified_multisource_match_center_v1"


def project(*, apply=False, limit=50, native_match_ids=None):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("PFL offline projection limit must be 1..100")
    if native_match_ids is not None:
        if (not isinstance(native_match_ids, (tuple, list))
                or not 1 <= len(native_match_ids) <= 2
                or len(native_match_ids) != len(set(native_match_ids))
                or any(not isinstance(native, str) or not native.isascii()
                       or not native.isdecimal() or native.startswith("0")
                       or len(native) > 12 for native in native_match_ids)):
            raise ValueError("Expected 1-2 unique numeric PFL native match IDs")
    since = timezone.now() - timedelta(days=45)
    candidates = ProviderRawSnapshot.objects.filter(
        provider__slug="pfl_official",
        endpoint__startswith="/game/print/",
        collector_version=VERSION,
        semantic_status="success",
        http_status=200,
        fetched_at__gte=since,
    )
    if native_match_ids is not None:
        candidates = candidates.filter(external_match_id__in=native_match_ids)
    records = candidates.select_related("provider").order_by(
        "-fetched_at", "-pk"
    )[:200]
    result = {"seen": 0, "verified": 0, "lineups_ready": 0,
              "saved": 0, "unchanged": 0, "blocked": 0, "http": 0}
    for snapshot in records:
        if result["seen"] >= limit:
            break
        result["seen"] += 1
        try:
            link = ProviderMatchLink.objects.select_related(
                "provider", "match", "match__home_team", "match__away_team",
            ).get(
                provider_id=snapshot.provider_id,
                external_match_id=snapshot.external_match_id,
            )
        except (ProviderMatchLink.DoesNotExist, ProviderMatchLink.MultipleObjectsReturned):
            result["blocked"] += 1
            continue
        if not verified_finished_link(link):
            result["blocked"] += 1
            continue
        result["verified"] += 1
        source = snapshot.payload if isinstance(snapshot.payload, dict) else {}
        html = source.get("html")
        try:
            rows = match_lineup_response(link, html)
        except (ValueError, TypeError):
            result["blocked"] += 1
            continue
        result["lineups_ready"] += 1
        if not apply:
            continue
        with transaction.atomic():
            match = link.match.__class__.objects.select_for_update().get(pk=link.match_id)
            link.match = match
            if not verified_finished_link(link):
                result["blocked"] += 1
                continue
            previous = RawMatchData.objects.filter(
                match=match, provider="pfl_official", data_type="lineups",
            ).first()
            old = (previous.data or {}).get("_source", {}) if previous and isinstance(previous.data, dict) else {}
            if previous and (
                old.get("snapshot_id") == snapshot.pk
                or str(old.get("snapshot_fetched_at") or "") >= snapshot.fetched_at.isoformat()
            ):
                result["unchanged"] += 1
                continue
            RawMatchData.objects.update_or_create(
                match=match, provider="pfl_official", data_type="lineups",
                defaults={"data": {
                    "response": rows,
                    "_source": {
                        "provider": "pfl_official",
                        "external_match_id": link.external_match_id,
                        "snapshot_id": snapshot.pk,
                        "snapshot_fetched_at": snapshot.fetched_at.isoformat(),
                        "normalizer": PUBLIC_NORMALIZER,
                        "source_normalizer": VERSION,
                        "proof": "two_corrob_teams_exact_match_print_score",
                    },
                }},
            )
            result["saved"] += 1
    # Same PFL M2 offline slot: promote independently verified official
    # timeline events after XI. Keeps the HTTP budget at zero and avoids
    # another scheduling lane or additional provider requests.
    from provider_data.management.commands.project_pfl_postmatch_events import project_events
    result["events"] = project_events(
        apply=apply, limit=limit, native_match_ids=native_match_ids,
    )
    return result


class Command(BaseCommand):
    help = "Project verified saved PFL postmatch XI/bench to Match Center; HTTP=0"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **opts):
        self.stdout.write(
            "PFL POSTMATCH OFFLINE: " + repr(project(
                apply=opts["apply"], limit=opts["limit"],
            ))
        )
