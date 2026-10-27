"""Atomic, create-only importer for independently verified official PFL protocols.

The collector exports only bounded, reproducible, saved official print/timeline
Match Center data. Web must already have the canonical fixture and every
canonical dependency: no fixture rewrites, no non-PFL modifications, no HTTP.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match, RawMatchData
from predictions.services.product_sync import (
    MODEL_ORDER, import_product_payload, read_product_payload,
)

KIND = "pfl_official_verified_protocols_delta_v1"
NORMALIZER = "verified_multisource_match_center_v1"
PRINT = "pfl_postmatch_print_v1"
TIMELINES = frozenset(f"pfl_postmatch_timeline_v{i}" for i in range(1, 8))
LINEUP_PROOF = "two_corrob_teams_exact_match_print_score"
EVENT_PROOF = "verified_fixture_print_xi_timeline_glyphs_team_rosters_and_full_time_score"
# The original v1 producer predated the full-time score proof label.
# PR #198 re-parses its immutable HTML using the CURRENT score-verifying
# parser and exact-response equality before exporting any legacy row.
LEGACY_V1_EVENT_PROOF = "verified_fixture_print_xi_timeline_glyphs_and_team_rosters"


def _valid_event_proof(source):
    version = source.get("source_normalizer")
    proof = source.get("proof")
    if version not in TIMELINES:
        return False
    if version == "pfl_postmatch_timeline_v1":
        return proof in (LEGACY_V1_EVENT_PROOF, EVENT_PROOF)
    return proof == EVENT_PROOF

REQUIRED_SECTIONS = frozenset(label for label, _ in MODEL_ORDER)
OPTIONAL_SECTIONS = frozenset({"web.TeamRoster", "web.TeamLogo", "web.LiveClock"})
DEPENDENCIES = frozenset({
    "football.Tournament", "football.Team", "football.ExternalTournamentId",
    "football.ExternalTeamId", "football.Season", "football.Match",
})
MAX_MATCHES = 100
MAX_FACTS = 200


def _timestamp(value):
    # In-memory product builders carry datetime objects; JSON files carry ISO strings.
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = parse_datetime(value)
    else:
        return None
    return dt if dt is not None and timezone.is_aware(dt) else None


def _lineup_ok(response, names):
    if not isinstance(response, list) or len(response) != 2:
        return False
    for row, team in zip(response, names):
        if not isinstance(row, dict) or not isinstance(row.get("team"), dict):
            return False
        if row["team"].get("name") != team:
            return False
        starters, bench = row.get("startXI"), row.get("substitutes")
        if (not isinstance(starters, list) or len(starters) != 11
                or not isinstance(bench, list) or not 1 <= len(bench) <= 15):
            return False
        names_and_shirts = []
        for entry in starters + bench:
            player = entry.get("player") if isinstance(entry, dict) else None
            if (not isinstance(player, dict) or player.get("id") is not None
                    or not isinstance(player.get("name"), str)
                    or not player["name"].strip()):
                return False
            names_and_shirts.append((
                player["name"], player.get("number"),
            ))
        if len(names_and_shirts) != len(set(map(str, names_and_shirts))):
            return False
    return True


def _events_ok(response, names):
    if not isinstance(response, list) or not response:
        return False
    for row in response:
        if not isinstance(row, dict):
            return False
        team = row.get("team")
        player = row.get("player")
        stamp = row.get("time")
        if (not isinstance(team, dict) or team.get("name") not in names
                or team.get("id") is not None
                or not isinstance(player, dict)
                or player.get("id") is not None
                or not isinstance(player.get("name"), str)
                or not player["name"].strip()
                or not isinstance(stamp, dict)
                or type(stamp.get("elapsed")) is not int
                or not 0 <= stamp["elapsed"] <= 130
                or row.get("type") not in ("Goal", "subst", "Card")):
            return False
    return True


def _strict_payload(payload, *, now=None):
    """Validate packet *and* current canonical production identities."""
    now = now or timezone.now()
    if payload.get("schema_version") != 5 or payload.get("kind") != KIND:
        raise ValueError("Unsupported PFL delivery kind/schema")
    sections = payload.get("sections")
    if (not isinstance(sections, dict)
            or not REQUIRED_SECTIONS <= sections.keys()
            or set(sections) - REQUIRED_SECTIONS - OPTIONAL_SECTIONS):
        raise ValueError("Incomplete or unknown PFL product sections")
    for label, section in sections.items():
        if not isinstance(section, dict) or not isinstance(section.get("rows"), list):
            raise ValueError("Invalid product section: " + label)
        if label not in DEPENDENCIES | {"football.RawMatchData"} and section["rows"]:
            raise ValueError("Unrelated product facts forbidden: " + label)

    match_rows = sections["football.Match"]["rows"]
    facts = sections["football.RawMatchData"]["rows"]
    if (not 1 <= len(match_rows) <= MAX_MATCHES
            or not 1 <= len(facts) <= MAX_FACTS):
        raise ValueError("PFL packet size is outside the accepted bounds")
    wanted = {}
    for row in match_rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed canonical match")
        mid = row.get("id")
        if type(mid) is not int or mid <= 0 or mid in wanted:
            raise ValueError("Invalid or duplicate canonical match PK")
        wanted[mid] = row

    # Lock the existing canonical fixtures to serialize competing app imports.
    original = Match.objects.select_for_update().filter(
        pk__in=wanted,
    ).select_related("home_team", "away_team").in_bulk()
    if len(original) != len(wanted):
        raise ValueError("Canonical PFL fixture is missing on VPS")

    for mid, row in wanted.items():
        match = original[mid]
        incoming_start = _timestamp(row.get("start_timestamp"))
        if (match.status != "finished"
                or match.start_timestamp >= now
                or incoming_start != match.start_timestamp
                or row.get("status") != match.status
                or any(row.get(key) != getattr(match, key)
                       for key in ("home_team_id", "away_team_id",
                                   "tournament_id", "season_id",
                                   "home_score", "away_score"))):
            raise ValueError("PFL canonical match identity or result mismatch")
        # The source must be an official Ukrainian competition, not a
        # mistakenly cross-linked different-country match.
        from provider_data.management.commands.run_pfl_postmatch_coverage import league_kind
        if league_kind(match.tournament) not in ("first", "second"):
            raise ValueError("PFL delivery fixture outside First/Second Ukraine league")

    used_pk = set()
    used_natural = set()
    counts = Counter()
    for row in facts:
        if not isinstance(row, dict):
            raise ValueError("Malformed PFL fact")
        pk, mid = row.get("id"), row.get("match_id")
        kind, envelope = row.get("data_type"), row.get("data")
        if (type(pk) is not int or pk <= 0 or pk in used_pk
                or mid not in wanted
                or row.get("provider") != "pfl_official"
                or kind not in ("lineups", "event")
                or (mid, kind) in used_natural
                or not isinstance(envelope, dict)):
            raise ValueError("Duplicate or invalid PFL fact identity")
        source = envelope.get("_source")
        if not isinstance(source, dict):
            raise ValueError("PFL fact source provenance missing")
        native = source.get("external_match_id")
        if (source.get("provider") != "pfl_official"
                or source.get("normalizer") != NORMALIZER
                or not isinstance(native, str)
                or not native.isascii() or not native.isdecimal()
                or native.startswith("0") or len(native) > 12
                or type(source.get("snapshot_id")) is not int
                or source["snapshot_id"] <= 0):
            raise ValueError("Invalid source-native official PFL provenance")
        if kind == "lineups":
            if (source.get("source_normalizer") != PRINT
                    or source.get("proof") != LINEUP_PROOF
                    or not _lineup_ok(envelope.get("response"), (
                        original[mid].home_team.name,
                        original[mid].away_team.name,
                    ))):
                raise ValueError("Unsupported or unverified PFL lineup")
        else:
            if (not _valid_event_proof(source)
                    or type(source.get("print_snapshot_id")) is not int
                    or source["print_snapshot_id"] <= 0
                    or not _events_ok(envelope.get("response"), (
                        original[mid].home_team.name,
                        original[mid].away_team.name,
                    ))):
                raise ValueError("Unsupported or unverified PFL event")

        stamp = _timestamp(source.get("snapshot_fetched_at"))
        if stamp is None or not original[mid].start_timestamp <= stamp <= now:
            raise ValueError("Official PFL source timestamp outside fixture")
        # Reject ANY natural-key overwrite, even when incoming PK differs.
        existing = RawMatchData.objects.select_for_update().filter(
            match_id=mid, provider="pfl_official", data_type=kind,
        ).first()
        if existing:
            if existing.pk != pk or existing.data != envelope:
                raise ValueError("Existing PFL fact would be overwritten")
        elif RawMatchData.objects.filter(pk=pk).exists():
            raise ValueError("PFL RAW primary key belongs to another record")
        used_pk.add(pk)
        used_natural.add((mid, kind))
        counts[kind] += 1

    if {mid for mid, _ in used_natural} != set(wanted):
        raise ValueError("PFL Match exported without validated protocol facts")
    return len(wanted), dict(counts)


def import_verified_pfl(payload, *, dry_run=False):
    with transaction.atomic():
        matches, kinds = _strict_payload(payload)
        outcome = import_product_payload(payload, dry_run=False)
        for label, stat in outcome.items():
            if stat.get("updated", 0):
                raise ValueError("PFL create-only importer attempted update: " + label)
            if label != "football.RawMatchData" and stat.get("created", 0):
                raise ValueError("PFL create-only importer attempted canonical creation: " + label)
        fact = outcome["football.RawMatchData"]
        if fact.get("source") != kinds.get("lineups", 0) + kinds.get("event", 0):
            raise ValueError("PFL imported fact count drift")
        if dry_run:
            transaction.set_rollback(True)
        return {
            "matches": matches,
            "lineups": kinds.get("lineups", 0),
            "events": kinds.get("event", 0),
            "created": fact.get("created", 0),
            "unchanged": fact.get("unchanged", 0),
            "dry_run": bool(dry_run),
            "http": 0,
        }


class Command(BaseCommand):
    help = "Atomic create-only PFL official v5 importer, no canonical updates or HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--input", required=True)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        try:
            payload = read_product_payload(options["input"])
            result = import_verified_pfl(payload, dry_run=options["dry_run"])
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            "PFL OFFICIAL CREATE-ONLY: " +
            " ".join(f"{key}={result[key]}" for key in sorted(result))
        )
