"""Pure diagnostic helpers for unresolved three-source odds coverage."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any, Iterable

from data_collector.beton_altenar.competition_resolution import (
    competition_structure_compatible,
    country_compatibility,
)
from data_collector.beton_altenar.entity_resolution import candidate_evidence
from data_collector.beton_altenar.matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    MatchClassification,
)
from data_collector.beton_altenar.team_resolution import compare_team_names
from predictions.management.commands.validate_oddspapi_fallback import (
    LEGACY_CANDIDATE_DELTA_MINUTES,
    LEGACY_MIN_AVG,
    LEGACY_MIN_MARGIN,
    LEGACY_MIN_WEAK,
    LEGACY_TRUSTED_DELTA_MINUTES,
    legacy_structure_compatible,
    legacy_team_similarity,
    normalize_legacy_team_name,
    parse_datetime,
)


ROOT_CAUSES = (
    "SOURCE_GENUINELY_MISSING",
    "BETON_EVENT_EXISTS_IDENTITY_UNRESOLVED",
    "ODDSPAPI_EVENT_EXISTS_IDENTITY_UNRESOLVED",
    "MULTI_SOURCE_IDENTITY_UNRESOLVED",
    "DIRECTION_UNSAFE_ONLY",
    "MARKET_MISSING",
    "NOT_QUERIED_BY_FALLBACK_SOURCE",
    "INSUFFICIENT_CAPTURE_EVIDENCE",
    "OTHER",
)

RECOVERABILITY_LABELS = frozenset({
    "ODDS_RECOVERABLE_WITH_EXISTING_DATA",
    "IDENTITY_ONLY_NO_USABLE_ODDS",
    "SOURCE_MARKET_MISSING",
    "UNSAFE_IDENTITY_CANDIDATE",
    "INSUFFICIENT_EVIDENCE",
})

RECOVERY_SUMMARY_LABELS = (
    "IDENTITY_RECOVERABLE_WITH_EXISTING_EVIDENCE",
    "ODDS_RECOVERABLE_WITH_EXISTING_DATA",
    "IDENTITY_ONLY_NO_USABLE_ODDS",
    "SOURCE_MARKET_MISSING",
    "UNSAFE_IDENTITY_CANDIDATE",
    "INSUFFICIENT_EVIDENCE",
)

IDENTITY_BETON_STATES = frozenset({
    "EVENT_EXISTS_UNRESOLVED",
    "AMBIGUOUS",
    "STRUCTURAL_REJECT",
    "COMPETITION_REJECT",
    "TEAM_IDENTITY_REJECT",
    "OTHER_REJECT",
})


def materially_asynchronous(
    timestamps: Iterable[datetime | None],
    *,
    threshold_seconds: int = 3600,
) -> bool:
    known = sorted(value for value in timestamps if value is not None)
    return len(known) >= 2 and (known[-1] - known[0]).total_seconds() > threshold_seconds


def classify_root_cause(
    *,
    api: dict[str, Any],
    oddspapi: dict[str, Any],
    beton: dict[str, Any],
    asynchronous: bool,
) -> tuple[str, tuple[str, ...]]:
    """Assign exactly one conservative primary cause to an uncovered fixture."""
    secondary = []
    odds_identity = oddspapi["query_state"] == "UNMATCHED_OR_AMBIGUOUS"
    beton_identity = beton["state"] in IDENTITY_BETON_STATES
    if asynchronous:
        secondary.append("ASYNCHRONOUS_CAPTURE_EVIDENCE")
    if api.get("direction_unsafe"):
        secondary.append("API_DIRECTION_UNSAFE")
    if oddspapi["query_state"] == "NOT_QUERIED":
        secondary.append("ODDSPAPI_NOT_QUERIED")
    if beton_identity:
        secondary.append(beton["state"])
    if odds_identity:
        secondary.append("ODDSPAPI_UNMATCHED_OR_AMBIGUOUS")

    if beton_identity and odds_identity:
        primary = "MULTI_SOURCE_IDENTITY_UNRESOLVED"
    elif beton_identity:
        primary = "BETON_EVENT_EXISTS_IDENTITY_UNRESOLVED"
    elif odds_identity:
        primary = "ODDSPAPI_EVENT_EXISTS_IDENTITY_UNRESOLVED"
    elif (
        api.get("direction_unsafe")
        and api.get("unsafe_1x2_present")
        and oddspapi["query_state"] == "QUERIED_NO_ODDS"
        and beton["state"] in {"EVENT_NOT_FOUND", "SAFE_MATCH_NO_MARKET"}
        and not asynchronous
    ):
        primary = "DIRECTION_UNSAFE_ONLY"
    elif (
        api.get("snapshot_present")
        and beton["state"] == "EVENT_NOT_FOUND"
        and oddspapi["query_state"] == "QUERIED_NO_ODDS"
        and not asynchronous
    ):
        primary = "SOURCE_GENUINELY_MISSING"
    elif oddspapi["query_state"] == "NOT_QUERIED":
        primary = "NOT_QUERIED_BY_FALLBACK_SOURCE"
    elif not api.get("snapshot_present") or api.get("captured_at") is None:
        primary = "INSUFFICIENT_CAPTURE_EVIDENCE"
    elif (
        beton["state"] == "SAFE_MATCH_NO_MARKET"
        or oddspapi["query_state"] == "QUERIED_NO_ODDS"
        or api.get("snapshot_present")
    ):
        primary = "MARKET_MISSING"
    elif asynchronous or beton["state"] == "INSUFFICIENT_CAPTURE_EVIDENCE":
        primary = "INSUFFICIENT_CAPTURE_EVIDENCE"
    else:
        primary = "OTHER"
    return primary, tuple(dict.fromkeys(secondary))


def recoverability_for(
    *,
    primary: str,
    beton: dict[str, Any],
    oddspapi: dict[str, Any],
) -> str:
    """Return one strict, mutually exclusive recovery outcome.

    Identity recovery is reported separately by :func:`recovery_dimensions`.
    This label therefore answers the operational question: can stored odds be
    recovered, is only identity recoverable, or is the evidence unsafe/missing?
    """
    concrete = bool(
        beton.get("concrete_identity_candidate")
        or oddspapi.get("concrete_identity_candidate")
        or beton.get("multi_source_strong_identity")
        or oddspapi.get("multi_source_strong_identity")
    )
    usable_candidate_odds = bool(
        beton.get("candidate_has_usable_odds")
        or oddspapi.get("candidate_has_usable_odds")
    )
    if concrete and usable_candidate_odds:
        label = "ODDS_RECOVERABLE_WITH_EXISTING_DATA"
    elif (
        beton.get("safe_rule_available") or oddspapi.get("safe_mapping_available")
    ) and not (beton.get("usable") or oddspapi.get("usable")):
        label = "SOURCE_MARKET_MISSING"
    elif concrete:
        label = "IDENTITY_ONLY_NO_USABLE_ODDS"
    elif beton.get("unsafe_identity_candidate") or oddspapi.get("unsafe_identity_candidate"):
        label = "UNSAFE_IDENTITY_CANDIDATE"
    else:
        label = "INSUFFICIENT_EVIDENCE"
    assert label in RECOVERABILITY_LABELS
    return label


def recovery_dimensions(label: str) -> dict[str, bool]:
    """Expose the identity and odds dimensions without double-counting odds."""
    return {
        "IDENTITY_RECOVERABLE_WITH_EXISTING_EVIDENCE": label in {
            "ODDS_RECOVERABLE_WITH_EXISTING_DATA",
            "IDENTITY_ONLY_NO_USABLE_ODDS",
            "SOURCE_MARKET_MISSING",
        },
        "ODDS_RECOVERABLE_WITH_EXISTING_DATA": label == "ODDS_RECOVERABLE_WITH_EXISTING_DATA",
        "IDENTITY_ONLY_NO_USABLE_ODDS": label == "IDENTITY_ONLY_NO_USABLE_ODDS",
        "SOURCE_MARKET_MISSING": label == "SOURCE_MARKET_MISSING",
        "UNSAFE_IDENTITY_CANDIDATE": label == "UNSAFE_IDENTITY_CANDIDATE",
        "INSUFFICIENT_EVIDENCE": label == "INSUFFICIENT_EVIDENCE",
    }


def _semantic_national_team_conflict(left: str | None, right: str | None) -> bool:
    """Reject the two Congo national identities before any lexical scoring.

    This is deliberately local to the audit; production aliases and matchers
    are not changed by this diagnostic safety rule.
    """
    def family(value: str | None) -> str | None:
        tokens = set(normalize_legacy_team_name(value).split())
        if "congo" not in tokens:
            return None
        if "dr" in tokens or "drc" in tokens or "democratic" in tokens:
            return "CONGO_DR"
        if "republic" in tokens:
            return "CONGO_REPUBLIC"
        return None

    left_family, right_family = family(left), family(right)
    return bool(left_family and right_family and left_family != right_family)


def _complete_event_market_flags(event) -> dict[str, bool]:
    expected = {
        "1X2": {"HOME", "DRAW", "AWAY"},
        "TOTAL": {"OVER", "UNDER"},
        "BTTS": {"YES", "NO"},
    }
    flags = {"1x2": False, "total_2_5": False, "btts": False}
    for market in event.markets:
        family = market.market_type
        if family not in expected:
            continue
        if family == "TOTAL" and str(market.line) not in {"2.5", "2.50", "2.500"}:
            continue
        selections = {
            row.selection for row in market.selections
            if row.usable and row.selection in expected[family]
        }
        if selections != expected[family]:
            continue
        flags[{"1X2": "1x2", "TOTAL": "total_2_5", "BTTS": "btts"}[family]] = True
    return flags


def beton_candidate_diagnostics(
    fixture: FixtureCandidate,
    events,
    resolution,
    *,
    limit: int | None = 3,
    alias_pairs: frozenset[tuple[str, str, str]] = frozenset(),
) -> list[dict[str, Any]]:
    """Rank nearby BETON evidence without changing any accepted match result."""
    baseline_by_event = {
        row.event.source_event_id: row for row in resolution.baseline_results
    }
    safe_by_event = {
        row.source_event_id: row for row in resolution.resolutions
    }
    rows = []
    matcher = BetonFixtureMatcher()
    for event in events:
        if event.kickoff is None or fixture.kickoff.tzinfo is None:
            continue
        delta = int(abs((event.kickoff - fixture.kickoff).total_seconds()))
        if delta > matcher.MAX_DELTA_SECONDS:
            continue
        evidence = candidate_evidence(event, fixture)
        home = compare_team_names(event.home_name, fixture.home_name)
        away = compare_team_names(event.away_name, fixture.away_name)
        country = country_compatibility(event, fixture)
        competition_structural = competition_structure_compatible(event, fixture)
        competition_ok = (
            country is not False
            and competition_structural
            and evidence.context.league_compatible is not False
        )
        competition_safely_aligned = (
            competition_structural and evidence.context.safely_aligned
        )
        pair_result = matcher.match(event, [fixture])
        global_baseline = baseline_by_event[event.source_event_id]
        safe = safe_by_event[event.source_event_id]
        market_flags = _complete_event_market_flags(event)
        semantic_conflict = (
            _semantic_national_team_conflict(event.home_name, fixture.home_name)
            or _semantic_national_team_conflict(event.away_name, fixture.away_name)
        )
        home_pair = (
            event.source_event_id,
            home.source.punctuation_normalized,
            home.candidate.punctuation_normalized,
        )
        away_pair = (
            event.source_event_id,
            away.source.punctuation_normalized,
            away.candidate.punctuation_normalized,
        )
        home_identity = home.safe_rule is not None or (
            home.source.punctuation_normalized == home.candidate.punctuation_normalized
        ) or home_pair in alias_pairs
        away_identity = away.safe_rule is not None or (
            away.source.punctuation_normalized == away.candidate.punctuation_normalized
        ) or away_pair in alias_pairs
        assigned_elsewhere = (
            safe.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            and safe.api_match_id != fixture.match_id
        )
        one_to_one_conflict = (
            pair_result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            and (
                global_baseline.classification == MatchClassification.AMBIGUOUS
                or safe.classification == MatchClassification.AMBIGUOUS
            )
        )
        concrete_identity = bool(
            event.team_order_verified
            and competition_safely_aligned
            and home.structural_compatible
            and away.structural_compatible
            and home_identity and away_identity
            and not semantic_conflict
            and not assigned_elsewhere
            and not one_to_one_conflict
        )
        candidate_has_usable_odds = any(market_flags.values())
        rows.append({
            "event_id": event.source_event_id,
            "home": event.home_name,
            "away": event.away_name,
            "kickoff_delta_seconds": delta,
            "competition": event.source_champ_name,
            "competition_compatible": competition_ok,
            "competition_safely_aligned": competition_safely_aligned,
            "country_compatible": country,
            "home_normalized": home.source.punctuation_normalized,
            "canonical_home_normalized": home.candidate.punctuation_normalized,
            "home_rule": home.safe_rule or (
                "EXACT_NAME" if home.source.punctuation_normalized == home.candidate.punctuation_normalized
                else "NO_SAFE_RULE"
            ),
            "away_normalized": away.source.punctuation_normalized,
            "canonical_away_normalized": away.candidate.punctuation_normalized,
            "away_rule": away.safe_rule or (
                "EXACT_NAME" if away.source.punctuation_normalized == away.candidate.punctuation_normalized
                else "NO_SAFE_RULE"
            ),
            "home_similarity": evidence.home.similarity,
            "away_similarity": evidence.away.similarity,
            "structural_compatible": home.structural_compatible and away.structural_compatible,
            "semantic_identity_conflict": semantic_conflict,
            "home_identity_supported": home_identity,
            "away_identity_supported": away_identity,
            "concrete_identity_candidate": concrete_identity,
            "assigned_to_different_fixture": assigned_elsewhere,
            "one_to_one_mapping_conflict": one_to_one_conflict,
            "candidate_has_complete_1x2": market_flags["1x2"],
            "candidate_has_complete_total_2_5": market_flags["total_2_5"],
            "candidate_has_complete_btts": market_flags["btts"],
            "candidate_availability_classification": (
                "MATCHING_PROBLEM_WITH_ODDS_AVAILABLE"
                if concrete_identity and candidate_has_usable_odds else
                "IDENTITY_RECOVERABLE_BUT_NO_ODDS_AVAILABLE"
                if concrete_identity else
                "UNSAFE_OR_INSUFFICIENT_IDENTITY_EVIDENCE"
            ),
            "pair_baseline_classification": pair_result.classification.value,
            "pair_baseline_reason": pair_result.reason,
            "baseline_classification": global_baseline.classification.value,
            "baseline_reason": global_baseline.reason,
            "safe_resolution_outcome": safe.classification.value,
            "safe_resolution_match_id": safe.api_match_id,
            "rejection_reason": (
                safe.provenance
                if safe.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE
                else (
                    f"SAFE_MATCH_TO_OTHER_FIXTURE:{safe.api_match_id}"
                    if safe.api_match_id != fixture.match_id else safe.provenance
                )
            ),
        })
    rows.sort(key=lambda row: (
        row["kickoff_delta_seconds"],
        not row["competition_compatible"],
        not (row["home_identity_supported"] and row["away_identity_supported"]),
        not row["structural_compatible"],
        -min(row["home_similarity"], row["away_similarity"]),
        -(row["home_similarity"] + row["away_similarity"]),
        row["event_id"],
    ))
    return rows if limit is None else rows[:limit]


def beton_unresolved_state(
    candidates: list[dict[str, Any]],
    *,
    relevant_safe_ambiguous: bool = False,
) -> str:
    if not candidates:
        return "EVENT_NOT_FOUND"
    if relevant_safe_ambiguous or len([
        row for row in candidates
        if row["pair_baseline_classification"] == MatchClassification.MATCHED_HIGH_CONFIDENCE.value
    ]) > 1:
        return "AMBIGUOUS"
    top = candidates[0]
    if not top["structural_compatible"]:
        return "STRUCTURAL_REJECT"
    if not top["competition_compatible"]:
        return "COMPETITION_REJECT"
    if top["home_rule"] == "NO_SAFE_RULE" or top["away_rule"] == "NO_SAFE_RULE":
        return "TEAM_IDENTITY_REJECT"
    if any(
        row["safe_resolution_outcome"] == MatchClassification.AMBIGUOUS.value
        for row in candidates
    ):
        return "AMBIGUOUS"
    if top["safe_resolution_outcome"] == MatchClassification.UNMATCHED.value:
        return "EVENT_EXISTS_UNRESOLVED"
    return "OTHER_REJECT"


def oddspapi_candidate_diagnostics(
    fixture: FixtureCandidate,
    board_fixtures: list[dict[str, Any]],
    all_fixtures: list[FixtureCandidate],
    *,
    limit: int | None = 3,
) -> list[dict[str, Any]]:
    """Reproduce legacy OddsPapi gates as evidence only, never persistence."""
    local_home = normalize_legacy_team_name(fixture.home_name)
    local_away = normalize_legacy_team_name(fixture.away_name)
    rows = []
    for board in board_fixtures:
        kickoff = parse_datetime(board.get("startTime"))
        if kickoff is None:
            continue
        delta_minutes = abs((kickoff - fixture.kickoff).total_seconds()) / 60.0
        if delta_minutes > LEGACY_CANDIDATE_DELTA_MINUTES:
            continue
        home = normalize_legacy_team_name(board.get("participant1Name"))
        away = normalize_legacy_team_name(board.get("participant2Name"))
        structural = (
            legacy_structure_compatible(local_home, home)
            and legacy_structure_compatible(local_away, away)
        )
        semantic_conflict = (
            _semantic_national_team_conflict(board.get("participant1Name"), fixture.home_name)
            or _semantic_national_team_conflict(board.get("participant2Name"), fixture.away_name)
        )
        competition_normalized = normalize_legacy_team_name(board.get("tournamentName"))
        fixture_competition_normalized = normalize_legacy_team_name(fixture.league_name)
        competition_compatible = bool(
            competition_normalized
            and fixture_competition_normalized
            and competition_normalized == fixture_competition_normalized
        )
        home_score = legacy_team_similarity(local_home, home)
        away_score = legacy_team_similarity(local_away, away)
        average = (home_score + away_score) / 2.0
        weak = min(home_score, away_score)
        competing = []
        for other in all_fixtures:
            if abs((kickoff - other.kickoff).total_seconds()) / 60.0 > LEGACY_CANDIDATE_DELTA_MINUTES:
                continue
            other_home = normalize_legacy_team_name(other.home_name)
            other_away = normalize_legacy_team_name(other.away_name)
            if not (
                legacy_structure_compatible(other_home, home)
                and legacy_structure_compatible(other_away, away)
            ):
                continue
            score = (
                legacy_team_similarity(other_home, home)
                + legacy_team_similarity(other_away, away)
            ) / 2.0
            competing.append((score, other.match_id))
        competing.sort(reverse=True)
        own_combined = average - min(delta_minutes * 0.05, 1.0)
        second = max(
            (score for score, match_id in competing if match_id != fixture.match_id),
            default=0.0,
        )
        gates = {
            "structural": structural,
            "delta": delta_minutes <= LEGACY_TRUSTED_DELTA_MINUTES,
            "average": average >= LEGACY_MIN_AVG,
            "weak": weak >= LEGACY_MIN_WEAK,
            "margin": own_combined - second >= LEGACY_MIN_MARGIN,
        }
        failed = [name for name, passed in gates.items() if not passed]
        rows.append({
            "fixture_id": str(board.get("fixtureId") or ""),
            "home": board.get("participant1Name"),
            "away": board.get("participant2Name"),
            "kickoff_delta_seconds": int(delta_minutes * 60),
            "tournament": board.get("tournamentName"),
            "tournament_id": str(board.get("tournamentId") or ""),
            "home_normalized": home,
            "away_normalized": away,
            "home_similarity": home_score,
            "away_similarity": away_score,
            "structural_compatible": structural,
            "competition_compatible": competition_compatible,
            "semantic_identity_conflict": semantic_conflict,
            "exact_or_safe_home": (
                compare_team_names(board.get("participant1Name"), fixture.home_name).safe_rule is not None
                or home == local_home
            ),
            "exact_or_safe_away": (
                compare_team_names(board.get("participant2Name"), fixture.away_name).safe_rule is not None
                or away == local_away
            ),
            "failed_gates": failed,
            "rejection_reason": "ACCEPTED_BY_LEGACY_GATES" if not failed else "FAILED_GATES:" + ",".join(failed),
        })
    rows.sort(key=lambda row: (
        row["kickoff_delta_seconds"],
        not row["competition_compatible"],
        not (row["exact_or_safe_home"] and row["exact_or_safe_away"]),
        not row["structural_compatible"],
        -min(row["home_similarity"], row["away_similarity"]),
        -(row["home_similarity"] + row["away_similarity"]),
        row["fixture_id"],
    ))
    return rows if limit is None else rows[:limit]


def root_cause_counts(records: Iterable[dict[str, Any]]) -> Counter:
    counts = Counter(row["primary_root_cause"] for row in records)
    unknown = set(counts) - set(ROOT_CAUSES)
    if unknown:
        raise ValueError(f"Unknown root causes: {sorted(unknown)}")
    return counts
