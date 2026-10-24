"""Promote saved official PFL index timeline to verified Match Center events.

HTTP=0. Never mutates provider-native RAW, canonical fixtures, or AI model data.
Source-confirmed change/yellow/normal-goal/penalty/red glyphs in v3.
Complete goal count must match independent print/fixture full-time score.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from football.models import RawMatchData
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.pfl_postmatch_events import (
    VERSION as EVENTS_VERSION, match_event_response,
)
from provider_data.services.pfl_postmatch_protocol import (
    VERSION as PRINT_VERSION, match_lineup_response, verified_finished_link,
)

PUBLIC_NORMALIZER = "verified_multisource_match_center_v1"


def project_events(*, apply=False, limit=50, native_match_ids=None):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("PFL event projection limit must be 1..100")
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
        endpoint__startswith="/game/index/",
        collector_version=PRINT_VERSION, semantic_status="success",
        http_status=200, fetched_at__gte=since,
    )
    if native_match_ids is not None:
        candidates = candidates.filter(external_match_id__in=native_match_ids)
    indices = candidates.select_related("provider").order_by(
        "-fetched_at", "-pk"
    )[:200]
    report = {
        "seen": 0, "verified": 0, "ready": 0, "saved": 0,
        "unchanged": 0, "blocked": 0, "http": 0,
    }
    for index in indices:
        if report["seen"] >= limit:
            break
        report["seen"] += 1
        try:
            link = ProviderMatchLink.objects.select_related(
                "provider", "match", "match__home_team", "match__away_team",
            ).get(
                provider_id=index.provider_id,
                external_match_id=index.external_match_id,
            )
        except (ProviderMatchLink.DoesNotExist, ProviderMatchLink.MultipleObjectsReturned):
            report["blocked"] += 1
            continue
        if not verified_finished_link(link):
            report["blocked"] += 1
            continue
        report["verified"] += 1
        printable = ProviderRawSnapshot.objects.filter(
            provider_id=index.provider_id,
            endpoint="/game/print/" + index.external_match_id,
            collector_version=PRINT_VERSION, semantic_status="success",
            http_status=200,
        ).order_by("-fetched_at", "-pk").first()
        if printable is None:
            report["blocked"] += 1
            continue
        try:
            print_data = printable.payload if isinstance(printable.payload, dict) else {}
            index_data = index.payload if isinstance(index.payload, dict) else {}
            xi = match_lineup_response(link, print_data.get("html"))
            rows = match_event_response(link, index_data.get("html"), xi)
        except (ValueError, TypeError, KeyError, IndexError):
            report["blocked"] += 1
            continue
        if not rows:
            report["blocked"] += 1
            continue
        report["ready"] += 1
        if not apply:
            continue
        with transaction.atomic():
            match = link.match.__class__.objects.select_for_update().get(pk=link.match_id)
            link.match = match
            if not verified_finished_link(link):
                report["blocked"] += 1
                continue
            previous = RawMatchData.objects.filter(
                match=match, provider="pfl_official", data_type="event",
            ).first()
            src = (
                (previous.data or {}).get("_source", {})
                if previous and isinstance(previous.data, dict) else {}
            )
            if previous and (
                src.get("snapshot_id") == index.pk
                or str(src.get("snapshot_fetched_at") or "") >= index.fetched_at.isoformat()
            ):
                report["unchanged"] += 1
                continue
            RawMatchData.objects.update_or_create(
                match=match, provider="pfl_official", data_type="event",
                defaults={"data": {
                    "response": rows,
                    "_source": {
                        "provider": "pfl_official",
                        "external_match_id": link.external_match_id,
                        "snapshot_id": index.pk,
                        "print_snapshot_id": printable.pk,
                        "snapshot_fetched_at": index.fetched_at.isoformat(),
                        "normalizer": PUBLIC_NORMALIZER,
                        "source_normalizer": EVENTS_VERSION,
                        "proof": "verified_fixture_print_xi_timeline_glyphs_team_rosters_and_full_time_score",
                    },
                }},
            )
            report["saved"] += 1
    return report


class Command(BaseCommand):
    help = "Zero-HTTP PFL official RAW timeline -> verified scored/0:0 events"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=50)
        parser.add_argument(
            "--native-match-ids",
            help="Exact 1-2 PFL native IDs; zero HTTP and existing identity gates",
        )

    def handle(self, *args, **options):
        native = options["native_match_ids"]
        self.stdout.write("PFL POSTMATCH EVENTS: " + repr(project_events(
            apply=options["apply"], limit=options["limit"],
            native_match_ids=native.split(",") if native is not None else None,
        )))
