"""Reverse, product-target coverage diagnostics for the cached BETON feed."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .competition_resolution import country_compatibility
from .matcher import FixtureCandidate, FixtureMatchResult, MatchClassification
from .team_resolution import (
    StructuralTag,
    TeamEntityResolutionAuditor,
    _competition_family_key,
    compare_team_names,
    represent_team_name,
)
from .types import NormalizedEvent, NormalizedMarket


CORE_MARKETS_DEFINITION = "complete active 1X2 book"


@dataclass(frozen=True)
class TargetUniverse:
    name: str
    fixture_ids: frozenset[int]
    definition: str


@dataclass(frozen=True)
class MarketUsability:
    has_1x2: bool
    has_total: bool
    has_ou25: bool
    has_btts: bool
    has_double_chance: bool
    has_dnb: bool
    usable_1x2: bool
    usable_ou25: bool
    usable_btts: bool
    usable_core_markets: bool
    active_odds: int
    inactive_odds: int
    invalid_prices: int


def local_day_bounds(target_date: date, timezone_name: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone_name)
    start = datetime.combine(target_date, time.min, tzinfo=zone)
    end = datetime.combine(target_date.fromordinal(target_date.toordinal() + 1), time.min, tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _complete_market(markets: list[NormalizedMarket], required: set[str]) -> bool:
    return any(
        required <= {
            selection.selection for selection in market.selections if selection.usable
        }
        for market in markets
    )


def market_usability(event: NormalizedEvent) -> MarketUsability:
    by_type = defaultdict(list)
    active = inactive = invalid = 0
    for market in event.markets:
        by_type[market.market_type].append(market)
        for selection in market.selections:
            if selection.decimal_price is None:
                invalid += 1
            if selection.odd_status == 0 and selection.decimal_price is not None:
                active += 1
            elif selection.odd_status != 0:
                inactive += 1
    totals_25 = [
        market for market in by_type["TOTAL"]
        if market.line == Decimal("2.5")
    ]
    usable_1x2 = _complete_market(by_type["1X2"], {"HOME", "DRAW", "AWAY"})
    usable_ou25 = _complete_market(totals_25, {"OVER", "UNDER"})
    usable_btts = _complete_market(by_type["BTTS"], {"YES", "NO"})
    return MarketUsability(
        has_1x2=bool(by_type["1X2"]),
        has_total=bool(by_type["TOTAL"]),
        has_ou25=bool(totals_25),
        has_btts=bool(by_type["BTTS"]),
        has_double_chance=bool(by_type["DOUBLE_CHANCE"]),
        has_dnb=bool(by_type["DNB"]),
        usable_1x2=usable_1x2,
        usable_ou25=usable_ou25,
        usable_btts=usable_btts,
        usable_core_markets=usable_1x2,
        active_odds=active,
        inactive_odds=inactive,
        invalid_prices=invalid,
    )


def _result_fixture_ids(result: FixtureMatchResult) -> set[int]:
    ids = set()
    if result.fixture:
        ids.add(result.fixture.match_id)
    for candidate in result.candidates:
        fixture = getattr(candidate, "fixture", None)
        if fixture:
            ids.add(fixture.match_id)
    return ids


def reverse_statuses(
    target_ids: set[int] | frozenset[int],
    results: list[FixtureMatchResult],
) -> dict[int, str]:
    matched = defaultdict(list)
    ambiguous = set()
    for result in results:
        if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and result.fixture:
            matched[result.fixture.match_id].append(result)
        elif result.classification == MatchClassification.AMBIGUOUS:
            ambiguous.update(_result_fixture_ids(result))
    statuses = {}
    for fixture_id in target_ids:
        if len(matched[fixture_id]) == 1:
            statuses[fixture_id] = "MATCHED_TO_BETON"
        elif len(matched[fixture_id]) > 1 or fixture_id in ambiguous:
            statuses[fixture_id] = "AMBIGUOUS"
        else:
            statuses[fixture_id] = "NOT_FOUND"
    return statuses


def _summary(statuses: dict[int, str]) -> dict:
    counts = Counter(statuses.values())
    total = len(statuses)
    return {
        "target_fixtures": total,
        "matched": counts["MATCHED_TO_BETON"],
        "ambiguous": counts["AMBIGUOUS"],
        "unmatched": total - counts["MATCHED_TO_BETON"] - counts["AMBIGUOUS"],
        "coverage_pct": round(100 * counts["MATCHED_TO_BETON"] / total, 2) if total else 0.0,
    }


class TargetUniverseCoverageAuditor:
    def __init__(self, fixtures: list[FixtureCandidate]):
        self.fixtures = fixtures
        self.fixture_by_id = {fixture.match_id: fixture for fixture in fixtures}

    def audit(
        self,
        events: list[NormalizedEvent],
        team_report: dict,
        universes: list[TargetUniverse],
    ) -> dict:
        event_by_id = {event.source_event_id: event for event in events}
        modes = team_report["mode_results"]
        mode_statuses = {
            mode: reverse_statuses(
                frozenset().union(*(universe.fixture_ids for universe in universes)), results
            )
            for mode, results in modes.items()
        }
        matched_events = {
            mode: {
                result.fixture.match_id: result.event
                for result in results
                if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
                and result.fixture
            }
            for mode, results in modes.items()
        }
        reverse_coverage = {}
        market_coverage = {}
        for universe in universes:
            reverse_coverage[universe.name] = {
                mode: _summary({fixture_id: statuses[fixture_id] for fixture_id in universe.fixture_ids})
                for mode, statuses in mode_statuses.items()
            }
            market_coverage[universe.name] = self._market_summary(
                universe.fixture_ids,
                mode_statuses["safe_resolution"],
                matched_events["safe_resolution"],
            )

        all_universe = next((row for row in universes if row.name == "API_FOOTBALL_TODAY_ALL"), universes[0])
        failures = self._failure_analysis(
            all_universe.fixture_ids,
            mode_statuses["safe_resolution"],
            events,
            team_report,
        )
        reverse_status_detail = {}
        structural_reasons = {
            "WOMEN_LABEL_PROBLEM", "YOUTH_LABEL_PROBLEM", "RESERVE_LABEL_PROBLEM",
            "STRUCTURAL_MISMATCH",
        }
        for universe in universes:
            counts = Counter()
            for fixture_id in universe.fixture_ids:
                status = mode_statuses["safe_resolution"][fixture_id]
                if status != "NOT_FOUND":
                    counts[status] += 1
                    continue
                reason = failures["by_fixture"].get(fixture_id, "UNRESOLVED_PRESENCE")
                if reason == "NO_BETON_EVENT":
                    counts["NOT_FOUND"] += 1
                elif reason in structural_reasons:
                    counts["STRUCTURAL_MISMATCH"] += 1
                elif reason == "UNRESOLVED_PRESENCE":
                    counts["UNRESOLVED_PRESENCE"] += 1
                else:
                    counts["BETON_EVENT_PRESENT_BUT_UNRESOLVED"] += 1
            reverse_status_detail[universe.name] = dict(sorted(counts.items()))
        leagues = self._league_coverage(
            all_universe.fixture_ids,
            mode_statuses["safe_resolution"],
            matched_events["safe_resolution"],
        )
        top_domestic = [
            row for row in leagues
            if self._is_top_domestic(row["api_league_name"], row["api_country"])
        ]
        segments = self._segment_coverage(
            all_universe.fixture_ids,
            mode_statuses["safe_resolution"],
        )
        aliases = self._alias_value(universes, team_report, mode_statuses)
        family_value = self._family_value(universes, team_report, mode_statuses)
        return {
            "universes": universes,
            "reverse_coverage": reverse_coverage,
            "market_coverage": market_coverage,
            "league_coverage": leagues,
            "top_domestic_league_coverage": top_domestic,
            "segment_coverage": segments,
            "failure_analysis": failures,
            "reverse_status_detail": reverse_status_detail,
            "alias_value": aliases,
            "family_value": family_value,
            "core_markets_definition": CORE_MARKETS_DEFINITION,
            "beton_reference": {
                "events": len(events),
                "safe_matched": team_report["simulations"]["family_safe"]["matched"],
                "coverage_pct": team_report["simulations"]["family_safe"]["coverage_pct"],
            },
        }

    @staticmethod
    def _market_summary(fixture_ids, statuses, matched_events):
        rows = [
            market_usability(matched_events[fixture_id])
            for fixture_id in fixture_ids
            if statuses[fixture_id] == "MATCHED_TO_BETON" and fixture_id in matched_events
        ]
        return {
            "matched": len(rows),
            "market_1x2_present": sum(row.has_1x2 for row in rows),
            "totals_any_present": sum(row.has_total for row in rows),
            "ou25_present": sum(row.has_ou25 for row in rows),
            "btts_present": sum(row.has_btts for row in rows),
            "double_chance_present": sum(row.has_double_chance for row in rows),
            "dnb_present": sum(row.has_dnb for row in rows),
            "matched_with_usable_1x2": sum(row.usable_1x2 for row in rows),
            "matched_with_usable_ou25": sum(row.usable_ou25 for row in rows),
            "matched_with_usable_btts": sum(row.usable_btts for row in rows),
            "matched_with_core_markets": sum(row.usable_core_markets for row in rows),
            "active_odds": sum(row.active_odds for row in rows),
            "inactive_odds": sum(row.inactive_odds for row in rows),
            "invalid_prices": sum(row.invalid_prices for row in rows),
        }

    def _league_coverage(self, fixture_ids, statuses, matched_events):
        grouped = defaultdict(list)
        for fixture_id in fixture_ids:
            grouped[
                (
                    self.fixture_by_id[fixture_id].api_league_id,
                    self.fixture_by_id[fixture_id].league_name,
                    self.fixture_by_id[fixture_id].country_name,
                )
            ].append(fixture_id)
        rows = []
        for (league_id, name, country), ids in grouped.items():
            markets = self._market_summary(ids, statuses, matched_events)
            matched = sum(statuses[fixture_id] == "MATCHED_TO_BETON" for fixture_id in ids)
            rows.append({
                "api_league_id": league_id,
                "api_league_name": name,
                "api_country": country,
                "api_fixtures": len(ids),
                "beton_matched": matched,
                "coverage_pct": round(100 * matched / len(ids), 2),
                "usable_1x2": markets["matched_with_usable_1x2"],
                "usable_ou25": markets["matched_with_usable_ou25"],
                "usable_btts": markets["matched_with_usable_btts"],
            })
        return sorted(rows, key=lambda row: (-row["api_fixtures"], row["api_league_name"] or ""))

    def _segment_coverage(self, fixture_ids, statuses):
        grouped = defaultdict(list)
        for fixture_id in fixture_ids:
            fixture = self.fixture_by_id[fixture_id]
            for segment in self._fixture_segments(fixture):
                grouped[segment].append(fixture_id)
        return {
            segment: {
                "fixtures": len(ids),
                "matched": sum(statuses[fixture_id] == "MATCHED_TO_BETON" for fixture_id in ids),
                "coverage_pct": round(
                    100 * sum(statuses[fixture_id] == "MATCHED_TO_BETON" for fixture_id in ids) / len(ids), 2
                ),
            }
            for segment, ids in sorted(grouped.items())
        }

    @staticmethod
    def _fixture_segments(fixture):
        names = f"{fixture.home_name} {fixture.away_name} {fixture.league_name or ''}".casefold()
        structures = (
            represent_team_name(fixture.home_name).structural_tags
            | represent_team_name(fixture.away_name).structural_tags
        )
        segments = set()
        if StructuralTag.WOMEN in structures or "women" in names or "femen" in names:
            segments.add("women")
        if any(str(tag).startswith("YOUTH_") for tag in structures):
            segments.add("youth")
        if structures & {StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM}:
            segments.add("reserve_b_teams")
        if "friendly" in names or "friendlies" in names:
            segments.add("friendlies")
        elif any(token in names for token in ("cup", "copa", "trophy", "pokal")):
            segments.add("cups")
        elif any(token in names for token in ("league", "liga", "ligue", "division", "serie", "bundesliga")):
            segments.add("league_fixtures")
        else:
            segments.add("other")
        if (fixture.country_name or "").casefold() in {"world", "europe", "asia", "africa"}:
            segments.add("international")
        if TargetUniverseCoverageAuditor._is_top_domestic(fixture.league_name, fixture.country_name):
            segments.add("top_domestic_leagues")
        elif "league_fixtures" in segments and "international" not in segments:
            segments.add("lower_domestic_leagues")
        return segments

    @staticmethod
    def _is_top_domestic(league_name, country_name):
        identity = ((league_name or "").casefold(), (country_name or "").casefold())
        return identity in {
            ("premier league", "england"),
            ("la liga", "spain"),
            ("serie a", "italy"),
            ("bundesliga", "germany"),
            ("ligue 1", "france"),
        }

    def _failure_analysis(self, fixture_ids, statuses, events, team_report):
        counts = Counter()
        examples = defaultdict(list)
        by_fixture = {}
        competition_families = team_report["competition_families"]
        for fixture_id in fixture_ids:
            if statuses[fixture_id] != "NOT_FOUND":
                continue
            fixture = self.fixture_by_id[fixture_id]
            time_events = [
                event for event in events
                if event.kickoff and abs((event.kickoff - fixture.kickoff).total_seconds()) <= 20 * 60
            ]
            reason = "NO_BETON_EVENT" if not time_events else "UNRESOLVED_PRESENCE"
            best = None
            best_score = -1.0
            for event in time_events:
                home = compare_team_names(event.home_name, fixture.home_name)
                away = compare_team_names(event.away_name, fixture.away_name)
                reverse_home = compare_team_names(event.home_name, fixture.away_name)
                reverse_away = compare_team_names(event.away_name, fixture.home_name)
                direct = (home.ordered_token_similarity + away.ordered_token_similarity) / 2
                reverse = (reverse_home.ordered_token_similarity + reverse_away.ordered_token_similarity) / 2
                if direct > best_score:
                    best_score = direct
                    best = (event, home, away, reverse)
            if best and (best_score >= 70 or max(best[1].edit_similarity, best[2].edit_similarity) >= 90):
                event, home, away, reverse = best
                tags = (
                    home.source.structural_tags | home.candidate.structural_tags
                    | away.source.structural_tags | away.candidate.structural_tags
                )
                if not home.structural_compatible or not away.structural_compatible:
                    if StructuralTag.WOMEN in tags:
                        reason = "WOMEN_LABEL_PROBLEM"
                    elif any(str(tag).startswith("YOUTH_") for tag in tags):
                        reason = "YOUTH_LABEL_PROBLEM"
                    elif tags & {StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM}:
                        reason = "RESERVE_LABEL_PROBLEM"
                    else:
                        reason = "STRUCTURAL_MISMATCH"
                elif reverse > best_score + 10 and reverse >= 85:
                    reason = "ORIENTATION_CONFLICT"
                elif (
                    (family := competition_families.get(event.source_champ_id))
                    and fixture.api_league_id not in family["api_league_ids"]
                    and _competition_family_key(fixture.league_name) not in family["family_keys"]
                ):
                    reason = "COMPETITION_TAXONOMY_SPLIT"
                elif home.abbreviation_relationship or away.abbreviation_relationship:
                    reason = "ABBREVIATION_OR_ALIAS_REQUIRED"
                else:
                    reason = "BETON_EVENT_LIKELY_PRESENT_BUT_TEAM_IDENTITY_UNRESOLVED"
            counts[reason] += 1
            by_fixture[fixture_id] = reason
            if len(examples[reason]) < 3:
                examples[reason].append({
                    "api_fixture_id": fixture_id,
                    "api_fixture": f"{fixture.home_name} vs. {fixture.away_name}",
                    "league": fixture.league_name,
                    "kickoff": fixture.kickoff.isoformat(),
                    "best_beton_event": best[0].source_event_name if best else None,
                    "name_score": round(best_score, 2) if best else None,
                })
        return {
            "counts": dict(sorted(counts.items())),
            "examples": dict(examples),
            "by_fixture": by_fixture,
        }

    def _alias_value(self, universes, team_report, mode_statuses):
        safe = mode_statuses["safe_resolution"]
        aliases = mode_statuses["safe_resolution_plus_aliases"]
        recovered = {
            fixture_id for fixture_id, status in aliases.items()
            if status == "MATCHED_TO_BETON" and safe[fixture_id] != "MATCHED_TO_BETON"
        }
        all_ids = next(row.fixture_ids for row in universes if row.name == "API_FOOTBALL_TODAY_ALL")
        rows = []
        details = team_report["mode_details"]["safe_resolution_plus_aliases"]
        alias_lookup = {
            row["beton_competitor_id"]: row for row in team_report["alias_review"]["rows"]
        }
        for event_id, detail in details.items():
            fixture = detail["fixture"]
            if fixture.match_id not in recovered:
                continue
            for competitor_id in detail.get("aliases_used", ()):
                alias = alias_lookup.get(competitor_id)
                if not alias:
                    continue
                affected = {
                    universe.name: int(fixture.match_id in universe.fixture_ids)
                    for universe in universes
                }
                product_value = sum(
                    value for name, value in affected.items()
                    if name != "API_FOOTBALL_TODAY_ALL"
                )
                event_evidence = alias.get("event_evidence") or []
                rows.append({
                    "beton_competitor_id": competitor_id,
                    "beton_name": alias["beton_name"],
                    "api_team_id": alias["api_football_team_id"],
                    "api_name": alias["api_football_name"],
                    "target_fixture_id": fixture.match_id,
                    "league": fixture.league_name,
                    "target_universes": [name for name, value in affected.items() if value],
                    "recommendation": "REVIEW_FIRST" if product_value else "LOW_PRIORITY",
                    "support_count": alias["support_count"],
                    "conflict_count": alias["conflict_count"],
                    "opponent_evidence": (
                        event_evidence[0].get("opponent") if event_evidence else None
                    ),
                })
        affected_alias_ids = {row["beton_competitor_id"] for row in rows}
        product_alias_ids = {
            row["beton_competitor_id"] for row in rows
            if row["recommendation"] == "REVIEW_FIRST"
        }
        return {
            "proposed_aliases": len(team_report["true_alias_candidates"]),
            "target_fixtures_recovered": len(recovered & set(all_ids)),
            "aliases_affecting_today_all": len(affected_alias_ids),
            "aliases_affecting_product_universes": len(product_alias_ids),
            "aliases_long_tail_only": len(affected_alias_ids - product_alias_ids),
            "proposed_not_used_for_target": len(team_report["true_alias_candidates"]) - len(affected_alias_ids),
            "prioritized": sorted(rows, key=lambda row: (
                row["recommendation"] != "REVIEW_FIRST", row["league"] or "", row["beton_name"]
            )),
        }

    def _family_value(self, universes, team_report, statuses):
        safe = statuses["safe_resolution"]
        all_target_ids = frozenset().union(*(universe.fixture_ids for universe in universes))
        pre_family = reverse_statuses(all_target_ids, team_report["pre_family_results"])
        family_leagues = {
            league_id
            for family in team_report["competition_families"].values()
            for league_id in family["api_league_ids"]
        }
        affected = {
            fixture.match_id for fixture in self.fixtures
            if fixture.api_league_id in family_leagues
        }
        return {
            "families": len(team_report["competition_families"]),
            "candidate_reduction": team_report["family_candidate_reduction"],
            "target_fixtures_in_family_leagues": {
                universe.name: len(affected & set(universe.fixture_ids)) for universe in universes
            },
            "additional_safe_resolutions": {
                universe.name: sum(
                    safe[fixture_id] == "MATCHED_TO_BETON"
                    and pre_family[fixture_id] != "MATCHED_TO_BETON"
                    for fixture_id in universe.fixture_ids
                )
                for universe in universes
            },
            "additional_safe_resolutions_all_beton": (
                team_report["simulations"]["family_safe"]["matched"]
                - team_report["simulations"]["safe_lexical"]["matched"]
            ),
        }
