"""Offline, read-only cross-source identity research audit."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.longitudinal_coverage import canonical_daily_snapshots
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.target_coverage import local_day_bounds
from data_collector.identity.cross_source_shadow import (
    ShadowClassification,
    cluster_rule_proposals,
    evaluate_cross_source_identity,
)
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand
from data_collector.management.commands.audit_unresolved_odds_coverage import (
    ODDSPAPI_BOOKMAKER,
    SNAPSHOT_LABEL,
    _api_coverage,
    _beton_coverage,
    _fixture_manifest_row,
    _oddspapi_coverage,
    load_oddspapi_capture_evidence,
    parse_date,
)
from predictions.models import ApiFootballOddsSnapshot, CanonicalOddsQuote, OddsPapiOddsSnapshot


HISTORY_ROOT = Path("cache/beton_altenar/history")


def _candidate_text(candidate, source):
    if candidate is None:
        return "N/A"
    identifier = candidate["event_id"] if source == "BETON" else candidate["fixture_id"]
    return f"{identifier} {candidate['home']} vs {candidate['away']}"


class Command(BaseCommand):
    help = "Evaluate unresolved fixture identity using cross-source shadow evidence"

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=parse_date, metavar="YYYY-MM-DD")
        parser.add_argument("--allow-legacy-current-db", action="store_true")
        parser.add_argument("--examples", type=int, default=1000)

    def handle(self, *args, **options):
        target_date = options["date"]
        if isinstance(target_date, str):
            target_date = parse_date(target_date)
        if not 0 <= options["examples"] <= 1000:
            raise CommandError("--examples must be between 0 and 1000")

        self.stdout.write("CROSS-SOURCE IDENTITY SHADOW v0")
        self.stdout.write(f"local_date: {target_date.isoformat()} ({settings.TIME_ZONE})")
        self.stdout.write("mode: SHADOW ONLY / STRICTLY OFFLINE / READ-ONLY")
        self.stdout.write("production acceptance: DISABLED")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("aliases persisted: 0")
        self.stdout.write("mappings persisted: 0")

        snapshot = next(
            (
                row for row in canonical_daily_snapshots(discover_snapshots(HISTORY_ROOT))
                if row.local_date == target_date
            ),
            None,
        )
        if snapshot is None:
            self.stdout.write("\nAPI CONTEXT")
            self.stdout.write("status: BETON_SNAPSHOT_MISSING")
            self.stdout.write("fixture universe: NOT_AVAILABLE (fail-closed)")
            return

        context = load_snapshot_api_context(snapshot)
        self.stdout.write("\nAPI CONTEXT")
        if context.status == ApiContextStatus.AVAILABLE_VALID:
            fixtures = fixtures_from_api_context(context)
            self.stdout.write("status: AVAILABLE_VALID")
            self.stdout.write("reconstruction: IMMUTABLE_CAPTURE_TIME_CONTEXT")
            self.stdout.write(f"manifest sha256: {context.manifest['manifest_sha256']}")
        elif context.status == ApiContextStatus.MISSING_LEGACY:
            self.stdout.write("status: LEGACY_CONTEXT_MISSING")
            if not options["allow_legacy_current_db"]:
                self.stdout.write("fixture universe: NOT_AVAILABLE (fail-closed)")
                return
            self.stdout.write(self.style.WARNING("NON_REPRODUCIBLE_CURRENT_DB_FALLBACK"))
            start, end = local_day_bounds(target_date, settings.TIME_ZONE)
            fixtures = BetonAuditCommand()._load_api_fixtures([], start=start, end=end)
        else:
            raise CommandError(f"API context {context.status}: {context.reason}")

        zone = ZoneInfo(settings.TIME_ZONE)
        events = [
            event for event in BetonAltenarParser().normalize_response(snapshot.payload).events
            if event.kickoff is None or event.kickoff.astimezone(zone).date() == target_date
        ]
        resolution = resolve_safe_fixtures(events, fixtures)
        fixture_ids = [fixture.match_id for fixture in fixtures]
        manifest_rows = {
            fixture.match_id: _fixture_manifest_row(context, fixture) for fixture in fixtures
        }

        api_rows = list(ApiFootballOddsSnapshot.objects.filter(
            match_id__in=fixture_ids, snapshot_label=SNAPSHOT_LABEL,
        ).order_by("match_id", "-captured_at", "-pk"))
        api_by_match = {}
        for row in api_rows:
            api_by_match.setdefault(row.match_id, row)

        odds_rows = list(OddsPapiOddsSnapshot.objects.filter(
            match_id__in=fixture_ids,
            bookmaker__iexact=ODDSPAPI_BOOKMAKER,
            snapshot_label=SNAPSHOT_LABEL,
        ).order_by("match_id", "-captured_at", "-pk"))
        odds_by_match = {}
        for row in odds_rows:
            odds_by_match.setdefault(row.match_id, row)
        quotes = list(CanonicalOddsQuote.objects.filter(
            oddspapi_snapshot__in=list(odds_by_match.values()),
            provider="oddspapi",
            bookmaker__iexact=ODDSPAPI_BOOKMAKER,
            snapshot_label=SNAPSHOT_LABEL,
        ).select_related("oddspapi_snapshot").order_by("match_id", "pk"))

        api = _api_coverage(fixtures, api_by_match, manifest_rows)
        odds = _oddspapi_coverage(
            fixtures, odds_by_match, quotes, load_oddspapi_capture_evidence(target_date),
        )
        beton = _beton_coverage(fixtures, events, resolution, snapshot.captured_at)
        unresolved = [
            fixture for fixture in fixtures
            if not (
                api[fixture.match_id]["usable"]
                or odds[fixture.match_id]["usable"]
                or beton[fixture.match_id]["usable"]
            )
        ]
        results = [
            evaluate_cross_source_identity(
                fixture,
                beton[fixture.match_id].get("primary_candidate"),
                odds[fixture.match_id].get("primary_candidate"),
                observation_date=target_date.isoformat(),
            )
            for fixture in unresolved
        ]
        fixture_by_id = {fixture.match_id: fixture for fixture in fixtures}
        result_counts = Counter(result.classification.value for result in results)
        current_covered = len(fixtures) - len(unresolved)
        strong_with_odds = sum(
            result.classification == ShadowClassification.STRONG
            and result.market_evidence["any_usable"]
            for result in results
        )

        self.stdout.write("\nSUMMARY")
        self.stdout.write(f"unresolved fixtures: {len(unresolved)}")
        self.stdout.write(f"evaluated: {len(results)}")
        for classification in ShadowClassification:
            self.stdout.write(f"{classification.value}: {result_counts[classification.value]}")
        self.stdout.write(f"\nSTRONG WITH STORED ODDS: {strong_with_odds}")
        self.stdout.write("\nSHADOW PROJECTION — NOT PRODUCTION COVERAGE")
        self.stdout.write(
            "Potential coverage if future rules were validated: "
            f"{current_covered} + {strong_with_odds} = {current_covered + strong_with_odds}"
        )
        self.stdout.write(f"production coverage remains: {current_covered}")

        printable = [
            result for result in results
            if result.classification in {
                ShadowClassification.STRONG, ShadowClassification.SUPPORTING,
            }
        ]
        self.stdout.write("\nSTRONG / SUPPORTING DETAILS")
        for result in printable[:options["examples"]]:
            fixture = fixture_by_id[result.match_id]
            beton_candidate = beton[result.match_id].get("primary_candidate")
            odds_candidate = odds[result.match_id].get("primary_candidate")
            self.stdout.write("\n" + "-" * 70)
            self.stdout.write(
                f"API fixture: match_id={fixture.match_id} {fixture.home_name} vs "
                f"{fixture.away_name} competition={fixture.league_name or 'N/A'} "
                f"kickoff={fixture.kickoff.isoformat()}"
            )
            self.stdout.write(f"BETON primary candidate: {_candidate_text(beton_candidate, 'BETON')}")
            self.stdout.write(f"OddsPapi primary candidate: {_candidate_text(odds_candidate, 'ODDSPAPI')}")
            self.stdout.write(f"kickoff evidence: {result.kickoff}")
            self.stdout.write(f"competition evidence: {result.competition}")
            self.stdout.write(f"orientation evidence: {result.orientation}")
            self.stdout.write(f"structure evidence: {result.structure}")
            for label, evidence in (("HOME", result.home), ("AWAY", result.away)):
                self.stdout.write(f"{label} evidence:")
                self.stdout.write(f"  API: {evidence['api']}")
                for source in ("BETON", "ODDSPAPI"):
                    source_evidence = evidence["sources"].get(source)
                    self.stdout.write(
                        f"  {source}: "
                        f"{source_evidence['source'] if source_evidence else 'N/A'}"
                    )
                    if source_evidence:
                        self.stdout.write(
                            "    rule/evidence: "
                            f"{','.join(source_evidence['methods']) or 'UNSUPPORTED_FUZZY_ONLY'}; "
                            f"fuzzy={source_evidence['unsupported_fuzzy_similarity']}"
                        )
            self.stdout.write(f"source agreement: {result.source_agreement}")
            self.stdout.write(f"market availability: {result.market_evidence}")
            self.stdout.write(f"passed gates: {','.join(result.passed_gates) or 'NONE'}")
            self.stdout.write(f"failed gates: {','.join(result.failed_gates) or 'NONE'}")
            self.stdout.write(f"conflicts: {','.join(result.conflicts) or 'NONE'}")
            self.stdout.write(f"classification={result.classification.value}")
            self.stdout.write(f"evidence_score={result.evidence_score}")
            self.stdout.write(f"strong_path={result.strong_path or 'NONE'}")
            self.stdout.write("suggested future deterministic rule(s):")
            if result.suggested_rules:
                for proposal in result.suggested_rules:
                    self.stdout.write(
                        f"  {proposal['rule']}: {proposal['api_name']} <-> "
                        f"{proposal['source_name']} ({proposal['source']}; diagnostic only)"
                    )
            else:
                self.stdout.write("  NONE")

        if len(printable) > options["examples"]:
            self.stdout.write(
                f"\nDetailed fixtures shown: {options['examples']} of {len(printable)}"
            )

        self.stdout.write("\nRULE PROPOSALS")
        proposals = cluster_rule_proposals(results)
        if not proposals:
            self.stdout.write("NONE")
        for proposal in proposals:
            self.stdout.write(
                f"rule={proposal['rule']} transformation={proposal['transformation']} "
                f"observations={proposal['observations']} "
                f"distinct_dates={proposal['distinct_dates']} "
                f"distinct_fixtures={proposal['distinct_fixtures']} "
                f"sources_confirming={','.join(proposal['sources_confirming']) or 'NONE'} "
                f"conflicts={proposal['conflicts']} status={proposal['status']}"
            )

        self.stdout.write("\nSAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("aliases persisted: 0")
        self.stdout.write("mappings persisted: 0")
        self.stdout.write("canonical promotions: 0")
        self.stdout.write("production matcher modifications: 0")
        self.stdout.write(f"production coverage delta: 0 (remains {current_covered})")
