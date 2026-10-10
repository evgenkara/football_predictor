from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from datetime import timedelta
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from provider_data.adapters.goal_api import (
    GoalApiClient,
    GoalApiConfigurationError,
    GoalApiNetworkError,
)
from provider_data.identity import touch_provider_identifier
from provider_data.models import (
    CollectionLane,
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderResolutionAudit,
    ProviderSnapshotCapability,
    ResolutionDecision,
    ResolutionMethod,
    SemanticStatus,
)
from provider_data.services.goal_quota import (
    GoalQuotaCoordinator,
    GoalQuotaDuplicate,
)
from provider_data.services.quota import QuotaDenied


PROVIDER_SLUG = "goal_api"
COLLECTOR_VERSION = "goal_api_fixture_collector_v1"
SCHEMA_VERSION = "goal_api_raw_v1"

DONE_STATUSES = {
    "FINISHED",
    "AFTER_ET",
    "AFTER_EXTRA_TIME",
    "AFTER_PENALTIES",
    "AFTER_PENALTY",
}

GENERIC_CLUB_TOKENS = {
    "fc",
    "cf",
    "cd",
    "ud",
    "ac",
    "sc",
    "afc",
}


def name_key(value: Any) -> str:
    value = str(value or "").strip().casefold()

    value = unicodedata.normalize("NFKD", value)
    value = "".join(
        c for c in value
        if not unicodedata.combining(c)
    )

    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)

    tokens = [
        token
        for token in value.split()
        if token not in GENERIC_CLUB_TOKENS
    ]

    return " ".join(tokens)


def parse_utc(value):
    if not value:
        return None

    dt = parse_datetime(str(value))

    if dt is None:
        return None

    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.utc)

    return dt


def int_or_none(value):
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def classify_response(response):
    status = response.status_code
    payload = response.payload

    if status == 429:
        return SemanticStatus.RATE_LIMITED

    if status in (401, 403):
        return SemanticStatus.FORBIDDEN

    if status < 200 or status >= 300:
        return SemanticStatus.ERROR

    if not isinstance(payload, dict):
        return SemanticStatus.ERROR

    if payload.get("success") is not True:
        return SemanticStatus.ERROR

    data = payload.get("data")

    if isinstance(data, list) and not data:
        return SemanticStatus.EMPTY

    return SemanticStatus.SUCCESS


