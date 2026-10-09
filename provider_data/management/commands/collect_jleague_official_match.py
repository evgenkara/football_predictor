from __future__ import annotations

from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.db import transaction
from django.utils import timezone

from provider_data.adapters.jleague_official import (
    COLLECTOR_VERSION,
    SCHEMA_VERSION,
    capability_probe,
    fetch_match_page,
    raw_payload,
)
from provider_data.raw_storage import store_html_gzip

from provider_data.models import (
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderFetchRun,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    ResolutionDecision,
    SemanticStatus,
)


class Command(BaseCommand):
    help = (
        "Collect one official J.League match page "
        "into provider_data append-only raw storage."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--url",
            required=True,
        )

        parser.add_argument(
            "--timeout",
            type=int,
            default=30,
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def handle(self, *args, **options):
        url = options["url"]
        timeout = options["timeout"]
        dry_run = options["dry_run"]

        try:
            provider = Provider.objects.get(
                slug="jleague_official"
            )
        except Provider.DoesNotExist as exc:
            raise CommandError(
                "Provider jleague_official is not registered."
            ) from exc

        self.stdout.write(
            "J.LEAGUE OFFICIAL MATCH COLLECTOR"
        )
        self.stdout.write(
            "=" * 100
        )
        self.stdout.write(
            f"url: {url}"
        )

        result = fetch_match_page(
            url,
            timeout=timeout,
        )

        probe = capability_probe(
            result
        )

        self.stdout.write(
            f"http_status:       {result.status}"
        )
        self.stdout.write(
            f"bytes:             {len(result.raw)}"
        )
        self.stdout.write(
            f"sha256:            {result.sha256}"
        )
        self.stdout.write(
            f"external_match_id: "
            f"{result.external_match_id}"
        )
        self.stdout.write(
            f"tournament:        "
            f"{result.tournament_code}"
        )
        self.stdout.write(
            f"season_year:       "
            f"{result.season_year}"
        )
        self.stdout.write(
            f"flight_chars:      "
            f"{probe['flight_chars']}"
        )
        self.stdout.write(
            f"players:           "
            f"{len(probe['player_ids'])}"
        )
        self.stdout.write(
            f"events:            "
            f"{probe['event_occurrences']}"
        )
        self.stdout.write(
            f"event_types:       "
            f"{probe['event_types']}"
        )
        self.stdout.write(
            f"formations:        "
            f"{probe['formations']}"
        )

        if result.status != 200:
            raise CommandError(
                f"HTTP status {result.status}"
            )

        if not result.flight:
            raise CommandError(
                "No React Flight payload found."
            )

        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN — database unchanged"
                )
            )
            return

        now = timezone.now()

        with transaction.atomic():
            run = ProviderFetchRun.objects.create(
                provider=provider,
                capability=(
                    ProviderCapabilityCode.FIXTURES
                ),
                scope_key=(
                    result.external_match_id
                ),
                scope={
                    "url": url,
                    "transport": (
                        "official_web_nextjs"
                    ),
                    "mode": "single_match",
                },
                status=FetchRunStatus.RUNNING,
                started_at=now,
                request_count=1,
                success_count=0,
                empty_count=0,
                error_count=0,
                metadata={
                    "collector_version": (
                        COLLECTOR_VERSION
                    ),
                },
            )

            payload_ref, compressed_size = (
                store_html_gzip(
                    provider_slug=provider.slug,
                    external_match_id=(
                        result.external_match_id
                    ),
                    raw=result.raw,
                    content_sha256=(
                        result.sha256
                    ),
                )
            )

            # PostgreSQL receives only a compact manifest.
            # Full immutable response lives in payload_ref.
            payload = {
                "transport": (
                    "official_web_nextjs"
                ),
                "url": result.url,
                "external_match_id": (
                    result.external_match_id
                ),
                "tournament_code": (
                    result.tournament_code
                ),
                "season_year": (
                    result.season_year
                ),
                "route_id": (
                    result.route_id
                ),
                "probe": probe,
            }

            snapshot = (
                ProviderRawSnapshot.objects.create(
                    provider=provider,
                    fetch_run=run,
                    capability=(
                        ProviderCapabilityCode.FIXTURES
                    ),
                    phase=(
                        ObservationPhase.POSTMATCH
                    ),
                    endpoint=url,
                    request_key=(
                        result.external_match_id
                    ),
                    request_params={
                        "transport": (
                            "official_web_nextjs"
                        ),
                    },
                    external_match_id=(
                        result.external_match_id
                    ),
                    external_team_id="",
                    external_tournament_id=(
                        result.tournament_code
                    ),
                    external_player_id="",
                    source_event_time=None,
                    fetched_at=now,
                    http_status=result.status,
                    semantic_status=(
                        SemanticStatus.SUCCESS
                    ),
                    payload=payload,
                    payload_ref=payload_ref,
                    payload_size_bytes=len(
                        result.raw
                    ),
                    content_sha256=(
                        result.sha256
                    ),
                    response_headers=(
                        result.headers
                    ),
                    collector_version=(
                        COLLECTOR_VERSION
                    ),
                    schema_version=(
                        SCHEMA_VERSION
                    ),
                    metadata={
                        "official": True,
                        "country_code": "JP",
                        "raw_html_preserved": True,
                        "raw_html_embedded": False,
                        "flight_embedded": False,
                        "storage": "gzip_file_v1",
                        "compressed_size_bytes": (
                            compressed_size
                        ),
                    },
                )
            )

            caps = []

            # Fixtures/result identity surface.
            caps.append(
                (
                    ProviderCapabilityCode.FIXTURES,
                    SemanticStatus.SUCCESS,
                    1,
                    1.0,
                    {},
                )
            )

            # Events: proven actual structured events.
            event_count = (
                probe["event_occurrences"]
            )

            caps.append(
                (
                    ProviderCapabilityCode.EVENTS,
                    (
                        SemanticStatus.SUCCESS
                        if event_count
                        else SemanticStatus.EMPTY
                    ),
                    event_count,
                    1.0 if event_count else 0.0,
                    {
                        "event_types": (
                            probe["event_types"]
                        ),
                    },
                )
            )

            # Player identity: stable player IDs proven.
            player_count = len(
                probe["player_ids"]
            )

            caps.append(
                (
                    ProviderCapabilityCode.PLAYER_IDENTITY,
                    (
                        SemanticStatus.SUCCESS
                        if player_count
                        else SemanticStatus.EMPTY
                    ),
                    player_count,
                    1.0 if player_count else 0.0,
                    {
                        "named_players": len(
                            probe["player_names"]
                        ),
                    },
                )
            )

            # Lineup is structurally present but its
            # final normalizer is not admitted yet.
            lineup_present = bool(
                probe["formations"]
                or (
                    probe[
                        "lineup_signals"
                    ][
                        "starting_tokens"
                    ]
                    > 0
                )
            )

            caps.append(
                (
                    ProviderCapabilityCode.LINEUPS,
                    (
                        SemanticStatus.PARTIAL
                        if lineup_present
                        else SemanticStatus.EMPTY
                    ),
                    player_count if lineup_present else 0,
                    0.5 if lineup_present else 0.0,
                    {
                        "admission_state": (
                            "raw_structure_confirmed_"
                            "normalizer_pending"
                        ),
                        "formations": (
                            probe["formations"]
                        ),
                        "signals": (
                            probe[
                                "lineup_signals"
                            ]
                        ),
                    },
                )
            )

            # Team stats vocabulary is visible, but we
            # intentionally do NOT call this SUCCESS
            # until numeric values are normalized.
            stat_signal_count = sum(
                probe["stat_tokens"].values()
            )

            caps.append(
                (
                    ProviderCapabilityCode.TEAM_MATCH_STATS,
                    (
                        SemanticStatus.PARTIAL
                        if stat_signal_count
                        else SemanticStatus.EMPTY
                    ),
                    0,
                    0.25 if stat_signal_count else 0.0,
                    {
                        "admission_state": (
                            "numeric_normalizer_pending"
                        ),
                        "tokens": (
                            probe["stat_tokens"]
                        ),
                    },
                )
            )

            for (
                capability,
                semantic_status,
                item_count,
                quality_score,
                metadata,
            ) in caps:
                ProviderSnapshotCapability.objects.create(
                    snapshot=snapshot,
                    capability=capability,
                    semantic_status=semantic_status,
                    item_count=item_count,
                    quality_score=quality_score,
                    metadata=metadata,
                )

            # Append/update provider-native player identity
            # graph. No canonical player resolution yet.
            names = probe["player_names"]

            for player_id in probe["player_ids"]:
                ProviderEntityLink.objects.update_or_create(
                    provider=provider,
                    entity_type=(
                        ProviderEntityType.PLAYER
                    ),
                    external_id=player_id,
                    defaults={
                        "external_name": (
                            names.get(
                                player_id,
                                "",
                            )
                        ),
                        "parent_external_id": "",
                        "decision": (
                            ResolutionDecision.UNRESOLVED
                        ),
                        "resolution_method": "",
                        "confidence": None,
                        "is_verified": False,
                        "evidence": {
                            "source_snapshot_id": (
                                snapshot.id
                            ),
                            "source_url": url,
                            "transport": (
                                "official_web_nextjs"
                            ),
                        },
                        "last_seen_at": now,
                    },
                )

            run.status = FetchRunStatus.SUCCESS
            run.success_count = 1
            run.finished_at = timezone.now()
            run.metadata = {
                **(run.metadata or {}),
                "snapshot_id": snapshot.id,
                "external_match_id": (
                    result.external_match_id
                ),
                "player_count": player_count,
                "event_count": event_count,
            }

            run.save(
                update_fields=[
                    "status",
                    "success_count",
                    "finished_at",
                    "metadata",
                ]
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"snapshot={snapshot.id} "
                f"run={run.id} "
                f"players={player_count} "
                f"events={event_count}"
            )
        )
