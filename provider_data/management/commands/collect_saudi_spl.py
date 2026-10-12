from collections import Counter
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from football.models import Match, Team

from provider_data.adapters.saudi_spl import (
    SaudiSplClient,
    clean_headers,
    parse_kickoff,
    sha256,
    similarity,
)

from provider_data.models import (
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode as C,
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


class Command(BaseCommand):
    help = (
        "Collect official Saudi SPL Fantasy "
        "bootstrap + fixtures."
    )

    def handle(self, *args, **opts):
        provider = Provider.objects.get(
            slug="saudi_spl_fantasy"
        )

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=C.FIXTURES,
            scope_key="saudi_spl:foundation",
            scope={
                "source":
                    "official_fantasy_api",
            },
        )

        client = SaudiSplClient()

        try:
            bootstrap_r = client.bootstrap()
            fixtures_r = client.fixtures()

            bootstrap = client.json(
                bootstrap_r
            )

            fixtures = client.json(
                fixtures_r
            )

            bootstrap_snapshot = (
                self.store_snapshot(
                    provider=provider,
                    run=run,
                    endpoint=(
                        "/bootstrap-static/"
                    ),
                    request_key=(
                        "bootstrap-static"
                    ),
                    capability=(
                        C.PLAYER_IDENTITY
                    ),
                    response=bootstrap_r,
                    payload=bootstrap,
                    schema_version=(
                        "saudi_spl_bootstrap_v1"
                    ),
                )
            )

            fixtures_snapshot = (
                self.store_snapshot(
                    provider=provider,
                    run=run,
                    endpoint="/fixtures/",
                    request_key="fixtures",
                    capability=C.FIXTURES,
                    response=fixtures_r,
                    payload=fixtures,
                    schema_version=(
                        "saudi_spl_fixtures_v1"
                    ),
                )
            )

            self.snapshot_caps(
                bootstrap_snapshot,
                {
                    C.TEAM_IDENTITY:
                        len(
                            bootstrap.get(
                                "teams",
                                [],
                            )
                        ),
                    C.PLAYER_IDENTITY:
                        len(
                            bootstrap.get(
                                "elements",
                                [],
                            )
                        ),
                },
            )

            self.snapshot_caps(
                fixtures_snapshot,
                {
                    C.FIXTURES:
                        len(fixtures),
                    C.RESULTS:
                        sum(
                            1
                            for f in fixtures
                            if f.get(
                                "finished"
                            )
                        ),
                    C.PLAYER_MATCH_STATS:
                        sum(
                            1
                            for f in fixtures
                            if f.get("stats")
                        ),
                },
            )

            team_map = self.import_teams(
                provider,
                bootstrap,
            )

            player_count = (
                self.import_players(
                    provider,
                    bootstrap,
                )
            )

            resolution = (
                self.resolve_fixtures(
                    provider=provider,
                    snapshot=(
                        fixtures_snapshot
                    ),
                    fixtures=fixtures,
                    teams=team_map,
                )
            )

            run.request_count = 2
            run.success_count = 2
            run.status = (
                FetchRunStatus.SUCCESS
            )
            run.finished_at = (
                timezone.now()
            )

            run.metadata = {
                "teams":
                    len(team_map),

                "players":
                    player_count,

                "fixtures":
                    len(fixtures),

                "resolution":
                    dict(resolution),
            }

            run.save(
                update_fields=[
                    "request_count",
                    "success_count",
                    "status",
                    "finished_at",
                    "metadata",
                ]
            )

            self.report(
                bootstrap,
                fixtures,
                resolution,
            )

        except Exception as exc:
            run.status = (
                FetchRunStatus.FAILED
            )
            run.error_count = 1
            run.error = str(exc)
            run.finished_at = (
                timezone.now()
            )

            run.save(
                update_fields=[
                    "status",
                    "error_count",
                    "error",
                    "finished_at",
                ]
            )

            raise

    def store_snapshot(
        self,
        *,
        provider,
        run,
        endpoint,
        request_key,
        capability,
        response,
        payload,
        schema_version,
    ):
        digest = sha256(
            response.content
        )

        existing = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key=request_key,
                content_sha256=digest,
            )
            .first()
        )

        if existing:
            return existing

        return (
            ProviderRawSnapshot.objects
            .create(
                provider=provider,
                fetch_run=run,
                capability=capability,
                phase=(
                    ObservationPhase.UNKNOWN
                ),
                endpoint=endpoint,
                request_key=request_key,
                fetched_at=timezone.now(),
                http_status=(
                    response.status_code
                ),
                semantic_status=(
                    SemanticStatus.SUCCESS
                ),
                payload=payload,
                payload_size_bytes=(
                    len(response.content)
                ),
                content_sha256=digest,
                response_headers=(
                    clean_headers(response)
                ),
                collector_version=(
                    "saudi_spl_live_v1"
                ),
                schema_version=(
                    schema_version
                ),
            )
        )

    def snapshot_caps(
        self,
        snapshot,
        mapping,
    ):
        for capability, count in (
            mapping.items()
        ):
            ProviderSnapshotCapability.objects.update_or_create(
                snapshot=snapshot,
                capability=capability,
                defaults={
                    "semantic_status":
                        SemanticStatus.SUCCESS,
                    "item_count":
                        count,
                    "quality_score":
                        1.0,
                },
            )

    def import_teams(
        self,
        provider,
        bootstrap,
    ):
        result = {}

        for team in (
            bootstrap.get("teams")
            or []
        ):
            external_id = str(
                team.get("id")
            )

            if not external_id:
                continue

            result[
                int(team["id"])
            ] = team

            link, created = (
                ProviderEntityLink.objects
                .get_or_create(
                    provider=provider,
                    entity_type=(
                        ProviderEntityType.TEAM
                    ),
                    external_id=external_id,
                    defaults={
                        "external_name":
                            team.get(
                                "name",
                                "",
                            ),
                        "decision":
                            ResolutionDecision.UNRESOLVED,
                        "evidence": {
                            "opta_code":
                                team.get(
                                    "code"
                                ),
                        },
                    },
                )
            )

            evidence = (
                link.evidence or {}
            )

            evidence[
                "opta_code"
            ] = team.get("code")

            link.external_name = (
                team.get("name")
                or ""
            )

            link.evidence = evidence
            link.last_seen_at = (
                timezone.now()
            )

            link.save(
                update_fields=[
                    "external_name",
                    "evidence",
                    "last_seen_at",
                    "updated_at",
                ]
            )

        return result

    def import_players(
        self,
        provider,
        bootstrap,
    ):
        count = 0

        for player in (
            bootstrap.get("elements")
            or []
        ):
            external_id = str(
                player.get("id")
            )

            if not external_id:
                continue

            count += 1

            name = (
                player.get("known_name")
                or player.get("web_name")
                or " ".join(
                    x
                    for x in [
                        player.get(
                            "first_name"
                        ),
                        player.get(
                            "second_name"
                        ),
                    ]
                    if x
                )
            )

            link, created = (
                ProviderEntityLink.objects
                .get_or_create(
                    provider=provider,
                    entity_type=(
                        ProviderEntityType.PLAYER
                    ),
                    external_id=external_id,
                    defaults={
                        "external_name":
                            name,
                        "decision":
                            ResolutionDecision.UNRESOLVED,
                    },
                )
            )

            evidence = (
                link.evidence or {}
            )

            evidence.update({
                "code":
                    player.get("code"),

                "opta_code":
                    player.get(
                        "opta_code"
                    ),

                "team":
                    player.get("team"),

                "team_code":
                    player.get(
                        "team_code"
                    ),
            })

            link.external_name = name
            link.evidence = evidence
            link.last_seen_at = (
                timezone.now()
            )

            link.save(
                update_fields=[
                    "external_name",
                    "evidence",
                    "last_seen_at",
                    "updated_at",
                ]
            )

        return count

    def resolve_fixtures(
        self,
        *,
        provider,
        snapshot,
        fixtures,
        teams,
    ):
        board = Counter()

        for fixture in fixtures:
            external_id = str(
                fixture.get("id")
            )

            if not external_id:
                board[
                    "NO_EXTERNAL_ID"
                ] += 1
                continue

            home = teams.get(
                fixture.get("team_h"),
                {},
            )

            away = teams.get(
                fixture.get("team_a"),
                {},
            )

            home_name = (
                home.get("name")
                or ""
            )

            away_name = (
                away.get("name")
                or ""
            )

            kickoff = parse_kickoff(
                fixture.get(
                    "kickoff_time"
                )
            )

            self.ensure_match_identity(
                provider=provider,
                fixture=fixture,
                home_name=home_name,
                away_name=away_name,
                kickoff=kickoff,
            )

            if kickoff is None:
                board[
                    "NO_KICKOFF"
                ] += 1
                continue

            existing = (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    external_match_id=(
                        external_id
                    ),
                    is_safe=True,
                )
                .first()
            )

            if existing:
                existing.last_seen_at = (
                    timezone.now()
                )

                existing.save(
                    update_fields=[
                        "last_seen_at",
                        "updated_at",
                    ]
                )

                board[
                    "KNOWN_LINK"
                ] += 1
                continue

            candidates = list(
                Match.objects
                .filter(
                    start_timestamp__gte=(
                        kickoff
                        - timedelta(
                            minutes=90
                        )
                    ),
                    start_timestamp__lte=(
                        kickoff
                        + timedelta(
                            minutes=90
                        )
                    ),
                )
                .select_related(
                    "home_team",
                    "away_team",
                    "tournament",
                )
            )

            scored = []

            for match in candidates:
                direct = (
                    similarity(
                        home_name,
                        match.home_team.name,
                    )
                    +
                    similarity(
                        away_name,
                        match.away_team.name,
                    )
                ) / 2

                reverse = (
                    similarity(
                        home_name,
                        match.away_team.name,
                    )
                    +
                    similarity(
                        away_name,
                        match.home_team.name,
                    )
                ) / 2

                delta = abs(
                    (
                        match.start_timestamp
                        - kickoff
                    ).total_seconds()
                )

                scored.append({
                    "match": match,
                    "direct": direct,
                    "reverse": reverse,
                    "score": max(
                        direct,
                        reverse,
                    ),
                    "delta": delta,
                })

            scored.sort(
                key=lambda x: (
                    -x["score"],
                    x["delta"],
                )
            )

            if not scored:
                board[
                    "NO_CANDIDATE"
                ] += 1
                continue

            best = scored[0]

            second = (
                scored[1]["score"]
                if len(scored) > 1
                else 0.0
            )

            margin = (
                best["score"]
                - second
            )

            reversed_signal = (
                best["reverse"]
                >= 0.75
                and best["reverse"]
                > best["direct"]
                + 0.10
            )

            exact = (
                best["direct"]
                >= 0.97
                and best["delta"]
                <= 1800
                and not reversed_signal
            )

            fuzzy = (
                best["direct"]
                >= 0.70
                and margin >= 0.05
                and best["delta"]
                <= 3600
                and not reversed_signal
            )

            if not (
                exact
                or fuzzy
            ):
                board[
                    (
                        "REVERSED"
                        if reversed_signal
                        else "AMBIGUOUS"
                    )
                ] += 1

                continue

            match = best["match"]

            method = (
                ResolutionMethod.EXACT
                if exact
                else ResolutionMethod.FUZZY
            )

            ProviderMatchLink.objects.update_or_create(
                provider=provider,
                external_match_id=(
                    external_id
                ),
                defaults={
                    "match":
                        match,

                    "external_home_team_id":
                        str(
                            fixture.get(
                                "team_h"
                            )
                            or ""
                        ),

                    "external_away_team_id":
                        str(
                            fixture.get(
                                "team_a"
                            )
                            or ""
                        ),

                    "external_home_name":
                        home_name,

                    "external_away_name":
                        away_name,

                    "source_kickoff":
                        kickoff,

                    "source_home_score":
                        fixture.get(
                            "team_h_score"
                        ),

                    "source_away_score":
                        fixture.get(
                            "team_a_score"
                        ),

                    "resolution_method":
                        method,

                    "confidence":
                        best["direct"],

                    "direct_score":
                        best["direct"],

                    "reverse_score":
                        best["reverse"],

                    "margin":
                        margin,

                    "kickoff_delta_seconds":
                        round(
                            (
                                match.start_timestamp
                                - kickoff
                            ).total_seconds()
                        ),

                    "is_safe":
                        True,

                    "is_verified":
                        False,

                    "evidence": {
                        "fixture_code":
                            fixture.get(
                                "code"
                            ),

                        "home_opta_code":
                            home.get(
                                "code"
                            ),

                        "away_opta_code":
                            away.get(
                                "code"
                            ),
                    },
                },
            )

            self.accept_team(
                provider,
                fixture.get("team_h"),
                home,
                match.home_team,
                method,
                best["direct"],
            )

            self.accept_team(
                provider,
                fixture.get("team_a"),
                away,
                match.away_team,
                method,
                best["direct"],
            )

            self.accept_match_entity(
                provider,
                external_id,
                home_name,
                away_name,
                match,
                method,
                best["direct"],
            )

            self.audit(
                provider,
                snapshot,
                external_id,
                home_name,
                away_name,
                match,
                method,
                best,
                margin,
            )

            board[
                "EXACT"
                if exact
                else "FUZZY_SAFE"
            ] += 1

        return board

    def ensure_match_identity(
        self,
        *,
        provider,
        fixture,
        home_name,
        away_name,
        kickoff,
    ):
        external_id = str(
            fixture.get("id") or ""
        )

        if not external_id:
            return

        obj, created = (
            ProviderEntityLink.objects
            .get_or_create(
                provider=provider,
                entity_type=(
                    ProviderEntityType.MATCH
                ),
                external_id=external_id,
                defaults={
                    "external_name": (
                        f"{home_name} - "
                        f"{away_name}"
                    ),
                    "decision": (
                        ResolutionDecision.UNRESOLVED
                    ),
                    "evidence": {
                        "fixture_code": (
                            fixture.get("code")
                        ),
                        "team_h": (
                            fixture.get("team_h")
                        ),
                        "team_a": (
                            fixture.get("team_a")
                        ),
                        "kickoff_time": (
                            fixture.get(
                                "kickoff_time"
                            )
                        ),
                    },
                },
            )
        )

        evidence = (
            obj.evidence or {}
        )

        evidence.update({
            "fixture_code":
                fixture.get("code"),

            "team_h":
                fixture.get("team_h"),

            "team_a":
                fixture.get("team_a"),

            "kickoff_time":
                fixture.get(
                    "kickoff_time"
                ),
        })

        obj.external_name = (
            f"{home_name} - {away_name}"
        )

        obj.evidence = evidence
        obj.last_seen_at = (
            timezone.now()
        )

        update_fields = [
            "external_name",
            "evidence",
            "last_seen_at",
            "updated_at",
        ]

        # Never downgrade an already accepted identity.
        if (
            obj.decision
            != ResolutionDecision.ACCEPTED
        ):
            obj.decision = (
                ResolutionDecision.UNRESOLVED
            )

            update_fields.append(
                "decision"
            )

        obj.save(
            update_fields=update_fields
        )


    def accept_team(
        self,
        provider,
        external_id,
        raw,
        team,
        method,
        confidence,
    ):
        if not external_id:
            return

        ct = (
            ContentType.objects
            .get_for_model(team)
        )

        ProviderEntityLink.objects.update_or_create(
            provider=provider,
            entity_type=(
                ProviderEntityType.TEAM
            ),
            external_id=str(
                external_id
            ),
            defaults={
                "external_name":
                    raw.get(
                        "name",
                        "",
                    ),
                "canonical_content_type":
                    ct,
                "canonical_object_id":
                    team.id,
                "decision":
                    ResolutionDecision.ACCEPTED,
                "resolution_method":
                    method,
                "confidence":
                    confidence,
                "evidence": {
                    "opta_code":
                        raw.get("code"),
                },
                "last_seen_at":
                    timezone.now(),
            },
        )

    def accept_match_entity(
        self,
        provider,
        external_id,
        home,
        away,
        match,
        method,
        confidence,
    ):
        ct = (
            ContentType.objects
            .get_for_model(match)
        )

        ProviderEntityLink.objects.update_or_create(
            provider=provider,
            entity_type=(
                ProviderEntityType.MATCH
            ),
            external_id=external_id,
            defaults={
                "external_name":
                    f"{home} - {away}",
                "canonical_content_type":
                    ct,
                "canonical_object_id":
                    match.id,
                "decision":
                    ResolutionDecision.ACCEPTED,
                "resolution_method":
                    method,
                "confidence":
                    confidence,
                "last_seen_at":
                    timezone.now(),
            },
        )

    def audit(
        self,
        provider,
        snapshot,
        external_id,
        home,
        away,
        match,
        method,
        best,
        margin,
    ):
        ct = (
            ContentType.objects
            .get_for_model(match)
        )

        ProviderResolutionAudit.objects.create(
            provider=provider,
            snapshot=snapshot,
            entity_type=(
                ProviderEntityType.MATCH
            ),
            external_id=(
                external_id
            ),
            external_name=(
                f"{home} - {away}"
            ),
            candidate_content_type=ct,
            candidate_object_id=(
                match.id
            ),
            candidate_label=(
                str(match)
            ),
            decision=(
                ResolutionDecision.ACCEPTED
            ),
            resolution_method=method,
            score=best["score"],
            direct_score=(
                best["direct"]
            ),
            reverse_score=(
                best["reverse"]
            ),
            margin=margin,
            kickoff_delta_seconds=(
                round(best["delta"])
            ),
            evidence={
                "source":
                    "collect_saudi_spl_v1",
            },
        )

    def report(
        self,
        bootstrap,
        fixtures,
        resolution,
    ):
        print()
        print("=" * 100)
        print(
            "SAUDI SPL FOUNDATION E1"
        )
        print("=" * 100)

        print(
            "teams:",
            len(
                bootstrap.get(
                    "teams",
                    [],
                )
            ),
        )

        print(
            "players:",
            len(
                bootstrap.get(
                    "elements",
                    [],
                )
            ),
        )

        print(
            "fixtures:",
            len(fixtures),
        )

        print(
            "finished:",
            sum(
                1
                for f in fixtures
                if f.get("finished")
            ),
        )

        print()
        print("RESOLUTION")
        print("-" * 100)

        for key in [
            "KNOWN_LINK",
            "EXACT",
            "FUZZY_SAFE",
            "REVERSED",
            "AMBIGUOUS",
            "NO_CANDIDATE",
            "NO_KICKOFF",
        ]:
            if resolution[key]:
                print(
                    f"{key:<20}",
                    resolution[key],
                )