class Command(BaseCommand):
    help = (
        "Collect GOAL API fixtures for one date into Provider Foundation."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            required=True,
            help="Fixture date YYYY-MM-DD.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
        )
        parser.add_argument(
            "--max-pages",
            type=int,
            default=20,
            help="Safety guard against unexpected pagination.",
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=1.05,
        )
        parser.add_argument(
            "--no-resolve",
            action="store_true",
            help="Store raw/provider identities but do not resolve matches.",
        )

    def handle(self, *args, **options):
        target_date = options["date"]
        limit = options["limit"]
        max_pages = options["max_pages"]
        sleep_seconds = options["sleep"]
        resolve = not options["no_resolve"]

        if limit < 1 or limit > 100:
            raise CommandError("--limit must be between 1 and 100")

        if max_pages < 1:
            raise CommandError("--max-pages must be >= 1")

        try:
            provider = Provider.objects.get(
                slug=PROVIDER_SLUG,
                is_enabled=True,
            )
        except Provider.DoesNotExist as exc:
            raise CommandError(
                "goal_api provider is not registered/enabled. "
                "Run: python manage.py bootstrap_goal_api"
            ) from exc

        try:
            client = GoalApiClient(
                base_url=provider.base_url,
            )
        except GoalApiConfigurationError as exc:
            raise CommandError(str(exc)) from exc

        quota = GoalQuotaCoordinator(provider)
        try:
            decision = quota.inspect(
                f"/fixtures/date/{target_date}",
                lane=CollectionLane.HISTORICAL,
            )
        except QuotaDenied as exc:
            raise CommandError(f"GOAL quota closed: {exc.reason}") from exc
        if not decision.allowed:
            raise CommandError(f"GOAL quota closed: {decision.reason}")

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=ProviderCapabilityCode.FIXTURES,
            scope_key=f"date:{target_date}",
            scope={
                "date": target_date,
                "limit": limit,
                "resolve": resolve,
            },
            status=FetchRunStatus.RUNNING,
            metadata={
                "collector_version": COLLECTOR_VERSION,
                "schema_version": SCHEMA_VERSION,
            },
        )

        counters = {
            "requests": 0,
            "success": 0,
            "empty": 0,
            "errors": 0,
            "fixture_rows": 0,
            "resolved": 0,
            "unresolved": 0,
            "reverse_exact": 0,
            "conflicts": 0,
        }

        try:
            offset = 0

            for page_no in range(max_pages):
                path = f"/fixtures/date/{target_date}"

                params = {
                    "limit": limit,
                    "offset": offset,
                }

                self.stdout.write(
                    f"GET page={page_no + 1} "
                    f"offset={offset} "
                    f"date={target_date}"
                )

                try:
                    response, receipt = quota.get(
                        client,
                        path,
                        params=params,
                        lane=CollectionLane.HISTORICAL,
                        source=COLLECTOR_VERSION,
                        metadata={"fetch_run_id": run.pk},
                    )
                except GoalQuotaDuplicate:
                    self.stdout.write("  already accounted in this UTC window")
                    break
                except QuotaDenied as exc:
                    run.error = f"quota:{exc.reason}"
                    break
                except GoalApiNetworkError as exc:
                    counters["requests"] += 1
                    counters["errors"] += 1
                    run.error = str(exc)
                    break

                counters["requests"] += 1

                semantic_status = classify_response(
                    response
                )

                snapshot = self.persist_snapshot(
                    provider=provider,
                    run=run,
                    response=response,
                    semantic_status=semantic_status,
                    target_date=target_date,
                    offset=offset,
                    reservation_id=receipt.reservation.pk,
                )

                if semantic_status == SemanticStatus.SUCCESS:
                    counters["success"] += 1
                elif semantic_status == SemanticStatus.EMPTY:
                    counters["empty"] += 1
                else:
                    counters["errors"] += 1

                if not response.success:
                    self.stderr.write(
                        self.style.ERROR(
                            f"HTTP/API failure: "
                            f"status={response.status_code} "
                            f"semantic={semantic_status}"
                        )
                    )
                    break

                payload = response.payload or {}
                rows = payload.get("data") or []

                if not isinstance(rows, list):
                    counters["errors"] += 1
                    self.stderr.write(
                        "GOAL payload data is not a list."
                    )
                    break

                counters["fixture_rows"] += len(rows)

                self.persist_snapshot_capabilities(
                    snapshot=snapshot,
                    rows=rows,
                    semantic_status=semantic_status,
                )

                for row in rows:
                    if not isinstance(row, dict):
                        continue

                    self.upsert_provider_identities(
                        provider=provider,
                        row=row,
                    )

                    if resolve:
                        result = self.resolve_fixture(
                            provider=provider,
                            snapshot=snapshot,
                            row=row,
                        )

                        counters[result] += 1

                pagination = payload.get("pagination") or {}

                has_more = bool(
                    pagination.get("hasMore")
                )

                total = pagination.get("total")

                self.stdout.write(
                    f"  rows={len(rows)} "
                    f"total={total} "
                    f"hasMore={has_more}"
                )

                if not has_more:
                    break

                if not rows:
                    break

                offset += limit

                if sleep_seconds > 0:
                    time.sleep(sleep_seconds)

            self.finish_run(
                run=run,
                counters=counters,
            )

        except Exception as exc:
            run.status = FetchRunStatus.FAILED
            run.finished_at = timezone.now()
            run.request_count = counters["requests"]
            run.success_count = counters["success"]
            run.empty_count = counters["empty"]
            run.error_count = counters["errors"] + 1
            run.error = str(exc)
            run.metadata = {
                **(run.metadata or {}),
                "counters": counters,
            }
            run.save()

            raise

        self.stdout.write("")
        self.stdout.write("=" * 110)
        self.stdout.write("GOAL API FIXTURE COLLECTION")
        self.stdout.write("=" * 110)

        for key, value in counters.items():
            self.stdout.write(
                f"{key:20} {value}"
            )

        self.stdout.write(
            f"{'run_id':20} {run.pk}"
        )
        self.stdout.write(
            f"{'status':20} {run.status}"
        )

    def persist_snapshot(
        self,
        *,
        provider,
        run,
        response,
        semantic_status,
        target_date,
        offset,
        reservation_id,
    ):
        raw = response.raw_body or b""

        sha256 = hashlib.sha256(raw).hexdigest()

        payload = (
            response.payload
            if isinstance(response.payload, (dict, list))
            else None
        )

        metadata = {
            "goal_source": (
                payload.get("source")
                if isinstance(payload, dict)
                else None
            ),
            "collection_mode": "date_fixture_inventory",
            "target_date": target_date,
            "offset": offset,
            "quota_reservation_id": reservation_id,
            "quota_cost_units": 1,
        }

        if isinstance(payload, dict):
            metadata["pagination"] = (
                payload.get("pagination") or {}
            )

        return ProviderRawSnapshot.objects.create(
            provider=provider,
            fetch_run=run,
            capability=ProviderCapabilityCode.FIXTURES,
            phase=ObservationPhase.UNKNOWN,
            endpoint=response.path,
            request_key=(
                f"date:{target_date}:"
                f"offset:{offset}"
            ),
            request_params=response.params,
            fetched_at=timezone.now(),
            http_status=response.status_code,
            semantic_status=semantic_status,
            payload=payload,
            payload_size_bytes=len(raw),
            content_sha256=sha256,
            response_headers=response.headers,
            collector_version=COLLECTOR_VERSION,
            schema_version=SCHEMA_VERSION,
            metadata=metadata,
        )

    def persist_snapshot_capabilities(
        self,
        *,
        snapshot,
        rows,
        semantic_status,
    ):
        fixture_count = len(rows)

        result_count = sum(
            1
            for row in rows
            if str(
                row.get("matchStatus") or ""
            ).upper() in DONE_STATUSES
        )

        formation_count = sum(
            1
            for row in rows
            if row.get("homeTeamSystem")
            and row.get("awayTeamSystem")
        )

        ProviderSnapshotCapability.objects.create(
            snapshot=snapshot,
            capability=ProviderCapabilityCode.FIXTURES,
            semantic_status=semantic_status,
            item_count=fixture_count,
            quality_score=(
                1.0 if fixture_count else 0.0
            ),
            metadata={
                "formation_both_count": formation_count,
                "formation_both_ratio": (
                    formation_count / fixture_count
                    if fixture_count
                    else 0.0
                ),
            },
        )

        ProviderSnapshotCapability.objects.create(
            snapshot=snapshot,
            capability=ProviderCapabilityCode.RESULTS,
            semantic_status=(
                SemanticStatus.SUCCESS
                if result_count
                else SemanticStatus.EMPTY
            ),
            item_count=result_count,
            quality_score=(
                result_count / fixture_count
                if fixture_count
                else 0.0
            ),
            metadata={
                "source": "fixture_rows",
            },
        )

    def upsert_provider_identities(
        self,
        *,
        provider,
        row,
    ):
        now = timezone.now()

        league_id = str(
            row.get("leagueId") or ""
        ).strip()

        league_year = str(
            row.get("leagueYear") or ""
        ).strip()

        self.touch_entity(
            provider=provider,
            entity_type=ProviderEntityType.MATCH,
            external_id=row.get("id"),
            external_name=(
                f"{row.get('homeTeamName') or ''} - "
                f"{row.get('awayTeamName') or ''}"
            ).strip(" -"),
            parent_external_id=league_id,
            evidence={
                "apiId": row.get("apiId"),
                "kickoffUtc": row.get("kickoffUtc"),
                "matchDate": row.get("matchDate"),
                "matchStatus": row.get("matchStatus"),
            },
            now=now,
        )

        self.touch_entity(
            provider=provider,
            entity_type=ProviderEntityType.TEAM,
            external_id=row.get("homeTeamId"),
            external_name=(
                (row.get("homeTeam") or {}).get("name")
                or row.get("homeTeamName")
                or ""
            ),
            parent_external_id=league_id,
            evidence={
                "side": "home",
                "badge": row.get("teamHomeBadge"),
                "countryId": row.get("countryId"),
                "countryName": row.get("countryName"),
            },
            now=now,
        )

        self.touch_entity(
            provider=provider,
            entity_type=ProviderEntityType.TEAM,
            external_id=row.get("awayTeamId"),
            external_name=(
                (row.get("awayTeam") or {}).get("name")
                or row.get("awayTeamName")
                or ""
            ),
            parent_external_id=league_id,
            evidence={
                "side": "away",
                "badge": row.get("teamAwayBadge"),
                "countryId": row.get("countryId"),
                "countryName": row.get("countryName"),
            },
            now=now,
        )

        self.touch_entity(
            provider=provider,
            entity_type=ProviderEntityType.TOURNAMENT,
            external_id=league_id,
            external_name=row.get("leagueName"),
            parent_external_id=str(
                row.get("countryId") or ""
            ),
            evidence={
                "leagueYear": league_year,
                "logo": row.get("leagueLogo"),
                "countryName": row.get("countryName"),
            },
            now=now,
        )

        if league_id and league_year:
            self.touch_entity(
                provider=provider,
                entity_type=ProviderEntityType.SEASON,
                external_id=(
                    f"{league_id}:{league_year}"
                ),
                external_name=league_year,
                parent_external_id=league_id,
                evidence={
                    "synthetic_composite": True,
                    "leagueId": league_id,
                    "leagueYear": league_year,
                },
                now=now,
            )

    def touch_entity(
        self,
        *,
        provider,
        entity_type,
        external_id,
        external_name="",
        parent_external_id="",
        evidence=None,
        now,
    ):
        external_id = str(
            external_id or ""
        ).strip()

        if not external_id:
            return None

        link, created = (
            ProviderEntityLink.objects.get_or_create(
                provider=provider,
                entity_type=entity_type,
                external_id=external_id,
                defaults={
                    "external_name": str(
                        external_name or ""
                    ),
                    "parent_external_id": str(
                        parent_external_id or ""
                    ),
                    "decision": (
                        ResolutionDecision.UNRESOLVED
                    ),
                    "evidence": evidence or {},
                    "first_seen_at": now,
                    "last_seen_at": now,
                },
            )
        )

        if created:
            self.touch_identifiers(
                link=link,
                evidence=evidence or {},
                now=now,
            )
            return link

        changed = []

        name = str(external_name or "")
        parent = str(parent_external_id or "")

        if name and link.external_name != name:
            link.external_name = name
            changed.append("external_name")

        if (
            parent
            and link.parent_external_id != parent
        ):
            link.parent_external_id = parent
            changed.append("parent_external_id")

        merged = {
            **(link.evidence or {}),
            **(evidence or {}),
        }

        if merged != (link.evidence or {}):
            link.evidence = merged
            changed.append("evidence")

        link.last_seen_at = now
        changed.append("last_seen_at")

        link.save(update_fields=changed)

        self.touch_identifiers(
            link=link,
            evidence=evidence or {},
            now=now,
        )

        return link

    def touch_identifiers(
        self,
        *,
        link,
        evidence,
        now,
    ):
        result = touch_provider_identifier(
            link,
            "goal_internal_id",
            link.external_id,
            is_primary=True,
            seen_at=now,
            metadata={
                "source": "goal_api_fixture",
            },
        )

        if result.status == "collision":
            self.stderr.write(
                self.style.ERROR(
                    "IDENTIFIER COLLISION "
                    f"{link.entity_type} "
                    f"goal_internal_id={link.external_id}"
                )
            )

        api_id = (evidence or {}).get("apiId")

        if api_id not in (None, ""):
            result = touch_provider_identifier(
                link,
                "api_id",
                api_id,
                seen_at=now,
                metadata={
                    "source": "goal_api_fixture",
                },
            )

            if result.status == "collision":
                self.stderr.write(
                    self.style.ERROR(
                        "IDENTIFIER COLLISION "
                        f"{link.entity_type} "
                        f"api_id={api_id}"
                    )
                )

    @transaction.atomic
    def resolve_fixture(
        self,
        *,
        provider,
        snapshot,
        row,
    ):
        external_id = str(
            row.get("id") or ""
        ).strip()

        kickoff = parse_utc(
            row.get("kickoffUtc")
        )

        home_name = str(
            row.get("homeTeamName") or ""
        )
        away_name = str(
            row.get("awayTeamName") or ""
        )

        if (
            not external_id
            or kickoff is None
            or not home_name
            or not away_name
        ):
            self.audit_unresolved(
                provider=provider,
                snapshot=snapshot,
                external_id=external_id,
                label=f"{home_name} - {away_name}",
                evidence={
                    "reason": "missing_identity_fields",
                    "kickoffUtc": row.get("kickoffUtc"),
                },
            )
            return "unresolved"

        candidates = list(
            Match.objects
            .select_related(
                "home_team",
                "away_team",
                "tournament",
                "season",
            )
            .filter(
                start_timestamp__gte=(
                    kickoff - timedelta(minutes=10)
                ),
                start_timestamp__lte=(
                    kickoff + timedelta(minutes=10)
                ),
            )
        )

        source_home = name_key(home_name)
        source_away = name_key(away_name)

        direct = []
        reverse = []

        for candidate in candidates:
            cand_home = name_key(
                candidate.home_team.name
            )
            cand_away = name_key(
                candidate.away_team.name
            )

            if (
                source_home == cand_home
                and source_away == cand_away
            ):
                direct.append(candidate)

            if (
                source_home == cand_away
                and source_away == cand_home
            ):
                reverse.append(candidate)

        if len(direct) != 1:
            reason = "no_exact_direct_match"

            if len(direct) > 1:
                reason = "multiple_exact_direct_matches"

            if reverse:
                reason = "reverse_exact_match"

            self.audit_unresolved(
                provider=provider,
                snapshot=snapshot,
                external_id=external_id,
                label=f"{home_name} - {away_name}",
                evidence={
                    "reason": reason,
                    "kickoffUtc": row.get("kickoffUtc"),
                    "candidate_count": len(candidates),
                    "direct_exact_count": len(direct),
                    "reverse_exact_count": len(reverse),
                    "apiId": row.get("apiId"),
                },
                candidate=(
                    reverse[0]
                    if len(reverse) == 1
                    else None
                ),
                decision=(
                    ResolutionDecision.AMBIGUOUS
                    if reverse or len(direct) > 1
                    else ResolutionDecision.UNRESOLVED
                ),
            )

            if reverse:
                return "reverse_exact"

            return "unresolved"

        match = direct[0]

        delta = int(
            (
                match.start_timestamp
                - kickoff
            ).total_seconds()
        )

        existing = (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                external_match_id=external_id,
            )
            .first()
        )

        evidence = {
            "resolver_version": "goal_exact_v1",
            "apiId": row.get("apiId"),
            "source_home_key": source_home,
            "source_away_key": source_away,
            "canonical_home_key": name_key(
                match.home_team.name
            ),
            "canonical_away_key": name_key(
                match.away_team.name
            ),
            "leagueId": row.get("leagueId"),
            "leagueName": row.get("leagueName"),
            "leagueYear": row.get("leagueYear"),
            "fixture_formation": {
                "home": row.get("homeTeamSystem"),
                "away": row.get("awayTeamSystem"),
            },
        }

        if existing and existing.match_id != match.pk:
            self.audit_unresolved(
                provider=provider,
                snapshot=snapshot,
                external_id=external_id,
                label=f"{home_name} - {away_name}",
                evidence={
                    **evidence,
                    "reason": "existing_link_conflict",
                    "existing_match_id": existing.match_id,
                    "new_candidate_match_id": match.pk,
                },
                candidate=match,
                decision=ResolutionDecision.AMBIGUOUS,
            )
            return "conflicts"

        defaults = {
            "external_home_team_id": str(
                row.get("homeTeamId") or ""
            ),
            "external_away_team_id": str(
                row.get("awayTeamId") or ""
            ),
            "external_tournament_id": str(
                row.get("leagueId") or ""
            ),
            "external_home_name": home_name,
            "external_away_name": away_name,
            "source_kickoff": kickoff,
            "source_home_score": int_or_none(
                row.get("homeTeamScore")
            ),
            "source_away_score": int_or_none(
                row.get("awayTeamScore")
            ),
            "resolution_method": (
                ResolutionMethod.EXACT
            ),
            "confidence": 1.0,
            "direct_score": 1.0,
            "reverse_score": 0.0,
            "margin": 1.0,
            "kickoff_delta_seconds": delta,
            "is_safe": True,
            "evidence": evidence,
            "last_seen_at": timezone.now(),
        }

        if existing:
            verified = existing.is_verified

            for field, value in defaults.items():
                setattr(existing, field, value)

            # Never downgrade manual verification.
            existing.is_verified = verified
            existing.save()

            match_link = existing
        else:
            match_link = ProviderMatchLink.objects.create(
                provider=provider,
                match=match,
                external_match_id=external_id,
                is_verified=False,
                **defaults,
            )

        self.bind_entity(
            provider=provider,
            entity_type=ProviderEntityType.MATCH,
            external_id=external_id,
            canonical_object=match,
            evidence={
                "via": "goal_exact_fixture_resolution",
                "apiId": row.get("apiId"),
            },
        )

        self.bind_entity(
            provider=provider,
            entity_type=ProviderEntityType.TEAM,
            external_id=row.get("homeTeamId"),
            canonical_object=match.home_team,
            evidence={
                "via": "resolved_match",
                "side": "home",
            },
        )

        self.bind_entity(
            provider=provider,
            entity_type=ProviderEntityType.TEAM,
            external_id=row.get("awayTeamId"),
            canonical_object=match.away_team,
            evidence={
                "via": "resolved_match",
                "side": "away",
            },
        )

        self.bind_entity(
            provider=provider,
            entity_type=ProviderEntityType.TOURNAMENT,
            external_id=row.get("leagueId"),
            canonical_object=match.tournament,
            evidence={
                "via": "resolved_match",
                "leagueName": row.get("leagueName"),
            },
        )

        league_id = str(
            row.get("leagueId") or ""
        )
        league_year = str(
            row.get("leagueYear") or ""
        )

        if league_id and league_year:
            self.bind_entity(
                provider=provider,
                entity_type=ProviderEntityType.SEASON,
                external_id=(
                    f"{league_id}:{league_year}"
                ),
                canonical_object=match.season,
                evidence={
                    "via": "resolved_match",
                    "synthetic_composite": True,
                },
            )

        ProviderResolutionAudit.objects.create(
            provider=provider,
            snapshot=snapshot,
            entity_type=ProviderEntityType.MATCH,
            external_id=external_id,
            external_name=(
                f"{home_name} - {away_name}"
            ),
            candidate_content_type=(
                ContentType.objects.get_for_model(
                    match,
                    for_concrete_model=False,
                )
            ),
            candidate_object_id=match.pk,
            candidate_label=str(match),
            decision=ResolutionDecision.ACCEPTED,
            resolution_method=ResolutionMethod.EXACT,
            score=1.0,
            direct_score=1.0,
            reverse_score=0.0,
            margin=1.0,
            kickoff_delta_seconds=delta,
            evidence=evidence,
        )

        return "resolved"

    def bind_entity(
        self,
        *,
        provider,
        entity_type,
        external_id,
        canonical_object,
        evidence,
    ):
        external_id = str(
            external_id or ""
        ).strip()

        if not external_id:
            return

        link = ProviderEntityLink.objects.filter(
            provider=provider,
            entity_type=entity_type,
            external_id=external_id,
        ).first()

        if link is None:
            return

        ct = ContentType.objects.get_for_model(
            canonical_object,
            for_concrete_model=False,
        )

        # Never silently remap an accepted entity.
        if (
            link.canonical_content_type_id
            and (
                link.canonical_content_type_id != ct.pk
                or link.canonical_object_id
                != canonical_object.pk
            )
        ):
            merged = {
                **(link.evidence or {}),
                "binding_conflict": {
                    "new_content_type_id": ct.pk,
                    "new_object_id": canonical_object.pk,
                },
            }
            link.evidence = merged
            link.last_seen_at = timezone.now()
            link.save(
                update_fields=[
                    "evidence",
                    "last_seen_at",
                ]
            )
            return

        link.canonical_content_type = ct
        link.canonical_object_id = canonical_object.pk
        link.decision = ResolutionDecision.ACCEPTED
        link.resolution_method = ResolutionMethod.EXACT
        link.confidence = 1.0
        link.evidence = {
            **(link.evidence or {}),
            **evidence,
        }
        link.last_seen_at = timezone.now()

        link.save(
            update_fields=[
                "canonical_content_type",
                "canonical_object_id",
                "decision",
                "resolution_method",
                "confidence",
                "evidence",
                "last_seen_at",
            ]
        )

    def audit_unresolved(
        self,
        *,
        provider,
        snapshot,
        external_id,
        label,
        evidence,
        candidate=None,
        decision=ResolutionDecision.UNRESOLVED,
    ):
        kwargs = {}

        if candidate is not None:
            kwargs.update({
                "candidate_content_type": (
                    ContentType.objects.get_for_model(
                        candidate,
                        for_concrete_model=False,
                    )
                ),
                "candidate_object_id": candidate.pk,
                "candidate_label": str(candidate),
                "kickoff_delta_seconds": (
                    int(
                        (
                            candidate.start_timestamp
                            - parse_utc(
                                evidence.get(
                                    "kickoffUtc"
                                )
                            )
                        ).total_seconds()
                    )
                    if parse_utc(
                        evidence.get("kickoffUtc")
                    )
                    else None
                ),
            })

        ProviderResolutionAudit.objects.create(
            provider=provider,
            snapshot=snapshot,
            entity_type=ProviderEntityType.MATCH,
            external_id=str(external_id or ""),
            external_name=label,
            decision=decision,
            resolution_method="",
            score=0.0,
            direct_score=0.0,
            reverse_score=(
                1.0
                if evidence.get(
                    "reverse_exact_count", 0
                )
                else 0.0
            ),
            margin=0.0,
            evidence=evidence,
            **kwargs,
        )

    def finish_run(
        self,
        *,
        run,
        counters,
    ):
        if counters["errors"] == 0:
            status = FetchRunStatus.SUCCESS
        elif counters["success"] > 0:
            status = FetchRunStatus.PARTIAL
        else:
            status = FetchRunStatus.FAILED

        run.status = status
        run.finished_at = timezone.now()
        run.request_count = counters["requests"]
        run.success_count = counters["success"]
        run.empty_count = counters["empty"]
        run.error_count = counters["errors"]
        run.metadata = {
            **(run.metadata or {}),
            "counters": counters,
        }
        run.save()
