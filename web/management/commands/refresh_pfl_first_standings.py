"""Official 2026/27 Ukrainian First League standings, saved locally on VPS.

One authorized public PFL JSON GET; no API-Football quota, no fuzzy identity.
No API calls on ordinary browser page loads; never replace last valid data
with partial or corrupted provider replies.
"""
from __future__ import annotations

import hashlib
import json
import urllib.request
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from provider_data.models import Provider, ProviderRawSnapshot
from web.management.commands.refresh_pfl_second_standings import _exact_int

ROOT = "https://pfl.ua"
ENDPOINT = "/standing-json-tv/1"
NUM_TEAMS = 16
FIELDS = ("position", "matches", "wins", "draws", "losses",
          "goalsFor", "goalsAgainst", "goalDiff", "points")
MAX_BYTES = 300_000


def _validate(payload):
    if not isinstance(payload, list) or len(payload) != NUM_TEAMS:
        raise CommandError("FIRST: expected 16 official teams")
    ids, names, ranks = set(), set(), set()
    for item in payload:
        if not isinstance(item, dict):
            raise CommandError("FIRST: invalid team row")
        native = str(item.get("teamId") or "").strip()
        name = " ".join(str(item.get("team") or "").strip().casefold().split())
        if (not native.isdecimal() or int(native) <= 0
                or native in ids or not name or name in names
                or len(name) > 160):
            raise CommandError("FIRST: missing or duplicated source identity")
        ids.add(native)
        names.add(name)
        try:
            values = {
                k: _exact_int(item.get(k), signed=(k == "goalDiff"))
                for k in FIELDS
            }
        except ValueError as exc:
            raise CommandError("FIRST: invalid numeric statistics") from exc
        position = values["position"]
        if not 1 <= position <= NUM_TEAMS or position in ranks:
            raise CommandError("FIRST: duplicate or invalid position")
        ranks.add(position)
        if (values["matches"] != values["wins"] + values["draws"] + values["losses"]
                or values["goalDiff"] != values["goalsFor"] - values["goalsAgainst"]
                or values["points"] > 3 * values["wins"] + values["draws"]):
            raise CommandError("FIRST: inconsistent official statistics")
    if ranks != set(range(1, NUM_TEAMS + 1)):
        raise CommandError("FIRST: incomplete ranking")
    return ids


def refresh(*, timeout=12):
    provider = Provider.objects.filter(slug="pfl_official").first()
    if provider is not None and provider.is_enabled:
        raise CommandError("PFL source consent gate: must remain disabled")
    request = urllib.request.Request(
        ROOT + ENDPOINT,
        headers={"Accept": "application/json",
                 "User-Agent": "Magicscore-PFL-Standings/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("PFL First League JSON exceeds 300 KB")
        payload = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise CommandError(f"FIRST: fetch/JSON failed: {exc}") from exc
    _validate(payload)
    digest = hashlib.sha256(raw).hexdigest()
    now = timezone.now()
    with transaction.atomic():
        if provider is None:
            provider = Provider.objects.create(
                slug="pfl_official", name="PFL Ukraine Official",
                source_kind="official", base_url=ROOT, is_enabled=False,
            )
        else:
            provider = Provider.objects.select_for_update().get(pk=provider.pk)
            if provider.is_enabled:
                raise CommandError("PFL source re-enabled during fetch")
        previous = (
            ProviderRawSnapshot.objects.filter(
                provider=provider, capability="standings", endpoint=ENDPOINT,
                semantic_status="success",
            ).order_by("-fetched_at", "-pk").first()
        )
        if (previous is not None and previous.content_sha256 == digest
                and previous.fetched_at >= now - timedelta(hours=6)):
            return {"status": "UNCHANGED", "http": 1,
                    "snapshot": previous.pk, "validated_teams": NUM_TEAMS}
        saved = ProviderRawSnapshot.objects.create(
            provider=provider, capability="standings", endpoint=ENDPOINT,
            request_key="official:pfl:1", fetched_at=now,
            semantic_status="success", http_status=200, payload=payload,
            content_sha256=digest, payload_size_bytes=len(raw),
            collector_version="pfl_first_standings_v1",
        )
    return {"status": "SAVED", "http": 1, "snapshot": saved.pk,
            "validated_teams": NUM_TEAMS}


class Command(BaseCommand):
    help = "Fetch and validate official 2026/27 PFL First League standings."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--timeout", type=int, default=12)

    def handle(self, *args, **options):
        if not options["apply"]:
            self.stdout.write("DRY RUN: HTTP=0; pass --apply to fetch official PFL First.")
            return
        timeout = options["timeout"]
        if not 1 <= timeout <= 30:
            raise CommandError("Timeout must be between 1 and 30 seconds")
        self.stdout.write("PFL OFFICIAL FIRST: " + repr(refresh(timeout=timeout)))
