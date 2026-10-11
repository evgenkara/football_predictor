import hashlib
import json
import time
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from provider_data.models import (
    Provider,
    ProviderFetchRun,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    ProviderMatchLink,
)

BASE = "https://pfl.ua"
ENDPOINTS = {
    "/calendar-json/1": ("fixtures", "FIRST"),
    "/calendar-json/2a": ("fixtures", "SECOND_A"),
    "/calendar-json/2b": ("fixtures", "SECOND_B"),
    "/standing-json-tv/1": ("standings", "FIRST"),
    "/standing-json-tv/2a": ("standings", "SECOND_A"),
    "/standing-json-tv/2b": ("standings", "SECOND_B"),
}
KYIV = ZoneInfo("Europe/Kyiv")


def parse_kickoff(event):
    if not event.get("date") or not event.get("time"):
        return None
    try:
        dt = datetime.fromisoformat(
            f"{event['date']}T{event['time']}"
        )
        return dt.replace(tzinfo=KYIV).astimezone(
            timezone.utc if hasattr(timezone, "utc")
            else __import__("datetime").timezone.utc
        )
    except (ValueError, TypeError):
        return None


def validate_payload(endpoint, payload):
    capability, league = ENDPOINTS[endpoint]

    if capability == "standings":
        if not isinstance(payload, list) or not payload:
            raise CommandError(f"Invalid standings: {endpoint}")

        ids = []
        for row in payload:
            if not isinstance(row, dict) or row.get("teamId") is None:
                raise CommandError(f"Invalid standings team: {endpoint}")
            ids.append(str(row["teamId"]))

        if len(ids) != len(set(ids)):
            raise CommandError(f"Duplicate standing team: {endpoint}")

        return len(ids)

    if not isinstance(payload, dict):
        raise CommandError(f"Invalid calendar root: {endpoint}")

    if not isinstance(payload.get("tours"), list):
        raise CommandError(f"Missing tours: {endpoint}")

    ids = []

    for tour in payload["tours"]:
        if not isinstance(tour, dict):
            raise CommandError(f"Invalid tour: {endpoint}")

        matches = tour.get("matches") or []
        if not isinstance(matches, list):
            raise CommandError(f"Invalid match list: {endpoint}")

        for event in matches:
            if not isinstance(event, dict):
                raise CommandError(f"Invalid match: {endpoint}")

            if event.get("matchId") is None:
                raise CommandError(f"Missing matchId: {endpoint}")

            for side in ("home", "away"):
                team = event.get(side)
                if not isinstance(team, dict) or team.get("teamId") is None:
                    raise CommandError(
                        f"Missing {side} team: {endpoint}"
                    )

            ids.append(str(event["matchId"]))

    if not ids or len(ids) != len(set(ids)):
        raise CommandError(
            f"Empty or duplicated calendar IDs: {endpoint}"
        )

    return len(ids)


