"""Read-only canonical Team roster export and explicit reviewed locale assembly.

Do not use names to resolve identity. The export exposes canonical Team.id and
existing, verified ExternalTeamId links; it NEVER requests provider data.
Any generated override requires human-approved strings bound to a matching
canonical Team identity before publication. No database mutations.
"""
from __future__ import annotations

import gzip
import json
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from football.models import ExternalTeamId, Team
from web.templatetags.entity_names import _indexed_catalog, _key


def _read_json(path):
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def _write_json(path, value):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    # No partial output on error. Only the explicitly requested file changes.
    temporary = path.with_name(path.name + ".tmp")
    opener = gzip.open if path.suffix == ".gz" else open
    try:
        with opener(temporary, "wt", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def export_roster():
    links = {}
    for team_id, provider, external_id in ExternalTeamId.objects.values_list(
        "team_id", "provider", "external_id"
    ).iterator(chunk_size=2000):
        links.setdefault(team_id, {})[provider] = external_id

    rows = list(
        Team.objects.order_by("pk").values(
            "id", "name", "country_code", "gender"
        ).iterator(chunk_size=2000)
    )
    duplicates = Counter(_key(team["name"]) for team in rows)
    reviewed = _indexed_catalog()["team"]
    result = []
    status_counts = Counter()

    for team in rows:
        canonical = str(team["name"] or "").strip()
        identical = duplicates[_key(canonical)] > 1
        locale = reviewed.get(_key(canonical)) if not identical else None
        status = (
            "same_name_multiple_teams" if identical
            else "catalog_suggestion" if locale else "needs_translation"
        )
        status_counts[status] += 1
        result.append({
            "team_id": team["id"],
            "canonical_name": canonical,
            "country_code": team["country_code"] or "",
            "gender": team["gender"] or "",
            "verified_provider_ids": links.get(team["id"], {}),
            "ru": locale[0] if locale else "",
            "uk": locale[1] if locale else "",
            "en": locale[2] if locale else canonical,
            "review_state": status,
            "approved": False,
        })
    return {
        "version": 1,
        "total_teams": len(result),
        "coverage": dict(status_counts),
        "teams": result,
    }


def build_verified_overrides(document):
    if document.get("version") != 1 or not isinstance(document.get("teams"), list):
        raise CommandError("Expected version-1 catalog with team list")

    source = document["teams"]
    all_ids = [row.get("team_id") for row in source if isinstance(row, dict)]
    if (len(all_ids) != len(set(all_ids))
            or any(not isinstance(pk, int) or isinstance(pk, bool) or pk <= 0
                   for pk in all_ids)
            or len(all_ids) != len(source)):
        raise CommandError("Missing, invalid or duplicate team IDs")

    approved = [row for row in source if row.get("approved") is True]
    expected = set(row["team_id"] for row in approved)
    teams = {
        team.pk: team
        for team in Team.objects.filter(pk__in=expected).only(
            "id", "name", "country_code", "gender"
        )
    }
    links = {}
    for tid, provider, native_id in ExternalTeamId.objects.filter(
        team_id__in=expected
    ).values_list("team_id", "provider", "external_id").iterator(chunk_size=1000):
        links.setdefault(tid, {})[provider] = native_id

    overrides = []
    for row in approved:
        pk = row["team_id"]
        team = teams.get(pk)
        if team is None:
            raise CommandError(f"Team {pk} no longer exists")
        if (
            _key(row.get("canonical_name")) != _key(team.name)
            or str(row.get("country_code") or "").upper()
            != str(team.country_code or "").upper()
            or str(row.get("gender") or "").casefold()
            != str(team.gender or "").casefold()
            or row.get("verified_provider_ids", {}) != links.get(pk, {})
        ):
            raise CommandError(f"Team {pk}: identity changed; cannot approve")

        for lang in ("ru", "uk", "en"):
            value = row.get(lang)
            if not isinstance(value, str) or not value.strip():
                raise CommandError(f"Team {pk}: missing approved {lang} name")
        overrides.append({
            "team_id": pk,
            "canonical_name": team.name,
            "country_code": team.country_code or "",
            "gender": team.gender or "",
            "ru": row["ru"].strip(),
            "uk": row["uk"].strip(),
            "en": row["en"].strip(),
        })
    return {"version": 1, "teams": sorted(overrides, key=lambda x: x["team_id"])}


class Command(BaseCommand):
    help = "Export all canonical teams for translation, or build approved ID locales."

    def add_arguments(self, parser):
        options = parser.add_mutually_exclusive_group(required=True)
        options.add_argument("--export", metavar="FILE.json.gz")
        options.add_argument("--build-from", metavar="REVIEWED.json.gz")
        parser.add_argument(
            "--output", help="Output approved override JSON (required with --build-from)"
        )

    def handle(self, *args, **options):
        if options["export"]:
            if options["output"]:
                raise CommandError("--output is only valid with --build-from")
            document = export_roster()
            _write_json(options["export"], document)
            self.stdout.write(self.style.SUCCESS(
                f"TEAM LOCALE ROSTER: {document['total_teams']} teams, "
                f"breakdown={document['coverage']}, "
                f"saved={options['export']}; HTTP=0 DB_WRITES=0"
            ))
        else:
            if not options["output"]:
                raise CommandError("--output is required with --build-from")
            document = build_verified_overrides(_read_json(options["build_from"]))
            _write_json(options["output"], document)
            self.stdout.write(self.style.SUCCESS(
                f"APPROVED TEAM LOCALES: {len(document['teams'])}; "
                f"saved={options['output']}; HTTP=0 DB_WRITES=0"
            ))
