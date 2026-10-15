"""Extend reviewed football club translations from active fixtures, offline only.

Strictly derive squad labels (W/Women/Ladies -> Ж; U19; II/III, etc.)
from the already reviewed, identity-bound parent club. Unknown parent clubs
are NEVER transliterated or auto-approved. No provider requests or DB writes.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from football.models import ExternalTeamId, Match, Team
from web.management.commands.team_locale_catalog import _write_json
from web.templatetags.entity_names import _indexed_catalog, _key, _team_id_catalog

SQUADS = (
    (re.compile(r"^(?P<base>.+?) (?:W|Women|Ladies)$", re.I), "Ж"),
    (re.compile(r"^(?P<base>.+?) (U1[579]|U2[013])$", re.I), None),
    (re.compile(r"^(?P<base>.+?) (II|III)$", re.I), None),
)


def _active_matches(*, now, past_days=30, future_days=60):
    if past_days < 0 or future_days < 0:
        raise ValueError("days must be non-negative")
    lower = now - timedelta(days=past_days)
    upper = now + timedelta(days=future_days)
    stats = defaultdict(lambda: {"fixtures": 0, "upcoming": 0, "next": None})
    queryset = (
        Match.objects.filter(
            start_timestamp__gte=lower, start_timestamp__lt=upper
        )
        .order_by()
        .values_list("home_team_id", "away_team_id", "start_timestamp")
        .iterator(chunk_size=2500)
    )
    count = 0
    for home_id, away_id, kickoff in queryset:
        count += 1
        for team_id in {home_id, away_id}:
            item = stats[team_id]
            item["fixtures"] += 1
            if kickoff >= now:
                item["upcoming"] += 1
                if item["next"] is None or kickoff < item["next"]:
                    item["next"] = kickoff
    return stats, count


def _published_match(team, record):
    return (
        _key(team.name) == _key(record["canonical_name"])
        and str(team.country_code or "").upper()
        == str(record.get("country_code") or "").upper()
        and str(team.gender or "").casefold()
        == str(record.get("gender") or "").casefold()
    )


def _parents():
    """Reviewed adult club roots, unique by name with consistent locale."""
    grouped = defaultdict(list)
    for row in _team_id_catalog().values():
        name = row["canonical_name"]
        # Derivations from other derived squads can accidentally chain suffixes.
        if any(rx.fullmatch(name) for rx, _ in SQUADS):
            continue
        grouped[_key(name)].append(row)
    safe = {}
    for key, rows in grouped.items():
        locales = {(r["ru"], r["uk"]) for r in rows}
        countries = {
            str(r.get("country_code") or "").upper()
            for r in rows if r.get("country_code")
        }
        # The same original club can have legacy ID rows without a country.
        # Trust its one known country; never resolve mixed-country homonyms.
        if len(locales) == 1 and len(countries) == 1:
            safe[key] = next(r for r in rows if r.get("country_code"))
    return safe


def _derive_squad(team, parents):
    """Return a strict suffix-only locale or None (never guess a club)."""
    canonical = team.name.strip()
    for pattern, replacement in SQUADS:
        match = pattern.fullmatch(canonical)
        if match is None:
            continue
        parent = parents.get(_key(match["base"]))
        if parent is None:
            return None
        # A reviewed club in another country is not a safe parent.
        parent_country = str(parent.get("country_code") or "").upper()
        country = str(team.country_code or "").upper()
        if not parent_country or not country or country != parent_country:
            return None
        suffix = replacement or canonical[match.end("base"):].strip().upper()
        # Do not derive a women's squad from a team explicitly marked male.
        if suffix == "Ж" and str(team.gender or "").casefold() in {
            "m", "male", "men",
        }:
            return None
        return {
            "team_id": team.pk,
            "canonical_name": team.name,
            "country_code": team.country_code or "",
            "gender": team.gender or "",
            "ru": f"{parent['ru']} {suffix}",
            "uk": f"{parent['uk']} {suffix}",
            "en": team.name,
        }
    return None


def _reviewed_name_is_identity_safe(team, known_by_name, parents):
    """Do not treat a name-only alias as verified against a conflicting team.

    A name may be reviewed but describe another club/country. The catalog
    has no reliable native ID for name-only aliases, so contradictory
    country/gender or senior-club identities must fail closed.
    """
    name = _key(team.name)
    country = str(team.country_code or "").upper()
    gender = str(team.gender or "").casefold()
    for record in known_by_name.get(name, ()):
        stored_country = str(record.get("country_code") or "").upper()
        stored_gender = str(record.get("gender") or "").casefold()
        if country and stored_country and country != stored_country:
            return False
        if gender and stored_gender and gender != stored_gender:
            return False

    # Reviewed youth/reserve/women's names can be homonymous. The adult
    # parent's published country is stronger than the bare alias spelling.
    for pattern, marker in SQUADS:
        match = pattern.fullmatch(team.name.strip())
        if match is None:
            continue
        parent = parents.get(_key(match["base"]))
        if parent is not None:
            parent_country = str(parent.get("country_code") or "").upper()
            if country and parent_country and country != parent_country:
                return False
        if marker == "Ж" and gender in {"m", "male", "men"}:
            return False
        break
    return True


def build_active_locale_delivery(*, now=None, past_days=30, future_days=60):
    now = now or timezone.now()
    stats, match_count = _active_matches(
        now=now, past_days=past_days, future_days=future_days
    )
    if not stats:
        return {"version": 1, "summary": {
            "active_teams": 0, "fixtures": 0, "reviewed": 0,
            "derived": 0, "untranslated": 0
        }, "priority_teams": [], "new_manifest": None}

    teams = Team.objects.filter(pk__in=stats).only(
        "id", "name", "country_code", "gender"
    )
    links = defaultdict(dict)
    for team_id, provider, native_id in (
        ExternalTeamId.objects.filter(team_id__in=stats)
        .values_list("team_id", "provider", "external_id")
        .iterator(chunk_size=2000)
    ):
        links[team_id][provider] = native_id
    manifest = _team_id_catalog()
    catalog = _indexed_catalog()["team"]
    parent_by_name = _parents()
    reviewed_by_name = defaultdict(list)
    for record in manifest.values():
        reviewed_by_name[_key(record["canonical_name"])].append(record)
    status = Counter()
    priority = []
    additions = []

    for team in teams.iterator(chunk_size=1500):
        reviewed_id = manifest.get(team.pk)
        candidate = None
        if reviewed_id is not None:
            # A PK can be reused by a different database or after re-import.
            # Never count a mismatched stored identity as an active club
            # translation (and never publish a proposed replacement for it).
            kind = (
                "reviewed_id" if _published_match(team, reviewed_id)
                else "identity_conflict"
            )
        elif (
            catalog.get(_key(team.name)) is not None
            and _reviewed_name_is_identity_safe(
                team, reviewed_by_name, parent_by_name
            )
        ):
            kind = "reviewed_name"
        else:
            candidate = _derive_squad(team, parent_by_name)
            if candidate is not None:
                kind = "derived_suffix"
                additions.append(candidate)
            else:
                kind = "untranslated"

        status[kind] += 1
        weight = stats[team.pk]
        priority.append({
            "team_id": team.pk,
            "canonical_name": team.name,
            "country_code": team.country_code or "",
            "gender": team.gender or "",
            "verified_provider_ids": links.get(team.pk, {}),
            "status": kind,
            "fixtures": weight["fixtures"],
            "upcoming": weight["upcoming"],
            "next_kickoff": (
                weight["next"].isoformat() if weight["next"] else None
            ),
            # A proposed safe suffix can be imported directly after identity check.
            "proposed": candidate if kind == "derived_suffix" else None,
        })

    priority.sort(key=lambda x: (
        x["status"] not in {"untranslated", "identity_conflict"},
        -int(x["upcoming"] > 0),
        -x["upcoming"],
        -x["fixtures"],
        x["next_kickoff"] or "9999",
        x["team_id"],
    ))
    summary = {
        "fixtures": match_count,
        "active_teams": len(stats),
        "reviewed": status["reviewed_id"] + status["reviewed_name"],
        "derived": status["derived_suffix"],
        "untranslated": status["untranslated"] + status["identity_conflict"],
        "identity_conflict": status["identity_conflict"],
    }
    additions.sort(key=lambda x: x["team_id"])
    current_rows = list(manifest.values())
    new_manifest = {
        "version": 1,
        "teams": sorted(current_rows + additions, key=lambda x: x["team_id"]),
    }
    if len({row["team_id"] for row in new_manifest["teams"]}) != len(new_manifest["teams"]):
        raise CommandError("Duplicate approved team IDs; aborting")
    return {
        "version": 1,
        "summary": summary,
        "priority_teams": priority,
        "new_manifest": new_manifest,
    }


class Command(BaseCommand):
    help = "Find active untranslated clubs; extend only reviewed squads. HTTP=0 DB writes=0."

    def add_arguments(self, parser):
        parser.add_argument("--export", required=True, help="Prioritized active teams JSON.gz")
        parser.add_argument("--manifest", help="Optional new approved team locale manifest JSON")
        parser.add_argument("--past-days", type=int, default=30)
        parser.add_argument("--future-days", type=int, default=60)

    def handle(self, *args, **options):
        if options["past_days"] < 0 or options["future_days"] < 0:
            raise CommandError("days must be non-negative")
        export_path = Path(options["export"]).expanduser()
        manifest_path = Path(options["manifest"]).expanduser() if options["manifest"] else None
        if manifest_path and manifest_path.resolve() == export_path.resolve():
            raise CommandError("--export and --manifest must be distinct")
        data = build_active_locale_delivery(
            past_days=options["past_days"], future_days=options["future_days"]
        )
        new_manifest = data.pop("new_manifest")
        if manifest_path is not None and new_manifest is not None:
            _write_json(manifest_path, new_manifest)
        _write_json(export_path, data)
        self.stdout.write(self.style.SUCCESS(
            f"ACTIVE TEAM LOCALES: {data['summary']}; "
            f"HTTP=0 DB_WRITES=0 export={export_path}"
            + (f" manifest={manifest_path}" if manifest_path and new_manifest else "")
        ))
