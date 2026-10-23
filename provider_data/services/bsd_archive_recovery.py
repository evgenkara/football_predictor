"""M1: strictly verified BSD archive receipts -> existing typed observations.

Reads only saved, immutable gzip receipts. No external HTTP, new identity,
fixture writes, model-feature promotion, or replay of predicted lineups.
This bridge is intentionally limited to known canonical fixtures.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import zlib
from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from provider_data.archive_models import ProviderArchiveReceipt
from provider_data.management.commands.normalize_bsd_football_details import (
    persist_snapshot,
)
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot
from provider_data.normalizers.bsd_football import normalize_lineups, normalize_stats

MAX_BODY_BYTES = 2_000_000
MAX_RECEIPTS_PER_KIND = 3


def _read_receipt(receipt):
    """Bound decompression and check actual bytes against the saved SHA."""
    if not receipt.payload_json_valid or receipt.raw_body_size > MAX_BODY_BYTES:
        return None
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(bytes(receipt.raw_body_gzip))) as stream:
            raw = stream.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            return None
        if len(raw) != receipt.raw_body_size:
            return None
        if hashlib.sha256(raw).hexdigest() != receipt.raw_sha256:
            return None
        payload = json.loads(raw)
    except (OSError, UnicodeError, ValueError, EOFError, zlib.error):
        return None
    return payload if isinstance(payload, dict) else None


def _useful(payload, kind):
    if kind == "team_match_stats":
        parsed = normalize_stats(payload)
        # Match Center expects at least two unambiguous home/away pairs.
        return parsed["available_pair_count"] >= 2
    parsed = normalize_lineups(payload)
    return (
        parsed["metadata"].get("lineup_status") == "confirmed"
        and parsed["metadata"].get("beta") is not True
        and 7 <= parsed["home_starter_count"] <= 11
        and 7 <= parsed["away_starter_count"] <= 11
        and all(p["player_name"].strip() for p in parsed["players"] if p["starter"])
        and len([p for p in parsed["players"] if p["starter"]])
        == parsed["home_starter_count"] + parsed["away_starter_count"]
    )


def recover_saved_bsd_match_details(*, apply=False, limit=250, after_link_id=0, now=None):
    """Recover saved BSD details for proven finished canonical matches.

    Only already-verified links are scanned; each exact indexed native
    endpoint is probed without sweeping millions of archive receipts.
    `after_link_id` gives an explicit, stable bounded restart point.
    """
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("limit must be 1..500")
    if type(after_link_id) is not int or after_link_id < 0:
        raise ValueError("after_link_id must be a nonnegative integer")
    now = now or timezone.now()
    summary = Counter()
    links = ProviderMatchLink.objects.filter(
        provider__slug="bsd_football", provider__is_enabled=True,
        is_safe=True, is_verified=True,
        match__status="finished", pk__gt=after_link_id,
        source_kickoff__isnull=False,
        match__start_timestamp__isnull=False,
        match__start_timestamp__lte=now,
    ).select_related(
        "provider", "match",
    ).order_by("pk")[:limit]

    for link in links:
        summary["verified_links_scanned"] += 1
        summary["next_after_link_id"] = link.pk
        if (not link.external_match_id.isdecimal()
                or abs((link.source_kickoff - link.match.start_timestamp).total_seconds()) > 300):
            summary["identity_or_kickoff_blocked"] += 1
            continue
        # A live or premature snapshot must not masquerade as final results.
        observed_after = link.match.start_timestamp + timedelta(minutes=105)
        native_id = link.external_match_id
        for kind, suffix in (
            ("team_match_stats", "stats"),
            ("lineups", "lineups"),
        ):
            endpoint = f"/events/{native_id}/{suffix}/"
            receipts = ProviderArchiveReceipt.objects.filter(
                provider_id=link.provider_id, endpoint=endpoint,
                http_status__gte=200, http_status__lt=300,
                payload_json_valid=True,
                observed_at__gte=observed_after,
                observed_at__lte=now,
            ).order_by("-observed_at", "-pk")[:MAX_RECEIPTS_PER_KIND]
            found = False
            for receipt in receipts:
                found = True
                request_key = f"bsd:archive:receipt:{receipt.pk}"
                if ProviderRawSnapshot.objects.filter(
                    provider_id=link.provider_id, request_key=request_key,
                ).exists():
                    summary["already_recovered"] += 1
                    break
                payload = _read_receipt(receipt)
                if payload is None:
                    summary["invalid_saved_bytes"] += 1
                    continue
                if not _useful(payload, kind):
                    summary["unsupported_or_empty"] += 1
                    continue
                summary[kind + ".ready"] += 1
                if not apply:
                    break
                with transaction.atomic():
                    # Serialize competing offline workers on this precise
                    # verified identity; never auto-promote an unsafe link.
                    current = ProviderMatchLink.objects.select_for_update().get(pk=link.pk)
                    if (not current.is_safe or not current.is_verified
                            or current.match_id != link.match_id
                            or current.external_match_id != native_id
                            or current.match.status != "finished"
                            or current.source_kickoff is None
                            or abs((current.source_kickoff
                                    - current.match.start_timestamp).total_seconds()) > 300):
                        summary["identity_race_blocked"] += 1
                        break
                    if ProviderRawSnapshot.objects.filter(
                        provider_id=link.provider_id, request_key=request_key,
                    ).exists():
                        summary["already_recovered"] += 1
                        break
                    snapshot = ProviderRawSnapshot.objects.create(
                        provider_id=link.provider_id,
                        capability=kind,
                        endpoint=endpoint,
                        request_key=request_key,
                        external_match_id=native_id,
                        fetched_at=receipt.observed_at,
                        semantic_status="success",
                        http_status=receipt.http_status,
                        payload=payload,
                        content_sha256=receipt.raw_sha256,
                        payload_size_bytes=receipt.raw_body_size,
                        collector_version="bsd_archive_offline_replay_v1",
                        metadata={
                            "source_archive_receipt_id": receipt.pk,
                            "source_observed_at": receipt.observed_at.isoformat(),
                            "origin": "saved_archive_not_new_http",
                        },
                    )
                    result = persist_snapshot(snapshot, current)
                    if result not in ("STATS_SAVED", "LINEUPS_SAVED"):
                        raise RuntimeError("Unexpected BSD archive normalization: " + result)
                    summary[kind + ".saved"] += 1
                break
            if not found:
                summary[kind + ".no_eligible_receipt"] += 1

    summary["http"] = 0
    return dict(sorted(summary.items()))
