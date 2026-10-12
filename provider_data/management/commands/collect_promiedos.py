from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from football.models import Match, Team, Tournament

from provider_data.adapters.promiedos import (
    PromiedosClient,
    is_finished,
    iter_games,
    json_sha256,
    name_similarity,
    parse_kickoff,
    sanitized_headers,
    team_data,
)

from provider_data.models import (
    Provider,
    ProviderCapabilityCode as C,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderFetchRun,
    FetchRunStatus,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderResolutionAudit,
    ProviderSnapshotCapability,
    ResolutionDecision,
    ResolutionMethod,
    SemanticStatus,
    ObservationPhase,
)


class Command(BaseCommand):
    help = "Collect Promiedos fixture feed into Provider Data Foundation."

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            required=True,
            help="YYYY-MM-DD",
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )
        parser.add_argument(
            "--append-observations",
            action="store_true",
            help="Keep every successful LIVE poll, even when body is unchanged.",
        )

    def handle(self, *args, **opts):
        try:
            day = date.fromisoformat(
                opts["date"]
            )
        except ValueError:
            raise CommandError(
                "--date must be YYYY-MM-DD"
            )

        if opts["dry_run"]:
            with transaction.atomic():
                self.collect(day, append_observations=opts["append_observations"])
                transaction.set_rollback(True)

            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN — rolled back"
                )
            )

            return

        self.collect(day, append_observations=opts["append_observations"])

    def collect(self, day, *, append_observations=False):
        provider = Provider.objects.get(
            slug="promiedos"
        )

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=C.FIXTURES,
            scope_key=f"date:{day.isoformat()}",
            scope={
                "date": day.isoformat(),
            },
        )

        try:
            client = PromiedosClient()

            response = client.get_games(day)

            payload = client.decode_json(
                response
            )

            content = response.content

            games = list(
                iter_games(payload)
            )

            digest = json_sha256(
                content
            )

            request_key = (
                f"games:{day.isoformat()}"
            )

            snapshot = (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    request_key=request_key,
                    content_sha256=digest,
                )
                .first()
                if not append_observations
                else None
            )

            if snapshot is None:
                snapshot = (
                    ProviderRawSnapshot.objects.create(
                        provider=provider,
                        fetch_run=run,
                        capability=C.FIXTURES,
                        phase=ObservationPhase.UNKNOWN,
                        endpoint=(
                            "/games/"
                            + day.strftime("%d-%m-%Y")
                        ),
                        request_key=request_key,
                        request_params={
                            "date": day.isoformat(),
                        },
                        fetched_at=timezone.now(),
                        http_status=response.status_code,
                        semantic_status=(
                            SemanticStatus.SUCCESS
                            if games
                            else SemanticStatus.EMPTY
                        ),
                        payload=payload,
                        payload_size_bytes=len(content),
                        content_sha256=digest,
                        response_headers=(
                            sanitized_headers(
                                response
                            )
                        ),
                        collector_version=(
                            "promiedos_live_v1"
                        ),
                        schema_version=(
                            "promiedos_games_v1"
                        ),
                        metadata={
                            "game_count":
                                len(games),
                            "league_count":
                                len(
                                    payload.get(
                                        "leagues",
                                        [],
                                    )
                                ),
                        },
                    )
                )

                raw_created = True

            else:
                raw_created = False

            for capability in (
                C.FIXTURES,
                C.RESULTS,
            ):
                ProviderSnapshotCapability.objects.update_or_create(
                    snapshot=snapshot,
                    capability=capability,
                    defaults={
                        "semantic_status": (
                            SemanticStatus.SUCCESS
                            if games
                            else SemanticStatus.EMPTY
                        ),
                        "item_count": len(games),
                        "quality_score": (
                            1.0
                            if games
                            else 0.0
                        ),
                    },
                )

            board = Counter()

            with transaction.atomic():
                for league, game in games:
                    result = self.resolve_game(
                        provider=provider,
                        snapshot=snapshot,
                        league=league,
                        game=game,
                    )

                    board[result] += 1

            run.request_count = 1
            run.success_count = 1
            run.status = FetchRunStatus.SUCCESS
            run.finished_at = timezone.now()

            run.metadata = {
                "games": len(games),
                "snapshot_id": snapshot.id,
                "snapshot_created": raw_created,
                "resolution": dict(board),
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
                day=day,
                snapshot=snapshot,
                snapshot_created=raw_created,
                games=games,
                board=board,
            )

        except Exception as exc:
            run.status = FetchRunStatus.FAILED
            run.error_count = 1
            run.error = str(exc)
            run.finished_at = timezone.now()

            run.save(
                update_fields=[
                    "status",
                    "error_count",
                    "error",
                    "finished_at",
                ]
            )

            raise

    def resolve_game(
        self,
        *,
        provider,
        snapshot,
        league,
        game,
    ):
        external_match_id = str(
            game.get("id") or ""
        )

        if not external_match_id:
            return "NO_EXTERNAL_ID"

        home = team_data(
            game,
            "home",
        )

        away = team_data(
            game,
            "away",
        )

        home_id = str(
            home.get("id") or ""
        )

        away_id = str(
            away.get("id") or ""
        )

        league_id = str(
            league.get("id") or ""
        )

        home_name = (
            home.get("name")
            or home.get("short_name")
            or ""
        )

        away_name = (
            away.get("name")
            or away.get("short_name")
            or ""
        )

        kickoff = parse_kickoff(
            game.get("start_time")
        )

        if kickoff is None:
            self.upsert_unresolved_entities(
                provider,
                external_match_id,
                home_id,
                away_id,
                league_id,
                home_name,
                away_name,
                league.get("name") or "",
            )

            return "NO_KICKOFF"

        # -------------------------------------------------------------
        # Already resolved provider match ID
        # -------------------------------------------------------------

        existing = (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                external_match_id=external_match_id,
                is_safe=True,
            )
            .select_related(
                "match",
            )
            .first()
        )

        if existing is not None:
            # Native IDs may be reused or providers may correct their board.
            # Do not silently mutate verified/canonical entity mappings on
            # evidence inconsistent with the originally accepted fixture.
            if (
                (existing.source_kickoff is not None
                 and abs((existing.source_kickoff - kickoff).total_seconds()) > 300)
                or (existing.external_home_team_id and home_id
                    and existing.external_home_team_id != home_id)
                or (existing.external_away_team_id and away_id
                    and existing.external_away_team_id != away_id)
                or (existing.external_tournament_id and league_id
                    and existing.external_tournament_id != league_id)
            ):
                return "KNOWN_LINK_CONFLICT"

            existing.last_seen_at = timezone.now()

            existing.save(
                update_fields=[
                    "last_seen_at",
                    "updated_at",
                ]
            )

            self.accept_entities(
                provider=provider,
                match=existing.match,
                external_match_id=external_match_id,
                home_id=home_id,
                away_id=away_id,
                league_id=league_id,
                home_name=home_name,
                away_name=away_name,
                league_name=(
                    league.get("name")
                    or ""
                ),
                method=existing.resolution_method,
                confidence=existing.confidence,
            )

            return "KNOWN_LINK"

        # -------------------------------------------------------------
        # First try provider team identity graph
        # -------------------------------------------------------------

        known_home = self.known_team(
            provider,
            home_id,
        )

        known_away = self.known_team(
            provider,
            away_id,
        )

        known_tournament = (
            self.known_tournament(
                provider,
                league_id,
            )
        )

        q = Match.objects.filter(
            start_timestamp__gte=(
                kickoff
                - timedelta(minutes=120)
            ),
            start_timestamp__lte=(
                kickoff
                + timedelta(minutes=120)
            ),
        ).select_related(
            "home_team",
            "away_team",
            "tournament",
        )

        if (
            known_home is not None
            and known_away is not None
        ):
            exact_q = q.filter(
                home_team_id=known_home.id,
                away_team_id=known_away.id,
            )

            if known_tournament is not None:
                exact_q = exact_q.filter(
                    tournament_id=(
                        known_tournament.id
                    )
                )

            exact_matches = list(
                exact_q[:2]
            )

            if len(exact_matches) == 1:
                match = exact_matches[0]

                delta = abs(
                    (
                        match.start_timestamp
                        - kickoff
                    ).total_seconds()
                )

                if delta <= 5400:
                    self.accept_match(
                        provider=provider,
                        snapshot=snapshot,
                        match=match,
                        game=game,
                        league=league,
                        kickoff=kickoff,
                        direct=1.0,
                        reverse=0.0,
                        margin=1.0,
                        method=(
                            ResolutionMethod.PROVIDER_ID
                        ),
                        confidence=1.0,
                    )

                    return "PROVIDER_ID"

        # -------------------------------------------------------------
        # Fuzzy resolution
        # -------------------------------------------------------------

        candidates = []

        for match in q:
            direct = (
                name_similarity(
                    home_name,
                    match.home_team.name,
                )
                +
                name_similarity(
                    away_name,
                    match.away_team.name,
                )
            ) / 2

            reverse = (
                name_similarity(
                    home_name,
                    match.away_team.name,
                )
                +
                name_similarity(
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

            candidates.append({
                "match": match,
                "direct": direct,
                "reverse": reverse,
                "score": max(
                    direct,
                    reverse,
                ),
                "delta": delta,
            })

        candidates.sort(
            key=lambda x: (
                -x["score"],
                x["delta"],
            )
        )

        if not candidates:
            self.audit_unresolved(
                provider=provider,
                snapshot=snapshot,
                external_match_id=external_match_id,
                external_name=(
                    f"{home_name} - {away_name}"
                ),
            )

            self.upsert_unresolved_entities(
                provider,
                external_match_id,
                home_id,
                away_id,
                league_id,
                home_name,
                away_name,
                league.get("name") or "",
            )

            return "NO_CANDIDATE"

        best = candidates[0]

        second_score = (
            candidates[1]["score"]
            if len(candidates) > 1
            else 0.0
        )

        margin = (
            best["score"]
            - second_score
        )

        direct = best["direct"]
        reverse = best["reverse"]
        delta = best["delta"]

        # Strong reverse signal means do NOT auto-accept.
        reversed_signal = (
            reverse >= 0.75
            and reverse > direct + 0.10
        )

        exact = (
            direct >= 0.97
            and delta <= 1800
            and not reversed_signal
        )

        fuzzy_safe = (
            direct >= 0.70
            and margin >= 0.05
            and delta <= 5400
            and not reversed_signal
        )

        if exact:
            method = (
                ResolutionMethod.EXACT
            )

        elif fuzzy_safe:
            method = (
                ResolutionMethod.FUZZY
            )

        else:
            self.audit_candidates(
                provider=provider,
                snapshot=snapshot,
                external_match_id=external_match_id,
                external_name=(
                    f"{home_name} - {away_name}"
                ),
                candidates=candidates[:3],
                accepted_match=None,
            )

            self.upsert_unresolved_entities(
                provider,
                external_match_id,
                home_id,
                away_id,
                league_id,
                home_name,
                away_name,
                league.get("name") or "",
            )

            return (
                "REVERSED"
                if reversed_signal
                else "AMBIGUOUS"
            )

        match = best["match"]

        self.accept_match(
            provider=provider,
            snapshot=snapshot,
            match=match,
            game=game,
            league=league,
            kickoff=kickoff,
            direct=direct,
            reverse=reverse,
            margin=margin,
            method=method,
            confidence=direct,
        )

        self.audit_candidates(
            provider=provider,
            snapshot=snapshot,
            external_match_id=external_match_id,
            external_name=(
                f"{home_name} - {away_name}"
            ),
            candidates=candidates[:3],
            accepted_match=match,
        )

        return (
            "EXACT"
            if method == ResolutionMethod.EXACT
            else "FUZZY_SAFE"
        )

    def accept_match(
        self,
        *,
        provider,
        snapshot,
        match,
        game,
        league,
        kickoff,
        direct,
        reverse,
        margin,
        method,
        confidence,
    ):
        home = team_data(
            game,
            "home",
        )

        away = team_data(
            game,
            "away",
        )

        external_match_id = str(
            game.get("id")
        )

        scores = game.get("scores") or []

        home_score = None
        away_score = None

        if (
            isinstance(scores, list)
            and len(scores) >= 2
        ):
            try:
                home_score = int(scores[0])
                away_score = int(scores[1])
            except Exception:
                pass

        # Never remap an already-known native fixture ID to another
        # canonical match, and never discard an independently verified link.
        existing_link = ProviderMatchLink.objects.filter(
            provider=provider,
            external_match_id=external_match_id,
        ).first()
        if existing_link is not None and existing_link.match_id != match.pk:
            raise CommandError(
                "Conflicting Promiedos fixture identity: %s" % external_match_id
            )
        preserve_verified = bool(
            existing_link is not None
            and existing_link.is_safe
            and existing_link.is_verified
        )
        ProviderMatchLink.objects.update_or_create(
            provider=provider,
            external_match_id=external_match_id,
            defaults={
                "match": match,

                "external_home_team_id":
                    str(home.get("id") or ""),

                "external_away_team_id":
                    str(away.get("id") or ""),

                "external_tournament_id":
                    str(league.get("id") or ""),

                "external_home_name":
                    home.get("name") or "",

                "external_away_name":
                    away.get("name") or "",

                "source_kickoff":
                    kickoff,

                "source_home_score":
                    home_score,

                "source_away_score":
                    away_score,

                "resolution_method":
                    method,

                "confidence":
                    confidence,

                "direct_score":
                    direct,

                "reverse_score":
                    reverse,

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
                    preserve_verified,

                "last_seen_at":
                    timezone.now(),

                "evidence": {
                    "source":
                        "collect_promiedos_v1",
                    "snapshot_id":
                        snapshot.id,
                },
            },
        )

        self.accept_entities(
            provider=provider,
            match=match,
            external_match_id=external_match_id,

            home_id=str(
                home.get("id") or ""
            ),

            away_id=str(
                away.get("id") or ""
            ),

            league_id=str(
                league.get("id") or ""
            ),

            home_name=(
                home.get("name") or ""
            ),

            away_name=(
                away.get("name") or ""
            ),

            league_name=(
                league.get("name") or ""
            ),

            method=method,
            confidence=confidence,
        )

    def accept_entities(
        self,
        *,
        provider,
        match,
        external_match_id,
        home_id,
        away_id,
        league_id,
        home_name,
        away_name,
        league_name,
        method,
        confidence,
    ):
        self.entity_accept(
            provider,
            ProviderEntityType.MATCH,
            external_match_id,
            f"{home_name} - {away_name}",
            match,
            method,
            confidence,
        )

        if home_id:
            self.entity_accept(
                provider,
                ProviderEntityType.TEAM,
                home_id,
                home_name,
                match.home_team,
                method,
                confidence,
            )

        if away_id:
            self.entity_accept(
                provider,
                ProviderEntityType.TEAM,
                away_id,
                away_name,
                match.away_team,
                method,
                confidence,
            )

        if league_id:
            self.entity_accept(
                provider,
                ProviderEntityType.TOURNAMENT,
                league_id,
                league_name,
                match.tournament,
                method,
                confidence,
            )

    def entity_accept(
        self,
        provider,
        entity_type,
        external_id,
        external_name,
        obj,
        method,
        confidence,
    ):
        ct = ContentType.objects.get_for_model(
            obj,
            for_concrete_model=False,
        )

        ProviderEntityLink.objects.update_or_create(
            provider=provider,
            entity_type=entity_type,
            external_id=external_id,
            defaults={
                "external_name":
                    external_name,
                "canonical_content_type":
                    ct,
                "canonical_object_id":
                    obj.pk,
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

    def unresolved_entity(
        self,
        provider,
        entity_type,
        external_id,
        external_name,
    ):
        if not external_id:
            return

        obj, created = (
            ProviderEntityLink.objects.get_or_create(
                provider=provider,
                entity_type=entity_type,
                external_id=external_id,
                defaults={
                    "external_name":
                        external_name,
                    "decision":
                        ResolutionDecision.UNRESOLVED,
                },
            )
        )

        if (
            not created
            and obj.decision
            != ResolutionDecision.ACCEPTED
        ):
            obj.external_name = (
                external_name
            )

            obj.last_seen_at = (
                timezone.now()
            )

            obj.save(
                update_fields=[
                    "external_name",
                    "last_seen_at",
                    "updated_at",
                ]
            )

    def upsert_unresolved_entities(
        self,
        provider,
        match_id,
        home_id,
        away_id,
        league_id,
        home_name,
        away_name,
        league_name,
    ):
        self.unresolved_entity(
            provider,
            ProviderEntityType.MATCH,
            match_id,
            f"{home_name} - {away_name}",
        )

        self.unresolved_entity(
            provider,
            ProviderEntityType.TEAM,
            home_id,
            home_name,
        )

        self.unresolved_entity(
            provider,
            ProviderEntityType.TEAM,
            away_id,
            away_name,
        )

        self.unresolved_entity(
            provider,
            ProviderEntityType.TOURNAMENT,
            league_id,
            league_name,
        )

    def known_team(
        self,
        provider,
        external_id,
    ):
        if not external_id:
            return None

        link = (
            ProviderEntityLink.objects
            .filter(
                provider=provider,
                entity_type=ProviderEntityType.TEAM,
                external_id=external_id,
                decision=ResolutionDecision.ACCEPTED,
            )
            .first()
        )

        if link is None:
            return None

        obj = link.canonical_object

        return (
            obj
            if isinstance(obj, Team)
            else None
        )

    def known_tournament(
        self,
        provider,
        external_id,
    ):
        if not external_id:
            return None

        link = (
            ProviderEntityLink.objects
            .filter(
                provider=provider,
                entity_type=ProviderEntityType.TOURNAMENT,
                external_id=external_id,
                decision=ResolutionDecision.ACCEPTED,
            )
            .first()
        )

        if link is None:
            return None

        obj = link.canonical_object

        return (
            obj
            if isinstance(obj, Tournament)
            else None
        )

    def audit_unresolved(
        self,
        *,
        provider,
        snapshot,
        external_match_id,
        external_name,
    ):
        ProviderResolutionAudit.objects.create(
            provider=provider,
            snapshot=snapshot,
            entity_type=ProviderEntityType.MATCH,
            external_id=external_match_id,
            external_name=external_name,
            decision=ResolutionDecision.UNRESOLVED,
            evidence={
                "source":
                    "collect_promiedos_v1",
                "reason":
                    "no_candidate",
            },
        )

    def audit_candidates(
        self,
        *,
        provider,
        snapshot,
        external_match_id,
        external_name,
        candidates,
        accepted_match,
    ):
        ct = ContentType.objects.get_for_model(
            Match
        )

        for candidate in candidates:
            match = candidate["match"]

            accepted = (
                accepted_match is not None
                and match.id
                == accepted_match.id
            )

            ProviderResolutionAudit.objects.create(
                provider=provider,
                snapshot=snapshot,
                entity_type=ProviderEntityType.MATCH,
                external_id=external_match_id,
                external_name=external_name,
                candidate_content_type=ct,
                candidate_object_id=match.id,
                candidate_label=str(match),
                decision=(
                    ResolutionDecision.ACCEPTED
                    if accepted
                    else ResolutionDecision.REJECTED
                ),
                resolution_method=(
                    ResolutionMethod.FUZZY
                ),
                score=candidate["score"],
                direct_score=(
                    candidate["direct"]
                ),
                reverse_score=(
                    candidate["reverse"]
                ),
                kickoff_delta_seconds=round(
                    candidate["delta"]
                ),
                evidence={
                    "source":
                        "collect_promiedos_v1",
                },
            )

    def report(
        self,
        *,
        day,
        snapshot,
        snapshot_created,
        games,
        board,
    ):
        print()
        print("=" * 100)
        print(
            "PROMIEDOS LIVE FOUNDATION —",
            day,
        )
        print("=" * 100)

        print(
            "snapshot:",
            snapshot.id,
            (
                "CREATED"
                if snapshot_created
                else "REUSED"
            ),
        )

        print("games:", len(games))

        print()
        print("RESOLUTION")
        print("-" * 100)

        for key in [
            "KNOWN_LINK",
            "PROVIDER_ID",
            "EXACT",
            "FUZZY_SAFE",
            "REVERSED",
            "AMBIGUOUS",
            "NO_CANDIDATE",
            "NO_KICKOFF",
            "NO_EXTERNAL_ID",
        ]:
            if board[key]:
                print(
                    f"{key:<20}",
                    board[key],
                )
