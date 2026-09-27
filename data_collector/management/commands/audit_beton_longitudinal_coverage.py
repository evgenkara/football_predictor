"""Offline longitudinal BETON product-coverage audit."""

from __future__ import annotations

from collections import Counter
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.models import (
    MagicscorePredictionSnapshot,
)
from predictions.services.magicscore_v091.constants import (
    MODEL_VERSION,
)
from predictions.services.official_picks_v2 import (
    evaluate_snapshot,
)

from data_collector.beton_altenar.competition_resolution import (
    CompetitionResolutionAuditor,
)
from data_collector.beton_altenar.entity_resolution import (
    EntityResolutionAuditor,
)
from data_collector.beton_altenar.longitudinal import (
    discover_snapshots,
)
from data_collector.beton_altenar.longitudinal_coverage import (
    aggregate_daily_records,
    build_daily_records,
    canonical_daily_snapshots,
)
from data_collector.beton_altenar.matcher import (
    BetonFixtureMatcher,
)
from data_collector.beton_altenar.parser import (
    BetonAltenarParser,
)
from data_collector.beton_altenar.target_coverage import (
    TargetUniverse,
    TargetUniverseCoverageAuditor,
    local_day_bounds,
)
from data_collector.beton_altenar.team_resolution import (
    TeamEntityResolutionAuditor,
)
from data_collector.management.commands.audit_beton_altenar import (
    Command as BetonAuditCommand,
)


SNAPSHOT_LABEL = "PROSPECTIVE"

UNIVERSE_ORDER = (
    "API_FOOTBALL_TODAY_ALL",
    "CORE_PRODUCT_UNIVERSE",
    "MAGICSCORE_HIGH_CONFIDENCE",
    "OFFICIAL_PICK_CANDIDATES",
)


