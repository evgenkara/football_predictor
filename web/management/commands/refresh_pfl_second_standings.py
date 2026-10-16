"""Refresh two free PFL Second League tables, without enabling collectors.

Two fixed public GETs, strict 2026/27 identity + numeric validation, and
append-only ProviderRawSnapshot storage. Manual/on-schedule command only.
No API-Football quota, canonical writes or provider re-enablement.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from provider_data.models import Provider, ProviderRawSnapshot
from web.services.match_center import _UA_PFL_2026_NAMES, _UA_SECOND_2026_GROUP_NAMES

ROOT = "https://pfl.ua"
ENDPOINTS = {"A": "/standing-json-tv/2a", "B": "/standing-json-tv/2b"}
FIELDS = ("position", "matches", "wins", "draws", "losses",
          "goalsFor", "goalsAgainst", "goalDiff", "points")
MAX_BYTES = 300_000


def _exact_int(value, *, signed=False):
    if isinstance(value, bool):
        raise ValueError("boolean is not an integer")
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        value = int(value.strip())
    if type(value) is not int or (value < 0 and not signed):
        raise ValueError("invalid official integer")
    return value


def _validate_group(key, payload):
    if not isinstance(payload, list) or len(payload) != 9:
        raise CommandError(f"SECOND_{key}: expected exactly nine PFL teams")
    seen_ids, seen_names, positions = set(), set(), set()
    for item in payload:
        if not isinstance(item, dict):
            raise CommandError(f"SECOND_{key}: invalid row")
        name = " ".join(str(item.get("team") or "").casefold().split())
        canonical = _UA_PFL_2026_NAMES[key].get(name)
        native = str(item.get("teamId") or "").strip()
        if (
            not canonical or canonical in seen_names or not native.isdecimal()
            or int(native) <= 0 or native in seen_ids
        ):
            raise CommandError(f"SECOND_{key}: unknown or repeated identity")
        seen_names.add(canonical)
        seen_ids.add(native)
        try:
            numbers = {
                k: _exact_int(item.get(k), signed=(k == "goalDiff"))
                for k in FIELDS
            }
        except ValueError as exc:
            raise CommandError(f"SECOND_{key}: invalid stats for {canonical}") from exc
        if not 1 <= numbers["position"] <= 9 or numbers["position"] in positions:
            raise CommandError(f"SECOND_{key}: duplicated or invalid ranking")
        positions.add(numbers["position"])
        if numbers["matches"] != numbers["wins"] + numbers["draws"] + numbers["losses"]:
            raise CommandError(f"SECOND_{key}: invalid played/WDL")
        if numbers["goalDiff"] != numbers["goalsFor"] - numbers["goalsAgainst"]:
            raise CommandError(f"SECOND_{key}: invalid goal difference")
        if numbers["points"] > 3 * numbers["matches"]:
            raise CommandError(f"SECOND_{key}: impossible points")
        logo = str(item.get("logo") or "")
        if logo and logo != f"{ROOT}/upload/tv/2{key.lower()}/{native}.png":
            # A validated exception is allowed only on the display layer,
            # not used as a raw observation identity.
            if not logo.startswith("https://pfl.ua/"):
                raise CommandError(f"SECOND_{key}: unsafe logo URL")
    if seen_names != set(_UA_SECOND_2026_GROUP_NAMES[key]):
        raise CommandError(f"SECOND_{key}: official club membership changed")
    return seen_ids


def refresh(*, timeout=12):
    provider = Provider.objects.filter(slug="pfl_official").first()
    if provider is not None and provider.is_enabled:
        raise CommandError("PFL provider safety gate: must remain disabled")

    received = {}
    for key, endpoint in ENDPOINTS.items():
        request = urllib.request.Request(
            ROOT + endpoint,
            headers={
                "Accept": "application/json",
                "User-Agent": "Magicscore-PFL-Standings/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("JSON exceeds fixed 300 KB limit")
            payload = json.loads(raw)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise CommandError(f"SECOND_{key}: GET/JSON failed: {exc}") from exc
        ids = _validate_group(key, payload)
        received[key] = (endpoint, payload, raw, ids)

    if received["A"][3] & received["B"][3]:
        raise CommandError("PFL native team ID present in both groups")

    now = timezone.now()
    inserted, retained = [], []
    with transaction.atomic():
        if provider is None:
            provider = Provider.objects.create(
                slug="pfl_official", name="PFL Ukraine Official",
                source_kind="official", base_url=ROOT, is_enabled=False,
            )
        else:
            provider = Provider.objects.select_for_update().get(pk=provider.pk)
            if provider.is_enabled:
                raise CommandError("PFL provider re-enabled while fetching")
        for key, (endpoint, payload, raw, _) in received.items():
            digest = hashlib.sha256(raw).hexdigest()
            latest = (
                ProviderRawSnapshot.objects.filter(
                    provider=provider, capability="standings",
                    endpoint=endpoint, semantic_status="success",
                ).order_by("-fetched_at", "-pk").first()
            )
            if (
                latest is not None
                and latest.content_sha256 == digest
                and latest.fetched_at >= now - timedelta(hours=6)
            ):
                retained.append(key)
                continue
            snap = ProviderRawSnapshot.objects.create(
                provider=provider,
                capability="standings",
                endpoint=endpoint,
                request_key="official:pfl:2" + key.lower(),
                fetched_at=now,
                semantic_status="success",
                http_status=200,
                payload=payload,
                content_sha256=digest,
                payload_size_bytes=len(raw),
                collector_version="pfl_second_standings_v1",
            )
            inserted.append((key, snap.pk))
    return {
        "status": "OK", "http": 2,
        "validated_groups": ["A", "B"], "validated_teams": 18,
        "new_snapshots": inserted, "recent_unchanged": retained,
    }


class Command(BaseCommand):
    help = "Fetch ONLY 2 free official PFL A/B standings with strict 9+9 identity checks"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--timeout", type=int, default=12)

    def handle(self, *args, **options):
        if not options["apply"]:
            self.stdout.write("DRY RUN: no HTTP / no database changes. Pass --apply to fetch 2 PFL JSONs.")
            return
        timeout = options["timeout"]
        if not 1 <= timeout <= 30:
            raise CommandError("Timeout must be between 1 and 30 seconds")
        self.stdout.write("PFL OFFICIAL SECOND: " + repr(refresh(timeout=timeout)))
