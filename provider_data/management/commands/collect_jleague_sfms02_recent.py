"""One already-discovered official SFMS02 match card, immutable RAW capture.

No ID guessing and no implicit canonical link. The existing offline match
resolver and normalizer may consume this snapshot only after safe resolution.
"""
from __future__ import annotations

from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.models import (
    Provider, ProviderFetchRun, ProviderRawSnapshot, ProviderSnapshotCapability,
)
from provider_data.management.commands.collect_jleague_sfms02_backfill import (
    BASE_URL, COLLECTOR_VERSION, SCHEMA_VERSION, USER_AGENT,
    detail_semantics, safe_headers, store_raw_html,
)

RECENT_COLLECTOR = "jleague_sfms02_recent_v1"
MAX_BYTES = 1_800_000


def capture(card_id, year, *, fetch=None):
    if not card_id.isdigit() or not 1 <= int(card_id) <= 999999999:
        raise CommandError("SFMS02 card ID must be a known positive integer")
    if not 2026 <= year <= 2030:
        raise CommandError("Recent SFMS02 season must be 2026..2030")
    provider = Provider.objects.filter(slug="jleague_official", is_enabled=True).first()
    if provider is None:
        return {"status": "PROVIDER_DISABLED", "http": 0}
    prior = ProviderRawSnapshot.objects.filter(
        provider=provider, request_key=f"data_detail:{card_id}",
        semantic_status="success"
    ).order_by("-fetched_at").first()
    if prior:
        return {"status": "RAW_ALREADY_SAVED", "http": 0, "snapshot_id": prior.id}
    url = f"{BASE_URL}?match_card_id={card_id}"
    get = fetch or urlopen
    try:
        with get(Request(
            url, headers={"User-Agent": USER_AGENT,
                          "Accept": "text/html",
                          "Accept-Language": "ja"},
        ), timeout=20) as response:
            status_code = int(response.status)
            headers = safe_headers(response.headers)
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        return {"status": f"HTTP_{exc.code}", "http": 1}
    except (URLError, TimeoutError, OSError):
        return {"status": "NETWORK_ERROR", "http": 1}
    if len(raw) > MAX_BYTES:
        return {"status": "BODY_TOO_LARGE", "http": 1}
    if status_code != 200:
        return {"status": f"HTTP_{status_code}", "http": 1}
    semantic, strong, signals = detail_semantics(raw)
    if not strong or semantic != "success":
        return {"status": "NOT_OFFICIAL_POSTMATCH_CARD", "http": 1}
    payload_ref, digest = store_raw_html(raw=raw, year=year, card_id=card_id)
    now = timezone.now()
    run = ProviderFetchRun.objects.create(
        provider=provider, capability="team_match_stats",
        scope_key=f"jleague_sfms02_recent:{card_id}",
        scope={"match_card_id":card_id, "year": year},
        started_at=now, finished_at=now, request_count=1, success_count=1,
        status="success",
    )
    snapshot = ProviderRawSnapshot.objects.create(
        provider=provider, fetch_run=run,
        capability="team_match_stats", phase="postmatch",
        endpoint=url, request_key=f"data_detail:{card_id}",
        request_params={"match_card_id":card_id},
        external_match_id=f"data:match_card:{card_id}",
        http_status=200, semantic_status="success",
        payload={
            "surface":"SFMS02", "match_card_id":card_id,
            "structurally_valid": True,
            "structural_signals":signals,
            "identity_status":"UNRESOLVED",
        },
        payload_ref=payload_ref, payload_size_bytes=len(raw),
        content_sha256=digest, response_headers=headers,
        collector_version=RECENT_COLLECTOR,
        schema_version=SCHEMA_VERSION,
        metadata={"surface":"SFMS02","official_source":True,
                  "canonical_updates":0,"model_eligible":False},
    )
    ProviderSnapshotCapability.objects.create(
        snapshot=snapshot, capability="team_match_stats",
        semantic_status="success", item_count=3,
        quality_score=0.5,
        metadata={"native_metrics":["shots","corners","free_kicks"],
                  "identity_status":"UNRESOLVED"},
    )
    ProviderSnapshotCapability.objects.create(
        snapshot=snapshot, capability="lineups",
        semantic_status="success",
        item_count=0, quality_score=0.5,
        metadata={"native_players_pending_normalization":True},
    )
    return {"status":"RAW_SAVED", "http":1, "snapshot_id":snapshot.id,
            "bytes":len(raw)}


class Command(BaseCommand):
    help = "Safely capture one officially discovered SFMS02 card, without guessing identity"

    def add_arguments(self, parser):
        parser.add_argument("--card-id", required=True)
        parser.add_argument("--year", type=int, required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        card_id = str(options["card_id"])
        year = options["year"]
        if not options["apply"]:
            self.stdout.write(f"JLEAGUE SFMS02: PREVIEW card={card_id} HTTP=0")
            return
        result = capture(card_id, year)
        self.stdout.write(f"JLEAGUE SFMS02: card={card_id} {result}")
        if result["status"] not in ("RAW_SAVED", "RAW_ALREADY_SAVED"):
            raise CommandError("SFMS02 collection did not yield a verified full RAW card: "
                               + result["status"])
