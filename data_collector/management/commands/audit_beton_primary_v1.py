"""Build the deterministic, offline BETON-primary v1 evidence bundle."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
    universes_from_api_context,
)
from data_collector.beton_altenar.competition_resolution import (
    competition_structure_compatible,
    country_compatibility,
)
from data_collector.beton_altenar.identity_registry import (
    EvidenceRegistry,
    VerificationPolicy,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.target_coverage import (
    TargetUniverseCoverageAuditor,
    market_usability,
)
from data_collector.beton_altenar.team_resolution import StructuralTag, compare_team_names


SCHEMA = "odds_beton_primary_v1"
TARGET_DATE = "2026-10-01"
ZONE = ZoneInfo("Europe/Kyiv")


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _pct(value: int, total: int) -> float:
    return round(100.0 * value / total, 2) if total else 0.0


def _events(snapshot):
    parsed = BetonAltenarParser().normalize_response(snapshot.payload)
    return [
        event for event in parsed.events
        if event.kickoff is not None and event.kickoff.astimezone(ZONE).date() == snapshot.local_date
    ]


def _capture_counts(snapshot) -> dict:
    payload = snapshot.payload
    events = payload.get("events") if isinstance(payload.get("events"), list) else []
    return {
        "captured_events": len(events),
        "unique_competitions": len({str(row.get("champId")) for row in events if isinstance(row, dict) and row.get("champId") is not None}),
        "unique_competitors": len({str(value) for row in events if isinstance(row, dict) for value in (row.get("competitorIds") or [])}),
        "markets": snapshot.market_count,
        "selections_odds": snapshot.odd_count,
    }


def _complete(event, market_type: str, selections: set[str], line: str | None = None) -> bool:
    expected_line = Decimal(line) if line is not None else None
    for market in event.markets:
        if market.market_type != market_type or (line is not None and market.line != expected_line):
            continue
        active = {row.selection for row in market.selections if row.usable}
        if selections <= active:
            return True
    return False


def _market_report(resolutions) -> dict:
    events = [
        row.match_result.event for row in resolutions
        if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
    ]
    definitions = {
        "1X2": ("1X2", {"HOME", "DRAW", "AWAY"}, None),
        "OU1.5": ("TOTAL", {"OVER", "UNDER"}, "1.5"),
        "OU2.5": ("TOTAL", {"OVER", "UNDER"}, "2.5"),
        "OU3.5": ("TOTAL", {"OVER", "UNDER"}, "3.5"),
        "BTTS": ("BTTS", {"YES", "NO"}, None),
        "DOUBLE_CHANCE": ("DOUBLE_CHANCE", {"1X", "12", "X2"}, None),
        "ASIAN_HANDICAP": ("ASIAN_HANDICAP", {"HOME", "AWAY"}, None),
    }
    rows = {}
    for name, args in definitions.items():
        count = sum(_complete(event, *args) for event in events)
        rows[name] = {"complete": count, "safe_matches": len(events), "percentage": _pct(count, len(events))}
    return {"schema_version": SCHEMA, "among_safe": rows}


def _funnel(events, fixtures, resolution) -> tuple[dict, list[dict]]:
    by_event = {row.source_event_id: row for row in resolution.resolutions}
    state_counts = Counter()
    reason_counts = Counter()
    unresolved = []
    time_count = competition_count = team_count = 0
    for event in events:
        time_candidates = [
            fixture for fixture in fixtures
            if event.kickoff and abs((event.kickoff - fixture.kickoff).total_seconds()) <= 20 * 60
        ]
        if time_candidates:
            time_count += 1
        competition_candidates = [
            fixture for fixture in time_candidates
            if competition_structure_compatible(event, fixture)
            and country_compatibility(event, fixture) is not False
        ]
        if competition_candidates:
            competition_count += 1
        row = by_event[event.source_event_id]
        if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE:
            state, reason = "SAFE", row.provenance
            team_count += 1
        elif row.classification == MatchClassification.AMBIGUOUS:
            state, reason = "AMBIGUOUS", "MULTIPLE_TIME_CANDIDATES"
        elif not time_candidates:
            state, reason = "UNMATCHED", "NO_API_TIME_CANDIDATE"
        else:
            structural_conflicts = []
            for fixture in time_candidates:
                home = compare_team_names(event.home_name, fixture.home_name)
                away = compare_team_names(event.away_name, fixture.away_name)
                lexical_lookalike = (
                    (home.ordered_token_similarity + away.ordered_token_similarity) / 2 >= 70
                    or max(home.edit_similarity, away.edit_similarity) >= 90
                )
                if lexical_lookalike and (not home.structural_compatible or not away.structural_compatible):
                    structural_conflicts.append(
                        home.source.structural_tags | home.candidate.structural_tags
                        | away.source.structural_tags | away.candidate.structural_tags
                    )
            if structural_conflicts:
                tags = set().union(*structural_conflicts)
                if StructuralTag.WOMEN in tags:
                    reason = "WOMEN_LABEL_MISMATCH"
                elif any(str(tag).startswith("YOUTH_") for tag in tags):
                    reason = "YOUTH_LABEL_MISMATCH"
                elif tags & {StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM}:
                    reason = "RESERVE_LABEL_MISMATCH"
                else:
                    reason = "STRUCTURAL_MISMATCH"
                state = "STRUCTURAL_MISMATCH"
            else:
                state, reason = "REVIEW", "TEAM_OR_COMPETITION_ALIAS_REQUIRED"
        state_counts[state] += 1
        reason_counts[reason] += 1
        if state != "SAFE":
            unresolved.append({
                "beton_event_id": event.source_event_id,
                "kickoff": event.kickoff.isoformat() if event.kickoff else None,
                "beton_home": event.home_name,
                "beton_away": event.away_name,
                "beton_competition": event.source_champ_name,
                "state": state,
                "reason": reason,
                "candidate_api_fixture_ids": [row.api_football_fixture_id for row in time_candidates],
            })
    funnel = {
        "schema_version": SCHEMA,
        "total_api_football_target_fixtures": len(fixtures),
        "beton_captured_events": len(events),
        "beton_events_with_time_candidate": time_count,
        "beton_events_with_competition_resolved": competition_count,
        "beton_events_with_both_teams_resolved": team_count,
        "resolution_states": {name: state_counts.get(name, 0) for name in (
            "SAFE", "REVIEW", "AMBIGUOUS", "UNMATCHED", "STRUCTURAL_MISMATCH"
        )},
        "loss_reasons": dict(sorted(reason_counts.items())),
    }
    return funnel, sorted(unresolved, key=lambda row: (row["kickoff"] or "", row["beton_event_id"]))


def _registries(snapshots):
    team = EvidenceRegistry("team")
    competition = EvidenceRegistry(
        "competition",
        VerificationPolicy(minimum_support=3, minimum_distinct_fixtures=3, minimum_distinct_opponents=0),
    )
    event = EvidenceRegistry(
        "event",
        VerificationPolicy(minimum_support=2, minimum_distinct_fixtures=1, minimum_distinct_opponents=0),
    )
    support_by_snapshot = []
    for snapshot in snapshots:
        context = load_snapshot_api_context(snapshot)
        if context.status != ApiContextStatus.AVAILABLE_VALID:
            continue
        fixtures = fixtures_from_api_context(context)
        events = _events(snapshot)
        run = resolve_safe_fixtures(events, fixtures)
        accepted = 0
        for row in run.resolutions:
            if row.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE or not row.match_result.fixture:
                continue
            accepted += 1
            source, target = row.match_result.event, row.match_result.fixture
            evidence = f"{snapshot.sha256}:{row.provenance}"
            event.observe(source.source_event_id, target.api_football_fixture_id,
                          seen_at=snapshot.captured_at, fixture_id=target.api_football_fixture_id,
                          competition_id=target.api_league_id, evidence=evidence)
            if source.source_champ_id and target.api_league_id:
                competition.observe(source.source_champ_id, target.api_league_id,
                                    seen_at=snapshot.captured_at, fixture_id=target.api_football_fixture_id,
                                    competition_id=target.api_league_id, evidence=evidence)
            for provider_id, canonical_id, opponent in (
                (source.home_source_competitor_id, target.home_api_team_id, target.away_api_team_id),
                (source.away_source_competitor_id, target.away_api_team_id, target.home_api_team_id),
            ):
                if provider_id and canonical_id:
                    team.observe(provider_id, canonical_id, seen_at=snapshot.captured_at,
                                 fixture_id=target.api_football_fixture_id, opponent_id=opponent,
                                 competition_id=target.api_league_id, evidence=evidence)
        support_by_snapshot.append({
            "captured_at": snapshot.captured_at.isoformat(), "target_date": snapshot.local_date.isoformat(),
            "safe_observations": accepted, "snapshot_sha256": snapshot.sha256,
        })
    return team, competition, event, support_by_snapshot


def _cutoff_coverage(snapshots, safe_resolutions) -> dict:
    hours = {"T24": 24, "T12": 12, "T6": 6, "T3": 3, "T1": 1}
    observations = {}
    for snapshot in snapshots:
        for event in _events(snapshot):
            observations.setdefault(event.source_event_id, []).append(snapshot.captured_at)
    rows = {}
    safe = [row for row in safe_resolutions if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE]
    for label, cutoff_hours in hours.items():
        count = sum(any(
            captured <= row.kickoff - timedelta(hours=cutoff_hours)
            for captured in observations.get(row.source_event_id, [])
        ) for row in safe)
        rows[label] = {"fixtures": count, "safe_fixtures": len(safe), "percentage": _pct(count, len(safe))}
    close = sum(any(captured < row.kickoff for captured in observations.get(row.source_event_id, [])) for row in safe)
    rows["CLOSE"] = {"fixtures": close, "safe_fixtures": len(safe), "percentage": _pct(close, len(safe))}
    return rows


class Command(BaseCommand):
    help = "Generate the offline BETON-primary odds and identity v1 artifacts"

    def add_arguments(self, parser):
        parser.add_argument("--history-root", default="cache/beton_altenar/history")
        parser.add_argument("--output-dir", default="artifacts/odds_beton_primary_v1")
        parser.add_argument("--target-date", default=TARGET_DATE)
        parser.add_argument("--website-observed-events", type=int)

    def handle(self, *args, **options):
        output = Path(options["output_dir"])
        snapshots = discover_snapshots(options["history_root"])
        selected = [row for row in snapshots if row.local_date.isoformat() == options["target_date"]]
        if not selected:
            raise CommandError("no immutable BETON snapshots for target date")
        selected.sort(key=lambda row: row.captured_at)
        early, late = selected[0], selected[-1]
        context = load_snapshot_api_context(late)
        if context.status != ApiContextStatus.AVAILABLE_VALID:
            raise CommandError(f"late snapshot API context unavailable: {context.status}")
        events, fixtures = _events(late), fixtures_from_api_context(context)
        run = resolve_safe_fixtures(events, fixtures)
        baseline = Counter(row.classification.value for row in run.baseline_results)
        improved = Counter(row.classification.value for row in run.safe_results)
        funnel, unresolved = _funnel(events, fixtures, run)
        markets = _market_report(run.resolutions)
        universes, _ = universes_from_api_context(context)
        reverse = TargetUniverseCoverageAuditor(fixtures).audit(events, run.team_report, universes)
        site_count = options["website_observed_events"]
        comparison = {
            "schema_version": SCHEMA,
            "target_local_date": options["target_date"],
            "timezone": "Europe/Kyiv",
            "snapshots": [
                {"captured_at": row.captured_at.isoformat(), "events": row.event_count,
                 "markets": row.market_count, "odds": row.odd_count, "sha256": row.sha256,
                 "funnel": _capture_counts(row)}
                for row in (early, late)
            ],
            "event_gain": late.event_count - early.event_count,
            "website_observed_events": site_count,
            "snapshot_events": late.event_count,
            "absolute_gap": abs(site_count - late.event_count) if site_count is not None else None,
            "percentage_gap": round(100 * abs(site_count - late.event_count) / site_count, 2)
            if site_count else None,
            "website_count_source": "MANUALLY_SUPPLIED" if site_count is not None else "NOT_SUPPLIED",
        }
        recovered = [{
            "beton_event_id": row.source_event_id,
            "api_match_id": row.api_match_id,
            "kickoff": row.kickoff.isoformat() if row.kickoff else None,
            "beton_teams": [row.source_home_name, row.source_away_name],
            "api_teams": [row.api_home_name, row.api_away_name],
            "reason": row.provenance,
        } for row in run.resolutions if row.resolution_stage == "SAFE_RULE"]
        team, competition, event, identity_support = _registries(snapshots)

        capture_policy = {
            "schema_version": SCHEMA, "timezone": "Europe/Kyiv", "daily_request_ceiling": 7,
            "endpoint": "https://sb2frontend-altenar2.biahosted.com/api/widget/GetCouponEvents",
            "anonymous": True,
            "common_request_params": {"integration": "beton", "deviceType": 1,
                                      "numFormat": "en-GB", "countryCode": "UA",
                                      "eventCount": 0, "sportId": 66, "culture": "en-GB"},
            "coupon_semantics": {"today": {"couponType": 1}, "tomorrow": {"couponType": 2},
                                 "date": {"couponType": 3, "startDate": "target local midnight as UTC"}},
            "slots": {"tomorrow": ["08:00", "12:00", "18:00", "23:30"],
                      "today": ["08:00", "14:00", "20:00"]},
            "master_next_day_slot": "tomorrow@23:30", "master_is_scientific_t24": False,
            "request_per_invocation": 1, "retries": 0, "timeout_seconds": 12,
            "scientific_cutoffs": ["T24", "T12", "T6", "T3", "T1", "CLOSE"],
            "cutoff_rule": "captured_at <= kickoff - cutoff; CLOSE requires captured_at < kickoff",
        }
        provider_priority = {
            "schema_version": SCHEMA, "canonical_fixture_identity": "API_FOOTBALL",
            "market_priority": ["BETON", "API_FOOTBALL_ODDS", "ODDSPAPI"],
            "selection_rule": "first complete valid market in priority order",
            "retain_secondary_quotes": True, "consensus_space": "NO_VIG_PROBABILITY",
            "production_model_feature_changes": False,
        }
        identity_policy = {
            "schema_version": SCHEMA, "time_tolerance_seconds": 1200,
            "safe_gates": ["kickoff", "both_team_identity", "competition_compatibility"],
            "ranking_score_can_grant_safe": False,
            "states": ["SAFE", "REVIEW", "AMBIGUOUS", "UNMATCHED", "STRUCTURAL_MISMATCH"],
            "registry_states": ["PROPOSED", "VERIFIED", "REJECTED", "CONFLICT"],
            "team_auto_verification_policy": asdict(team.policy),
            "structural_labels_never_dropped": ["WOMEN", "RESERVE", "B_TEAM", "U19", "U20", "U21", "U23"],
        }
        api_reverse = reverse["reverse_status_detail"]["API_FOOTBALL_TODAY_ALL"]
        cutoff_coverage = _cutoff_coverage(selected, run.resolutions)
        longitudinal = {
            "schema_version": SCHEMA,
            "snapshots": [{"target_date": row.local_date.isoformat(), "captured_at": row.captured_at.isoformat(),
                           "events": row.event_count, "sha256": row.sha256} for row in snapshots],
        }
        final = {
            "schema_version": SCHEMA, "decision": "READY_WITH_LIMITATIONS",
            "capture": comparison,
            "identity_baseline": {"safe": baseline["MATCHED_HIGH_CONFIDENCE"],
                                  "ambiguous": baseline["AMBIGUOUS"], "unmatched": baseline["UNMATCHED"]},
            "identity_improved": funnel,
            "safe_gain": improved["MATCHED_HIGH_CONFIDENCE"] - baseline["MATCHED_HIGH_CONFIDENCE"],
            "registries": {"team": team.counts(), "competition": competition.counts(), "event": event.counts()},
            "market_coverage": markets,
            "reverse_api_fixture_funnel": api_reverse,
            "reverse_beton_funnel": {
                "captured": len(events), "football_events_in_target_date": len(events),
                "with_api_time_candidate": funnel["beton_events_with_time_candidate"],
                "safe_api_fixture": funnel["resolution_states"]["SAFE"],
                "no_api_time_candidate": funnel["resolution_states"]["UNMATCHED"],
                "note": "BETON-only events are universe differences unless identity evidence proves otherwise",
            },
            "scientific_cutoff_coverage": cutoff_coverage,
            "future_markets": {
                "corners": {"available_in_reference_coupon": False, "provider_market_ids": [],
                            "historical_feasibility": "NOT_ESTABLISHED"},
                "cards": {"available_in_reference_coupon": False, "provider_market_ids": [],
                          "historical_feasibility": "NOT_ESTABLISHED"},
            },
            "scheduling": {"prepared": True, "deployed": False},
            "external_requests": 0, "model_behavior_changed": False,
        }

        _dump(output / "capture_policy.json", capture_policy)
        _dump(output / "provider_priority.json", provider_priority)
        _dump(output / "identity_policy.json", identity_policy)
        _dump(output / "team_registry_snapshot.json", team.to_dict())
        _dump(output / "competition_registry_snapshot.json", competition.to_dict())
        _dump(output / "event_registry_snapshot.json", event.to_dict())
        case = output / f"case_{options['target_date'].replace('-', '_')}"
        _dump(case / "capture_comparison.json", comparison)
        _dump(case / "resolution_funnel.json", funnel)
        _dump(case / "unresolved.json", unresolved)
        _dump(case / "recovered.json", recovered)
        _dump(case / "market_coverage.json", markets)
        _dump(output / "longitudinal" / "coverage.json", longitudinal)
        _dump(output / "longitudinal" / "identity_support.json", identity_support)
        _dump(output / "final_report.json", final)
        report_text = (
            "BETON PRIMARY ODDS + IDENTITY RESOLUTION v1\n"
            f"Decision: {final['decision']}\n"
            f"Capture: {early.event_count} -> {late.event_count} events (+{comparison['event_gain']})\n"
            f"Website observation: {site_count if site_count is not None else 'not supplied'}; gap: {comparison['absolute_gap']}\n"
            f"Identity baseline SAFE: {final['identity_baseline']['safe']}\n"
            f"Identity baseline AMBIGUOUS/UNMATCHED: {final['identity_baseline']['ambiguous']}/{final['identity_baseline']['unmatched']}\n"
            f"Identity improved SAFE/REVIEW/AMBIGUOUS/UNMATCHED/STRUCTURAL: "
            f"{funnel['resolution_states']['SAFE']}/{funnel['resolution_states']['REVIEW']}/"
            f"{funnel['resolution_states']['AMBIGUOUS']}/{funnel['resolution_states']['UNMATCHED']}/"
            f"{funnel['resolution_states']['STRUCTURAL_MISMATCH']} (+{final['safe_gain']} SAFE)\n"
            f"API target fixtures: {len(fixtures)}; BETON events: {len(events)}\n"
            f"SAFE coverage: {_pct(funnel['resolution_states']['SAFE'], len(fixtures))}% of API universe; "
            f"{_pct(funnel['resolution_states']['SAFE'], len(events))}% of BETON universe\n"
            f"Registry states: {json.dumps(final['registries'], sort_keys=True)}\n"
            f"Market coverage among SAFE: {json.dumps(markets['among_safe'], sort_keys=True)}\n"
            f"Scientific cutoff coverage among SAFE: {json.dumps(cutoff_coverage, sort_keys=True)}\n"
            "Routing: BETON primary for complete markets; API-Football Odds then OddsPapi fallback; all quotes retained.\n"
            "Scientific cutoffs use exact capture timestamps; scheduler slot names never imply T24/T6/T1.\n"
            "Scheduler prepared but not deployed. External requests: 0. Model behavior changes: none.\n"
        )
        (output / "final_report.txt").write_text(report_text, encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"generated deterministic artifacts in {output}"))
        self.stdout.write(f"baseline SAFE={baseline['MATCHED_HIGH_CONFIDENCE']} improved SAFE={funnel['resolution_states']['SAFE']}")
        self.stdout.write("external requests: 0")
