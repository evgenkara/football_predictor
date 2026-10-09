import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import Match, Team, Tournament

from provider_data.models import (
    Provider,
    ProviderCapabilityCode as C,
    ProviderCoverageLedger,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderResolutionAudit,
    ProviderSnapshotCapability,
    ResolutionDecision,
    ResolutionMethod,
    SemanticStatus,
    ObservationPhase,
)


IMPORT_SOURCE = "promiedos_audit_cache_v1"


def sha256_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def file_time(path):
    return datetime.fromtimestamp(
        path.stat().st_mtime,
        tz=timezone.utc,
    )


def parse_dt(value):
    if not value:
        return None

    try:
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except Exception:
        pass

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%d-%m-%Y %H:%M",
    ):
        try:
            return datetime.strptime(
                value,
                fmt,
            ).replace(tzinfo=timezone.utc)
        except Exception:
            continue

    return None


def real_value(v):
    if v is None:
        return False

    if isinstance(v, str):
        v = v.strip()

        if not v:
            return False

        if v.lower() in {
            "none",
            "null",
            "nan",
            "n/a",
            "-",
        }:
            return False

    return True


def prom_stats(game):
    stats = game.get("statistics") or []

    if not isinstance(stats, list):
        return SemanticStatus.EMPTY, 0, 0.0

    n = 0

    for row in stats:
        if not isinstance(row, dict):
            continue

        values = row.get("values") or []

        if (
            isinstance(values, list)
            and len(values) >= 2
            and real_value(values[0])
            and real_value(values[1])
        ):
            n += 1

    if n >= 8:
        return SemanticStatus.SUCCESS, n, 1.0

    if n >= 4:
        return SemanticStatus.SUCCESS, n, 0.7

    return SemanticStatus.EMPTY, n, 0.0


def prom_lineups(game):
    players = game.get("players") or {}

    if not isinstance(players, dict):
        return SemanticStatus.EMPTY, 0, 0.0

    lineups = players.get("lineups") or {}

    if not isinstance(lineups, dict):
        return SemanticStatus.EMPTY, 0, 0.0

    teams = lineups.get("teams") or []

    if not isinstance(teams, list) or len(teams) < 2:
        return SemanticStatus.EMPTY, 0, 0.0

    counts = []

    for team in teams[:2]:
        starting = (
            team.get("starting")
            if isinstance(team, dict)
            else []
        ) or []

        counts.append(
            len(starting)
            if isinstance(starting, list)
            else 0
        )

    while len(counts) < 2:
        counts.append(0)

    h, a = counts[:2]

    if h >= 11 and a >= 11:
        return SemanticStatus.SUCCESS, h + a, 1.0

    if h >= 7 and a >= 7:
        return SemanticStatus.PARTIAL, h + a, 0.7

    return SemanticStatus.EMPTY, h + a, 0.0


def prom_events(game):
    stages = game.get("events") or []

    if not isinstance(stages, list):
        return SemanticStatus.EMPTY, 0, 0.0

    total = 0

    for stage in stages:
        if not isinstance(stage, dict):
            continue

        for row in stage.get("rows") or []:
            if not isinstance(row, dict):
                continue

            events = row.get("events") or []

            if isinstance(events, list):
                total += len(events)

    if total:
        return SemanticStatus.SUCCESS, total, 1.0

    return SemanticStatus.EMPTY, 0, 0.0


def resolution_method(status):
    if status == "EXACT":
        return ResolutionMethod.EXACT

    if status == "FUZZY_SAFE":
        return ResolutionMethod.FUZZY

    return ResolutionMethod.IMPORTED