class Command(BaseCommand):
    help = (
        "Offline day-by-day BETON coverage of stable "
        "Magicscore target universes"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--history-root",
            default="cache/beton_altenar/history",
        )

    @staticmethod
    def _load_stable_universes(
        fixtures,
        snapshot_at,
    ):
        fixture_ids = {
            fixture.match_id
            for fixture in fixtures
        }

        snapshots = list(
            MagicscorePredictionSnapshot.objects.filter(
                match_id__in=fixture_ids,
                model_version=MODEL_VERSION,
                snapshot_label__iexact=SNAPSHOT_LABEL,
                generated_at__lte=snapshot_at,
                kickoff__gt=snapshot_at,
            )
            .select_related("match")
            .order_by(
                "kickoff",
                "match_id",
                "pk",
            )
        )

        product_ids = {
            row.match_id for row in snapshots
        }

        high_confidence_ids = {
            row.match_id
            for row in snapshots
            if row.high_confidence
        }

        official_ids = set()
        official_reasons = Counter()

        for row in snapshots:
            evaluation = evaluate_snapshot(
                row,
                now=snapshot_at,
            )
            official_reasons[
                evaluation["reason"]
            ] += 1

            if evaluation["eligible"]:
                official_ids.add(
                    row.match_id
                )

        universes = [
            TargetUniverse(
                "API_FOOTBALL_TODAY_ALL",
                frozenset(fixture_ids),
                "All API-Football fixtures on this local day.",
            ),
            TargetUniverse(
                "CORE_PRODUCT_UNIVERSE",
                frozenset(product_ids),
                (
                    "Timestamped v0.9.1 PROSPECTIVE snapshots "
                    "available by capture time."
                ),
            ),
            TargetUniverse(
                "MAGICSCORE_HIGH_CONFIDENCE",
                frozenset(high_confidence_ids),
                (
                    "Timestamped prospective snapshots carrying "
                    "the frozen high_confidence flag."
                ),
            ),
            TargetUniverse(
                "OFFICIAL_PICK_CANDIDATES",
                frozenset(official_ids),
                (
                    "Timestamped prospective snapshots passing "
                    "official_picks_v2 at capture time."
                ),
            ),
        ]

        return universes, official_reasons

    def handle(self, *args, **options):
        try:
            snapshots = discover_snapshots(
                options["history_root"]
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise CommandError(
                f"Cannot load BETON history: {exc}"
            ) from exc

        daily_snapshots = (
            canonical_daily_snapshots(
                snapshots
            )
        )

        self.stdout.write("=" * 70)
        self.stdout.write(
            "BETON LONGITUDINAL TARGET COVERAGE v0.5"
        )
        self.stdout.write("=" * 70)
        self.stdout.write(
            "mode: STRICTLY OFFLINE"
        )
        self.stdout.write(
            "external HTTP requests: 0"
        )
        self.stdout.write(
            "database writes: 0"
        )
        self.stdout.write(
            f"snapshots found: {len(snapshots)}"
        )
        self.stdout.write(
            "canonical daily snapshots: "
            f"{len(daily_snapshots)}"
        )

        self.stdout.write("")
        self.stdout.write(
            "HISTORICAL UNIVERSE SAFETY"
        )
        self.stdout.write(
            "MAGICSCORE_MODEL_UNIVERSE: unavailable "
            "for longitudinal reconstruction because current "
            "Match.status is mutable after capture time."
        )

        if not daily_snapshots:
            self.stdout.write(
                "No snapshots found."
            )
            return

        parser = BetonAltenarParser()
        fixture_loader = BetonAuditCommand()
        zone = ZoneInfo(settings.TIME_ZONE)

        records = []

        self.stdout.write("")
        self.stdout.write("DAILY COVERAGE")

        for snapshot in daily_snapshots:
            if snapshot.culture != "en-GB":
                raise CommandError(
                    "Canonical longitudinal history requires "
                    f"en-GB, got {snapshot.culture!r}"
                )

            day_start, day_end = (
                local_day_bounds(
                    snapshot.local_date,
                    settings.TIME_ZONE,
                )
            )

            parsed = parser.normalize_response(
                snapshot.payload
            )

            events = [
                event
                for event in parsed.events
                if (
                    event.kickoff is None
                    or event.kickoff
                    .astimezone(zone)
                    .date()
                    == snapshot.local_date
                )
            ]

            fixtures = (
                fixture_loader
                ._load_api_fixtures(
                    events,
                    start=day_start,
                    end=day_end,
                )
            )

            baseline = (
                BetonFixtureMatcher()
                .match_all(
                    events,
                    fixtures,
                )
            )

            entity_report = (
                EntityResolutionAuditor(
                    fixtures
                ).audit(
                    events,
                    baseline,
                )
            )

            competition_report = (
                CompetitionResolutionAuditor(
                    fixtures
                ).audit(
                    events,
                    baseline,
                    entity_report,
                )
            )

            team_report = (
                TeamEntityResolutionAuditor(
                    fixtures
                ).audit(
                    events,
                    baseline,
                    entity_report,
                    competition_report,
                )
            )

            universes, official_reasons = (
                self._load_stable_universes(
                    fixtures,
                    snapshot.captured_at,
                )
            )

            report = (
                TargetUniverseCoverageAuditor(
                    fixtures
                ).audit(
                    events,
                    team_report,
                    universes,
                )
            )

            day_records = build_daily_records(
                snapshot=snapshot,
                report=report,
                universe_names=UNIVERSE_ORDER,
            )
            records.extend(day_records)

            self.stdout.write("")
            self.stdout.write(
                f"DATE {snapshot.local_date.isoformat()} "
                f"captured={snapshot.captured_at.isoformat()}"
            )
            self.stdout.write(
                f"BETON events={len(events)} "
                f"API fixtures={len(fixtures)}"
            )

            for row in day_records:
                self.stdout.write(
                    f"{row.universe}: "
                    f"fixtures={row.target_fixtures} "
                    f"matched={row.safe_matched} "
                    f"coverage={row.coverage_pct:.2f}% "
                    f"1X2={row.usable_1x2}/"
                    f"{row.target_fixtures} "
                    f"({row.usable_1x2_pct:.2f}%) "
                    f"OU2.5={row.usable_ou25}/"
                    f"{row.target_fixtures} "
                    f"({row.usable_ou25_pct:.2f}%) "
                    f"BTTS={row.usable_btts}/"
                    f"{row.target_fixtures} "
                    f"({row.usable_btts_pct:.2f}%)"
                )

            self.stdout.write(
                "official evaluation reasons: "
                + ", ".join(
                    f"{key}={value}"
                    for key, value
                    in sorted(
                        official_reasons.items()
                    )
                )
            )

        aggregate = (
            aggregate_daily_records(
                records
            )
        )

        self.stdout.write("")
        self.stdout.write(
            "MULTI-DAY SUMMARY"
        )

        for universe in UNIVERSE_ORDER:
            row = aggregate.get(universe)
            if not row:
                continue

            self.stdout.write(
                f"{universe}: "
                f"days={row['days']} "
                f"coverage mean="
                f"{row['coverage_mean']:.2f}% "
                f"median="
                f"{row['coverage_median']:.2f}% "
                f"min="
                f"{row['coverage_min']:.2f}% "
                f"max="
                f"{row['coverage_max']:.2f}% "
                f"1X2_mean="
                f"{row['usable_1x2_mean_pct']:.2f}% "
                f"OU2.5_mean="
                f"{row['usable_ou25_mean_pct']:.2f}% "
                f"BTTS_mean="
                f"{row['usable_btts_mean_pct']:.2f}%"
            )

        self.stdout.write("")
        self.stdout.write("SAFETY")
        self.stdout.write(
            "external HTTP requests: 0"
        )
        self.stdout.write(
            "database writes: 0"
        )
        self.stdout.write(
            "aliases persisted: 0"
        )
        self.stdout.write(
            "production matcher modifications: 0"
        )