class Command(BaseCommand):
    help = "Incremental PFL Official collection, isolated from canonical writes"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--timeout", type=int, default=25)
        parser.add_argument("--sleep", type=float, default=0.5)

    def handle(self, *args, **options):
        provider = Provider.objects.filter(
            slug="pfl_official"
        ).first()

        if provider is None:
            raise CommandError(
                "PFL provider missing; run bootstrap first"
            )

        if provider.is_enabled:
            raise CommandError(
                "Safety gate: provider must remain disabled"
            )

        started = timezone.now()
        responses = {}
        all_events = {}

        # Fetch all six responses before any database write.
        for index, (endpoint, (capability, league)) in enumerate(
            ENDPOINTS.items()
        ):
            if index:
                time.sleep(max(0.0, options["sleep"]))

            req = urllib.request.Request(
                BASE + endpoint,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Magicscore-PFL-Collector/1.0",
                },
            )

            try:
                with urllib.request.urlopen(
                    req, timeout=options["timeout"]
                ) as response:
                    if response.status != 200:
                        raise CommandError(
                            f"{endpoint}: HTTP {response.status}"
                        )

                    raw = response.read(5_000_001)
                    fetched_at = timezone.now()

                if len(raw) > 5_000_000:
                    raise CommandError(
                        f"{endpoint}: response too large"
                    )

                payload = json.loads(raw)
                count = validate_payload(endpoint, payload)

            except Exception as exc:
                raise CommandError(
                    f"Collection aborted at {endpoint}: {exc}"
                ) from exc

            digest = hashlib.sha256(raw).hexdigest()

            previous = (
                ProviderRawSnapshot.objects.filter(
                    provider=provider,
                    endpoint=endpoint,
                )
                .order_by("-fetched_at", "-pk")
                .first()
            )

            if previous and previous.payload is not None:
                old_count = validate_payload(
                    endpoint, previous.payload
                )
                if count < old_count * 0.70:
                    raise CommandError(
                        f"{endpoint}: suspicious coverage drop "
                        f"{old_count} -> {count}"
                    )

            changed = (
                previous is None
                or previous.content_sha256 != digest
            )

            responses[endpoint] = {
                "capability": capability,
                "league": league,
                "payload": payload,
                "size": len(raw),
                "sha256": digest,
                "fetched_at": fetched_at,
                "changed": changed,
                "count": count,
            }

            if capability == "fixtures":
                for tour in payload["tours"]:
                    for event in tour.get("matches") or []:
                        eid = str(event["matchId"])
                        if eid in all_events:
                            raise CommandError(
                                f"Duplicate global matchId {eid}"
                            )
                        all_events[eid] = event

            self.stdout.write(
                f"{endpoint:26} items={count:4} "
                f"changed={changed}"
            )

        # Compare current source with existing canonical identities.
        # Diagnostics ONLY. Never overwrite a canonical match.
        findings = []
        links = (
            ProviderMatchLink.objects.filter(
                provider=provider,
                is_safe=True,
            )
            .select_related("match")
        )

        for link in links.iterator(chunk_size=500):
            event = all_events.get(link.external_match_id)

            if event is None:
                findings.append({
                    "pfl_id": link.external_match_id,
                    "kind": "MISSING_FROM_CURRENT_CALENDAR",
                })
                continue

            home_id = str(event["home"]["teamId"])
            away_id = str(event["away"]["teamId"])

            if (
                home_id != link.external_home_team_id
                or away_id != link.external_away_team_id
            ):
                findings.append({
                    "pfl_id": link.external_match_id,
                    "kind": "TEAM_IDENTITY_DRIFT",
                })
                continue

            kickoff = parse_kickoff(event)

            if kickoff is None:
                findings.append({
                    "pfl_id": link.external_match_id,
                    "kind": "KICKOFF_UNAVAILABLE",
                })
            else:
                delta = abs(
                    (
                        link.match.start_timestamp - kickoff
                    ).total_seconds()
                )
                if delta > 300:
                    findings.append({
                        "pfl_id": link.external_match_id,
                        "kind": "KICKOFF_DRIFT",
                        "delta_seconds": round(delta),
                    })

            score = event.get("score") or {}
            if score.get("finished") is True:
                if (
                    link.match.home_score is not None
                    and link.match.away_score is not None
                    and (
                        link.match.home_score != score.get("home")
                        or link.match.away_score != score.get("away")
                    )
                ):
                    findings.append({
                        "pfl_id": link.external_match_id,
                        "kind": "SCORE_DRIFT",
                        "pfl_score": [
                            score.get("home"),
                            score.get("away"),
                        ],
                        "canonical_score": [
                            link.match.home_score,
                            link.match.away_score,
                        ],
                    })

        self.stdout.write("\nPFL COLLECTION SUMMARY")
        self.stdout.write(f"Fixtures: {len(all_events)}")
        self.stdout.write(
            f"Changed endpoints: "
            f"{sum(x['changed'] for x in responses.values())}/6"
        )
        self.stdout.write(
            f"Existing-link drift findings: {len(findings)}"
        )

        for kind, count in Counter(
            x["kind"] for x in findings
        ).most_common():
            self.stdout.write(f"  {kind}: {count}")

        for item in findings[:15]:
            self.stdout.write(f"  REVIEW: {item}")

        report = {
            "provider": "pfl_official",
            "started_at": started.isoformat(),
            "endpoints": {
                endpoint: {
                    "item_count": item["count"],
                    "sha256": item["sha256"],
                    "changed": item["changed"],
                }
                for endpoint, item in responses.items()
            },
            "drift_findings": findings,
            "canonical_updates": 0,
            "match_link_updates": 0,
        }

        if not options["apply"]:
            self.stdout.write(
                "\nDRY RUN PASS — NO DATABASE WRITES"
            )
            return

        created = 0

        with transaction.atomic():
            # Serialize concurrent collectors and recheck last hash.
            locked = Provider.objects.select_for_update().get(
                pk=provider.pk
            )

            if locked.is_enabled:
                raise CommandError(
                    "Provider state changed during collection"
                )

            for capability in ("fixtures", "standings"):
                subset = [
                    (endpoint, item)
                    for endpoint, item in responses.items()
                    if item["capability"] == capability
                ]

                run = ProviderFetchRun.objects.create(
                    provider=locked,
                    capability=capability,
                    scope_key=f"pfl_official:{capability}",
                    scope={
                        "endpoints": [
                            endpoint for endpoint, _ in subset
                        ]
                    },
                    status="success",
                    started_at=started,
                    finished_at=timezone.now(),
                    request_count=len(subset),
                    success_count=len(subset),
                    empty_count=0,
                    error_count=0,
                    metadata={
                        "collector": "pfl_incremental_v1",
                        "drift_count": len(findings),
                    },
                )

                for endpoint, item in subset:
                    latest = (
                        ProviderRawSnapshot.objects.filter(
                            provider=locked,
                            endpoint=endpoint,
                        )
                        .order_by("-fetched_at", "-pk")
                        .first()
                    )

                    if (
                        latest is not None
                        and latest.content_sha256 == item["sha256"]
                    ):
                        continue

                    snapshot = ProviderRawSnapshot.objects.create(
                        provider=locked,
                        fetch_run=run,
                        capability=capability,
                        phase="unknown",
                        endpoint=endpoint,
                        request_key=f"pfl:{endpoint}",
                        fetched_at=item["fetched_at"],
                        http_status=200,
                        semantic_status="success",
                        payload=item["payload"],
                        payload_size_bytes=item["size"],
                        content_sha256=item["sha256"],
                        collector_version="pfl_incremental_v1",
                        schema_version="raw_v1",
                        metadata={
                            "official_source": True,
                            "league": item["league"],
                            "full_snapshot": True,
                            "no_canonical_mutations": True,
                            "drift_count": len(findings),
                        },
                    )

                    ProviderSnapshotCapability.objects.create(
                        snapshot=snapshot,
                        capability=capability,
                        semantic_status="success",
                        item_count=item["count"],
                    )

                    created += 1

        output_dir = Path("artifacts/provider_audits")
        output_dir.mkdir(parents=True, exist_ok=True)

        report_path = output_dir / (
            "pfl_collection_"
            + started.strftime("%Y%m%dT%H%M%SZ")
            + ".json"
        )

        report["new_snapshots"] = created
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"\nAPPLIED: new RAW snapshots={created}"
            )
        )
        self.stdout.write(f"Audit: {report_path}")
        self.stdout.write(
            "Canonical matches unchanged. Identity links unchanged."
        )