class Command(BaseCommand):
    help = (
        "Import audited Promiedos cache into "
        "Provider Data Foundation."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-dir",
            default="/tmp/promiedos_admission",
        )

        parser.add_argument(
            "--dates",
            nargs="+",
            required=True,
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        root = Path(opts["source_dir"])
        dates = opts["dates"]
        dry_run = opts["dry_run"]

        try:
            provider = Provider.objects.get(
                slug="promiedos"
            )
        except Provider.DoesNotExist:
            raise CommandError(
                "Provider slug=promiedos not found"
            )

        totals = Counter()

        for date_text in dates:
            self.import_day(
                provider,
                root,
                date_text,
                totals,
            )

        self.stdout.write("")
        self.stdout.write("=" * 100)
        self.stdout.write("FOUNDATION IMPORT TOTAL")
        self.stdout.write("=" * 100)

        for key, value in sorted(totals.items()):
            self.stdout.write(
                f"{key:<30} {value}"
            )

        if dry_run:
            transaction.set_rollback(True)

            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN — transaction rolled back"
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "IMPORT COMMITTED"
                )
            )

    def import_day(
        self,
        provider,
        root,
        date_text,
        totals,
    ):
        day = datetime.strptime(
            date_text,
            "%Y-%m-%d",
        ).date()

        games_path = (
            root / f"games_{date_text}.json"
        )

        resolution_path = (
            root / f"resolution_{date_text}.csv"
        )

        if not games_path.exists():
            raise CommandError(
                f"Missing {games_path}"
            )

        if not resolution_path.exists():
            raise CommandError(
                f"Missing {resolution_path}"
            )

        self.stdout.write("")
        self.stdout.write("=" * 100)
        self.stdout.write(
            f"PROMIEDOS FOUNDATION — {date_text}"
        )
        self.stdout.write("=" * 100)

        # -------------------------------------------------------------
        # DAILY FIXTURE RAW SNAPSHOT
        # -------------------------------------------------------------

        raw_bytes = games_path.read_bytes()
        payload = json.loads(
            raw_bytes.decode("utf-8")
        )

        request_key = f"games:{date_text}"
        digest = sha256_bytes(raw_bytes)

        snapshot = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key=request_key,
                content_sha256=digest,
                metadata__import_source=IMPORT_SOURCE,
            )
            .first()
        )

        if snapshot is None:
            snapshot = ProviderRawSnapshot.objects.create(
                provider=provider,
                capability=C.FIXTURES,
                phase=ObservationPhase.POSTMATCH,
                endpoint=(
                    "/games/"
                    + day.strftime("%d-%m-%Y")
                ),
                request_key=request_key,
                request_params={
                    "date": date_text,
                },
                fetched_at=file_time(
                    games_path
                ),
                http_status=200,
                semantic_status=SemanticStatus.SUCCESS,
                payload=payload,
                payload_size_bytes=len(raw_bytes),
                content_sha256=digest,
                collector_version="foundation_backfill_v1",
                schema_version="promiedos_games_v1",
                metadata={
                    "import_source": IMPORT_SOURCE,
                    "source_file": str(games_path),
                    "historical_import": True,
                },
            )

            totals["daily_snapshots_created"] += 1
        else:
            totals["daily_snapshots_reused"] += 1

        for capability in (
            C.FIXTURES,
            C.RESULTS,
        ):
            ProviderSnapshotCapability.objects.get_or_create(
                snapshot=snapshot,
                capability=capability,
                defaults={
                    "semantic_status":
                        SemanticStatus.SUCCESS,
                    "metadata": {
                        "historical_import": True,
                    },
                },
            )

        # -------------------------------------------------------------
        # RESOLUTION CSV
        # -------------------------------------------------------------

        with resolution_path.open(
            encoding="utf-8",
            newline="",
        ) as fh:
            rows = list(
                csv.DictReader(fh)
            )

        safe_rows = [
            row
            for row in rows
            if row.get("status")
            in {"EXACT", "FUZZY_SAFE"}
            and row.get("match_id")
        ]

        self.stdout.write(
            f"resolution rows: {len(rows)}"
        )

        self.stdout.write(
            f"safe rows:       {len(safe_rows)}"
        )

        coverage = defaultdict(
            lambda: {
                "stats_attempted": 0,
                "stats_useful": 0,
                "lineups_attempted": 0,
                "lineups_useful": 0,
                "events_attempted": 0,
                "events_useful": 0,
            }
        )

        for row in safe_rows:
            match_id = int(
                row["match_id"]
            )

            try:
                match = (
                    Match.objects
                    .select_related(
                        "home_team",
                        "away_team",
                        "tournament",
                    )
                    .get(id=match_id)
                )
            except Match.DoesNotExist:
                totals["missing_canonical_match"] += 1
                continue

            game_id = (
                row.get("game_id")
                or row.get("id")
                or ""
            )

            if not game_id:
                totals["missing_external_game_id"] += 1
                continue

            method = resolution_method(
                row["status"]
            )

            score = self.f(
                row.get("score")
            )

            direct = self.f(
                row.get("direct")
            )

            reverse = self.f(
                row.get("reverse")
            )

            margin = self.f(
                row.get("margin")
            )

            delta_min = self.f(
                row.get("delta_min")
            )

            source_kickoff = parse_dt(
                row.get("local_dt")
                or row.get("start_time")
            )

            # Promiedos historical timestamps are UTC-3 local.
            if source_kickoff is not None:
                source_kickoff = (
                    source_kickoff
                    + timedelta(hours=3)
                )

            link, created = (
                ProviderMatchLink.objects.update_or_create(
                    provider=provider,
                    external_match_id=game_id,
                    defaults={
                        "match": match,

                        "external_home_team_id":
                            row.get("home_id", ""),

                        "external_away_team_id":
                            row.get("away_id", ""),

                        "external_tournament_id":
                            row.get("league_id", ""),

                        "external_home_name":
                            row.get("home", ""),

                        "external_away_name":
                            row.get("away", ""),

                        "source_kickoff":
                            source_kickoff,

                        "resolution_method":
                            method,

                        "confidence":
                            score,

                        "direct_score":
                            direct,

                        "reverse_score":
                            reverse,

                        "margin":
                            margin,

                        "kickoff_delta_seconds":
                            (
                                round(delta_min * 60)
                                if delta_min is not None
                                else None
                            ),

                        "is_safe": True,
                        "is_verified": False,

                        "evidence": {
                            "audit_date": date_text,
                            "status": row["status"],
                            "import_source":
                                IMPORT_SOURCE,
                        },
                    },
                )
            )

            totals[
                "match_links_created"
                if created
                else "match_links_updated"
            ] += 1

            # ---------------------------------------------------------
            # ENTITY GRAPH
            # ---------------------------------------------------------

            self.entity_link(
                provider=provider,
                entity_type=ProviderEntityType.MATCH,
                external_id=game_id,
                external_name=(
                    f"{row.get('home','')} - "
                    f"{row.get('away','')}"
                ),
                obj=match,
                method=method,
                confidence=score,
            )

            if row.get("home_id"):
                self.entity_link(
                    provider=provider,
                    entity_type=ProviderEntityType.TEAM,
                    external_id=row["home_id"],
                    external_name=row.get("home", ""),
                    obj=match.home_team,
                    method=method,
                    confidence=score,
                )

            if row.get("away_id"):
                self.entity_link(
                    provider=provider,
                    entity_type=ProviderEntityType.TEAM,
                    external_id=row["away_id"],
                    external_name=row.get("away", ""),
                    obj=match.away_team,
                    method=method,
                    confidence=score,
                )

            if row.get("league_id"):
                self.entity_link(
                    provider=provider,
                    entity_type=ProviderEntityType.TOURNAMENT,
                    external_id=row["league_id"],
                    external_name=row.get("league", ""),
                    obj=match.tournament,
                    method=method,
                    confidence=score,
                )

            # ---------------------------------------------------------
            # RESOLUTION AUDIT
            # ---------------------------------------------------------

            ct_match = ContentType.objects.get_for_model(
                Match
            )

            exists = (
                ProviderResolutionAudit.objects
                .filter(
                    provider=provider,
                    entity_type=ProviderEntityType.MATCH,
                    external_id=game_id,
                    candidate_content_type=ct_match,
                    candidate_object_id=match.id,
                    evidence__import_source=IMPORT_SOURCE,
                    evidence__audit_date=date_text,
                )
                .exists()
            )

            if not exists:
                ProviderResolutionAudit.objects.create(
                    provider=provider,
                    entity_type=ProviderEntityType.MATCH,
                    external_id=game_id,
                    external_name=(
                        f"{row.get('home','')} - "
                        f"{row.get('away','')}"
                    ),
                    candidate_content_type=ct_match,
                    candidate_object_id=match.id,
                    candidate_label=str(match),
                    decision=ResolutionDecision.ACCEPTED,
                    resolution_method=method,
                    score=score,
                    direct_score=direct,
                    reverse_score=reverse,
                    margin=margin,
                    kickoff_delta_seconds=(
                        round(delta_min * 60)
                        if delta_min is not None
                        else None
                    ),
                    evidence={
                        "import_source": IMPORT_SOURCE,
                        "audit_date": date_text,
                        "original_status":
                            row["status"],
                    },
                )

                totals[
                    "resolution_audits_created"
                ] += 1

            # ---------------------------------------------------------
            # GAMECENTER RAW
            # ---------------------------------------------------------

            gc_path = (
                root
                / "gamecenter"
                / f"{game_id}.json"
            )

            if not gc_path.exists():
                totals["gamecenter_not_cached"] += 1
                continue

            gc_bytes = gc_path.read_bytes()

            try:
                gc_payload = json.loads(
                    gc_bytes.decode("utf-8")
                )
            except Exception:
                totals["gamecenter_json_error"] += 1
                continue

            gc_game = (
                gc_payload.get("game")
                if isinstance(gc_payload, dict)
                else None
            ) or {}

            gc_digest = sha256_bytes(
                gc_bytes
            )

            gc_request_key = (
                f"gamecenter:{game_id}"
            )

            gc_snapshot = (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    request_key=gc_request_key,
                    content_sha256=gc_digest,
                    metadata__import_source=IMPORT_SOURCE,
                )
                .first()
            )

            if gc_snapshot is None:
                gc_snapshot = (
                    ProviderRawSnapshot.objects.create(
                        provider=provider,
                        capability=C.TEAM_MATCH_STATS,
                        phase=ObservationPhase.POSTMATCH,
                        endpoint=(
                            f"/gamecenter/{game_id}"
                        ),
                        request_key=gc_request_key,
                        external_match_id=game_id,
                        external_tournament_id=(
                            row.get("league_id", "")
                        ),
                        source_event_time=(
                            match.start_timestamp
                        ),
                        fetched_at=file_time(
                            gc_path
                        ),
                        http_status=200,
                        semantic_status=(
                            SemanticStatus.SUCCESS
                        ),
                        payload=gc_payload,
                        payload_size_bytes=(
                            len(gc_bytes)
                        ),
                        content_sha256=gc_digest,
                        collector_version=(
                            "foundation_backfill_v1"
                        ),
                        schema_version=(
                            "promiedos_gamecenter_v1"
                        ),
                        metadata={
                            "import_source":
                                IMPORT_SOURCE,
                            "source_file":
                                str(gc_path),
                            "historical_import":
                                True,
                            "canonical_match_id":
                                match.id,
                        },
                    )
                )

                totals[
                    "gamecenter_snapshots_created"
                ] += 1
            else:
                totals[
                    "gamecenter_snapshots_reused"
                ] += 1

            stat_status, stat_n, stat_q = (
                prom_stats(gc_game)
            )

            line_status, line_n, line_q = (
                prom_lineups(gc_game)
            )

            event_status, event_n, event_q = (
                prom_events(gc_game)
            )

            capability_rows = [
                (
                    C.TEAM_MATCH_STATS,
                    stat_status,
                    stat_n,
                    stat_q,
                ),
                (
                    C.LINEUPS,
                    line_status,
                    line_n,
                    line_q,
                ),
                (
                    C.EVENTS,
                    event_status,
                    event_n,
                    event_q,
                ),
            ]

            for (
                capability,
                semantic_status,
                count,
                quality,
            ) in capability_rows:

                ProviderSnapshotCapability.objects.update_or_create(
                    snapshot=gc_snapshot,
                    capability=capability,
                    defaults={
                        "semantic_status":
                            semantic_status,
                        "item_count":
                            count,
                        "quality_score":
                            quality,
                        "metadata": {
                            "historical_import":
                                True,
                            "canonical_match_id":
                                match.id,
                        },
                    },
                )

            tournament_key = (
                match.tournament_id,
                match.tournament.country_code or "",
            )

            bucket = coverage[
                tournament_key
            ]

            bucket[
                "stats_attempted"
            ] += 1

            bucket[
                "lineups_attempted"
            ] += 1

            bucket[
                "events_attempted"
            ] += 1

            if stat_status == SemanticStatus.SUCCESS:
                bucket[
                    "stats_useful"
                ] += 1

            if line_status in {
                SemanticStatus.SUCCESS,
                SemanticStatus.PARTIAL,
            }:
                bucket[
                    "lineups_useful"
                ] += 1

            if event_status == SemanticStatus.SUCCESS:
                bucket[
                    "events_useful"
                ] += 1

        # -------------------------------------------------------------
        # COVERAGE LEDGER
        # -------------------------------------------------------------

        for (
            tournament_id,
            country_code,
        ), bucket in coverage.items():

            for capability, prefix in (
                (
                    C.TEAM_MATCH_STATS,
                    "stats",
                ),
                (
                    C.LINEUPS,
                    "lineups",
                ),
                (
                    C.EVENTS,
                    "events",
                ),
            ):
                attempted = bucket[
                    f"{prefix}_attempted"
                ]

                useful = bucket[
                    f"{prefix}_useful"
                ]

                batch_key = (
                    f"promiedos:{date_text}:"
                    f"{tournament_id}:"
                    f"{capability}:"
                    f"{IMPORT_SOURCE}"
                )

                exists = (
                    ProviderCoverageLedger.objects
                    .filter(
                        provider=provider,
                        capability=capability,
                        scope_date=day,
                        tournament_id=tournament_id,
                        metadata__batch_key=batch_key,
                    )
                    .exists()
                )

                if exists:
                    continue

                ProviderCoverageLedger.objects.create(
                    provider=provider,
                    capability=capability,
                    scope_date=day,
                    tournament_id=tournament_id,
                    country_code=country_code,
                    attempted_count=attempted,
                    available_count=useful,
                    useful_count=useful,
                    missing_count=(
                        attempted - useful
                    ),
                    rescued_count=useful,
                    metadata={
                        "batch_key": batch_key,
                        "import_source":
                            IMPORT_SOURCE,
                        "population":
                            "audited_cached_gamecenter",
                        "historical_import":
                            True,
                    },
                )

                totals[
                    "coverage_rows_created"
                ] += 1

        totals["days_imported"] += 1
        totals["safe_rows"] += len(
            safe_rows
        )

    def entity_link(
        self,
        *,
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
            external_id=str(external_id),
            defaults={
                "external_name":
                    external_name or "",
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
                "is_verified":
                    False,
                "last_seen_at":
                    datetime.now(
                        tz=timezone.utc
                    ),
                "evidence": {
                    "import_source":
                        IMPORT_SOURCE,
                },
            },
        )

    @staticmethod
    def f(value):
        if value in (
            None,
            "",
            "None",
            "null",
        ):
            return None

        try:
            return float(value)
        except Exception:
            return None
