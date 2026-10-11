import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import Match, Team
from provider_data.models import (
    Provider,
    ProviderCapability,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    ProviderEntityLink,
    ProviderMatchLink,
)


AUDIT_DIR = Path("artifacts/provider_audits")
SOURCE = AUDIT_DIR / "pfl_p0_20261009T103044Z"

FILES = {
    "first_calendar.json": ("fixtures", "/calendar-json/1"),
    "second_a_calendar.json": ("fixtures", "/calendar-json/2a"),
    "second_b_calendar.json": ("fixtures", "/calendar-json/2b"),
    "first_standing.json": ("standings", "/standing-json-tv/1"),
    "second_a_standing.json": ("standings", "/standing-json-tv/2a"),
    "second_b_standing.json": ("standings", "/standing-json-tv/2b"),
}


class Command(BaseCommand):
    help = "Bootstrap official PFL Ukraine from audited local files"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write verified bootstrap data to Provider Foundation",
        )

    def handle(self, *args, **options):
        p3 = json.loads(
            (AUDIT_DIR / "pfl_p3_identity_manifest.json").read_text()
        )
        p4 = json.loads(
            (AUDIT_DIR / "pfl_p4_verified_identity.json").read_text()
        )

        team_map = {
            str(k): int(v)
            for k, v in p3["team_mappings"].items()
        }
        links = p4["verified_timed_links"]

        if len(team_map) != 34 or len(links) != 166:
            raise CommandError(
                f"Unexpected audit counts: teams={len(team_map)}, "
                f"links={len(links)}"
            )

        payloads = {}
        events = {}
        team_names = {}

        for filename, (capability, endpoint) in FILES.items():
            raw = (SOURCE / filename).read_bytes()
            payload = json.loads(raw)
            payloads[filename] = {
                "raw": raw,
                "payload": payload,
                "capability": capability,
                "endpoint": endpoint,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }

            if capability != "fixtures":
                continue

            for tour in payload.get("tours") or []:
                for event in tour.get("matches") or []:
                    eid = str(event["matchId"])
                    if eid in events:
                        raise CommandError(f"Duplicate PFL matchId={eid}")

                    events[eid] = {
                        "event": event,
                        "tournament": str(payload["tournamentId"]),
                    }

                    for side in ("home", "away"):
                        team = event.get(side) or {}
                        if team.get("teamId") is not None:
                            team_names[str(team["teamId"])] = (
                                team.get("name") or ""
                            )

        if len(events) != 384:
            raise CommandError(
                f"Expected 384 fixtures; got {len(events)}"
            )

        canonical_ids = {
            int(row["canonical_match_id"])
            for row in links
        }
        canonical = Match.objects.in_bulk(canonical_ids)

        if len(canonical) != 166:
            raise CommandError("Canonical match set incomplete")

        existing_teams = set(
            Team.objects.filter(
                pk__in=team_map.values()
            ).values_list("pk", flat=True)
        )
        if existing_teams != set(team_map.values()):
            raise CommandError("Canonical team mapping incomplete")

        validated = []
        used = set()

        for row in links:
            eid = str(row["pfl_match_id"])
            cid = int(row["canonical_match_id"])
            source = events[eid]
            event = source["event"]
            match = canonical[cid]

            if cid in used:
                raise CommandError(f"Canonical collision: {cid}")
            used.add(cid)

            hid = str(event["home"]["teamId"])
            aid = str(event["away"]["teamId"])

            if (
                team_map[hid] != match.home_team_id
                or team_map[aid] != match.away_team_id
            ):
                raise CommandError(f"Team mismatch: {eid}")

            if (
                source["tournament"] == "1353"
                and match.tournament_id != 91
            ) or (
                source["tournament"] in {"1354", "1355"}
                and match.tournament_id != 92
            ):
                raise CommandError(f"Tournament mismatch: {eid}")

            from datetime import datetime

            kickoff = datetime.fromisoformat(
                row["pfl_kickoff_utc"]
            )
            delta = abs(
                (match.start_timestamp - kickoff).total_seconds()
            )
            if delta > 300:
                raise CommandError(f"Kickoff mismatch: {eid}")

            score = event.get("score") or {}
            if score.get("finished") is True:
                if (
                    match.home_score != score.get("home")
                    or match.away_score != score.get("away")
                ):
                    raise CommandError(f"Score mismatch: {eid}")

            validated.append({
                "eid": eid,
                "match": match,
                "event": event,
                "tournament": source["tournament"],
                "kickoff": kickoff,
                "delta": int(round(delta)),
            })

        provider = Provider.objects.filter(
            slug="pfl_official"
        ).first()

        if provider:
            for row in validated:
                existing = ProviderMatchLink.objects.filter(
                    provider=provider,
                    external_match_id=row["eid"],
                ).first()

                if existing and existing.match_id != row["match"].pk:
                    raise CommandError(
                        f"Existing match identity conflict: {row['eid']}"
                    )

                duplicate = ProviderMatchLink.objects.filter(
                    provider=provider,
                    match=row["match"],
                ).exclude(
                    external_match_id=row["eid"]
                ).exists()

                if duplicate:
                    raise CommandError(
                        f"Existing canonical collision: {row['eid']}"
                    )

            from django.contrib.contenttypes.models import ContentType
            team_ct = ContentType.objects.get_for_model(Team)

            for tid, cid in team_map.items():
                old = ProviderEntityLink.objects.filter(
                    provider=provider,
                    entity_type="team",
                    external_id=tid,
                ).first()

                if old and (
                    old.canonical_content_type_id not in (None, team_ct.pk)
                    or old.canonical_object_id not in (None, cid)
                ):
                    raise CommandError(
                        f"Existing team identity conflict: {tid}"
                    )

        self.stdout.write("PFL BOOTSTRAP VALIDATION")
        self.stdout.write(f"RAW endpoints: {len(payloads)}")
        self.stdout.write(f"Fixtures preserved: {len(events)}")
        self.stdout.write(f"Canonical teams: {len(team_map)}")
        self.stdout.write(f"Verified links: {len(validated)}")
        self.stdout.write(
            f"Quarantined/other fixtures: {len(events)-len(validated)}"
        )

        if not options["apply"]:
            self.stdout.write(
                "DRY RUN PASS — NO HTTP / NO DATABASE WRITES"
            )
            return

        from django.contrib.contenttypes.models import ContentType

        with transaction.atomic():
            provider, _ = Provider.objects.get_or_create(
                slug="pfl_official",
                defaults={
                    "name": "PFL Ukraine Official",
                    "source_kind": "official",
                    "base_url": "https://pfl.ua",
                    "is_enabled": False,
                    "metadata": {
                        "bootstrap": "pfl_p4_v1",
                        "scope": "Ukraine First and Second Leagues",
                    },
                },
            )

            for capability in ("fixtures", "results", "standings"):
                ProviderCapability.objects.get_or_create(
                    provider=provider,
                    capability=capability,
                    defaults={
                        "status": "research",
                        "priority": 100,
                        "supports_history": True,
                        "supports_prematch": capability == "fixtures",
                        "supports_postmatch": True,
                    },
                )

            raw_created = 0

            for filename, record in payloads.items():
                if ProviderRawSnapshot.objects.filter(
                    provider=provider,
                    endpoint=record["endpoint"],
                    content_sha256=record["sha256"],
                ).exists():
                    continue

                snapshot = ProviderRawSnapshot.objects.create(
                    provider=provider,
                    capability=record["capability"],
                    phase="unknown",
                    endpoint=record["endpoint"],
                    request_key="offline-bootstrap:" + filename,
                    http_status=200,
                    semantic_status="success",
                    payload=record["payload"],
                    payload_size_bytes=len(record["raw"]),
                    content_sha256=record["sha256"],
                    collector_version="pfl_bootstrap_v1",
                    schema_version="raw_v1",
                    metadata={
                        "offline_bootstrap": True,
                        "source_file": filename,
                        "source_audit": "pfl_p0_20261009T103044Z",
                        "historical_availability_not_proven": True,
                    },
                )

                ProviderSnapshotCapability.objects.create(
                    snapshot=snapshot,
                    capability=record["capability"],
                    semantic_status="success",
                )
                raw_created += 1

            team_ct = ContentType.objects.get_for_model(Team)

            team_created = 0
            for tid, cid in team_map.items():
                _, created = ProviderEntityLink.objects.get_or_create(
                    provider=provider,
                    entity_type="team",
                    external_id=tid,
                    defaults={
                        "external_name": team_names.get(tid, ""),
                        "canonical_content_type": team_ct,
                        "canonical_object_id": cid,
                        "decision": "accepted",
                        "resolution_method": "imported",
                        "confidence": 1.0,
                        "is_verified": False,
                        "evidence": {
                            "manifest": "pfl_p3_identity_manifest.json",
                            "automated_audit": True,
                        },
                    },
                )
                team_created += int(created)

            match_created = 0
            for row in validated:
                event = row["event"]
                score = event.get("score") or {}
                finished = score.get("finished") is True

                _, created = ProviderMatchLink.objects.get_or_create(
                    provider=provider,
                    external_match_id=row["eid"],
                    defaults={
                        "match": row["match"],
                        "external_home_team_id": str(
                            event["home"]["teamId"]
                        ),
                        "external_away_team_id": str(
                            event["away"]["teamId"]
                        ),
                        "external_tournament_id": row["tournament"],
                        "external_home_name": event["home"]["name"],
                        "external_away_name": event["away"]["name"],
                        "source_kickoff": row["kickoff"],
                        "source_home_score": (
                            score.get("home") if finished else None
                        ),
                        "source_away_score": (
                            score.get("away") if finished else None
                        ),
                        "resolution_method": "imported",
                        "confidence": 1.0,
                        "kickoff_delta_seconds": row["delta"],
                        "is_safe": True,
                        "is_verified": False,
                        "evidence": {
                            "manifest": "pfl_p4_verified_identity.json",
                            "automated_checks_passed": True,
                            "manual_verified": False,
                        },
                    },
                )
                match_created += int(created)

        self.stdout.write(
            self.style.SUCCESS(
                f"BOOTSTRAP APPLIED: raw={raw_created}, "
                f"teams={team_created}, matches={match_created}"
            )
        )
        self.stdout.write(
            "Provider remains disabled for automatic collection."
        )
