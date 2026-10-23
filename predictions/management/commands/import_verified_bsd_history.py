"""Production-safe M1 historical BSD-only create-or-identical import.

Public canonical tables and existing RAW are immutable for this transport.
The entire import runs in one transaction, including duplicate/identity and
create-only checks. A failed import rolls back; it must never ACK a cursor.
"""
from __future__ import annotations

from datetime import timedelta
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match, RawMatchData
from predictions.services.product_sync import (
    MODEL_ORDER, import_product_payload, read_product_payload,
)

VERSION = "verified_multisource_match_center_v1"
IGNORED_SECTIONS = frozenset({
    "web.TeamRoster", "web.TeamLogo", "web.LiveClock",
})
ORDERED_LABELS = frozenset(label for label, _ in MODEL_ORDER)
ALLOWED_LABELS = ORDERED_LABELS | IGNORED_SECTIONS
MAX_MATCHES = 100
MAX_FACTS = 200


def _strict_payload(payload):
    if payload.get("schema_version") != 5 or payload.get("kind") != "live_delta_v1":
        raise ValueError("Only schema-v5 live_delta_v1 is permitted")
    sections = payload.get("sections")
    if not isinstance(sections, dict) or not ORDERED_LABELS <= sections.keys():
        raise ValueError("Incomplete canonical Product Sync schema")
    if set(sections) - ALLOWED_LABELS:
        raise ValueError("Unrecognized product sections")
    for label, section in sections.items():
        if not isinstance(section, dict) or not isinstance(section.get("rows"), list):
            raise ValueError("Invalid section: " + label)
        if label not in {
            "football.Tournament", "football.Team",
            "football.ExternalTournamentId", "football.ExternalTeamId",
            "football.Season", "football.Match", "football.RawMatchData",
        } and section["rows"]:
            raise ValueError("Forbidden non-BSD product section: " + label)
    matches = sections["football.Match"]["rows"]
    raw = sections["football.RawMatchData"]["rows"]
    if (not 1 <= len(matches) <= MAX_MATCHES
            or not 1 <= len(raw) <= MAX_FACTS):
        raise ValueError("Invalid bounded BSD delivery size")
    match_ids = {row.get("id") for row in matches}
    if (len(match_ids) != len(matches)
            or any(type(pk) is not int or pk <= 0 for pk in match_ids)):
        raise ValueError("Invalid historical match IDs")
    facts, raw_ids = set(), set()
    for row in raw:
        if not isinstance(row, dict):
            raise ValueError("Invalid BSD fact row")
        rid = row.get("id")
        mid = row.get("match_id")
        kind = row.get("data_type")
        data = row.get("data")
        src = data.get("_source") if isinstance(data, dict) else None
        if (type(rid) is not int or rid <= 0
                or mid not in match_ids
                or row.get("provider") != "bsd_football"
                or kind not in ("statistics", "lineups")
                or not isinstance(src, dict)
                or src.get("normalizer") != VERSION
                or src.get("provider") != "bsd_football"
                or type(src.get("snapshot_id")) is not int
                or src.get("snapshot_id") <= 0
                or not str(src.get("external_match_id") or "").strip()
                or not isinstance(data.get("response"), list)
                or len(data["response"]) != 2):
            raise ValueError("Unverified or malformed BSD historical fact")
        stamp = parse_datetime(str(src.get("snapshot_fetched_at") or ""))
        if stamp is None or timezone.is_naive(stamp) or stamp > timezone.now():
            raise ValueError("Invalid BSD observed timestamp")
        key = (mid, kind)
        if rid in raw_ids or key in facts:
            raise ValueError("Duplicate BSD PK or natural key")
        raw_ids.add(rid)
        facts.add(key)
    if {mid for mid, _ in facts} != match_ids:
        raise ValueError("Unmatched history dependency")
    # Production Match identity must already be canonical. Never create Match
    # from historical packages; different names/scores are always blocked.
    production = Match.objects.select_related(
        "home_team", "away_team"
    ).in_bulk(match_ids)
    if len(production) != len(match_ids):
        raise ValueError("Historical Match missing on VPS")
    now = timezone.now()
    for mid, kind in facts:
        m = production[mid]
        if (m.status != "finished" or
                not m.start_timestamp or
                m.start_timestamp > now - timedelta(hours=30)):
            raise ValueError("Only finished historical facts may be delivered")
    for row in raw:
        match = production[row["match_id"]]
        stamp = parse_datetime(row["data"]["_source"]["snapshot_fetched_at"])
        if stamp < match.start_timestamp:
            raise ValueError("BSD snapshot predates fixture kickoff")
        for side, team in zip(
            row["data"]["response"], (match.home_team, match.away_team),
        ):
            if (not isinstance(side, dict)
                    or not isinstance(side.get("team"), dict)
                    or str(side["team"].get("name") or "").strip().casefold()
                    != team.name.strip().casefold()):
                raise ValueError("BSD response team identity mismatch")
        existing = RawMatchData.objects.filter(
            match_id=match.pk, provider="bsd_football", data_type=row["data_type"],
        ).first()
        if existing is not None:
            if existing.pk != row["id"] or existing.data != row["data"]:
                raise ValueError("Existing BSD fact would be overwritten")
        elif RawMatchData.objects.filter(pk=row["id"]).exists():
            raise ValueError("BSD fact primary key belongs to another record")
    return len(match_ids), len(raw)


def import_verified_bsd(payload, *, dry_run=False):
    with transaction.atomic():
        matches, facts = _strict_payload(payload)
        # Existing Product Sync serializes concurrent import transactions.
        # This nested import and outer postcondition share one DB transaction.
        outcome = import_product_payload(payload, dry_run=False)
        for label, result in outcome.items():
            if result.get("updated", 0):
                raise ValueError("Historical import attempted an update: " + label)
            if label != "football.RawMatchData" and result.get("created", 0):
                raise ValueError("Historical import attempted non-BSD creation: " + label)
        if outcome["football.RawMatchData"]["source"] != facts:
            raise ValueError("Historical fact count changed")
        if dry_run:
            transaction.set_rollback(True)
        return {
            "matches": matches,
            "facts": facts,
            "created": outcome["football.RawMatchData"]["created"],
            "unchanged": outcome["football.RawMatchData"]["unchanged"],
            "http": 0,
            "dry_run": bool(dry_run),
        }


class Command(BaseCommand):
    help = "Create-only, atomic BSD history v5 product importer, fails closed."

    def add_arguments(self, parser):
        parser.add_argument("--input", required=True)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        try:
            payload = read_product_payload(options["input"])
            result = import_verified_bsd(payload, dry_run=options["dry_run"])
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("BSD HISTORY CREATE-ONLY: " + repr(result))
