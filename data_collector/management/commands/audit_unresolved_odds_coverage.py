"""Read-only explanation of fixtures with no usable canonical odds source."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.api_football.fixture_consistency import assess_fixture_side_consistency
from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.longitudinal_coverage import canonical_daily_snapshots
from data_collector.beton_altenar.matcher import MatchClassification, normalize_team_name
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.team_resolution import compare_team_names
from data_collector.beton_altenar.target_coverage import local_day_bounds
from data_collector.beton_altenar.unresolved_coverage import (
    RECOVERY_SUMMARY_LABELS,
    ROOT_CAUSES,
    beton_candidate_diagnostics,
    beton_unresolved_state,
    classify_root_cause,
    materially_asynchronous,
    oddspapi_candidate_diagnostics,
    recoverability_for,
    recovery_dimensions,
    root_cause_counts,
)
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand
from data_collector.management.commands.audit_cross_source_odds import (
    api_books_from_snapshot,
    beton_books_from_matches,
    oddspapi_books,
    partition_api_books_by_direction_safety,
)
from predictions.management.commands.validate_oddspapi_fallback import (
    LEGACY_TRUSTED_DELTA_MINUTES,
    extract_fixtures,
)
from predictions.models import ApiFootballOddsSnapshot, CanonicalOddsQuote, OddsPapiOddsSnapshot


HISTORY_ROOT = Path("cache/beton_altenar/history")
ODDSPAPI_BOOKMAKER = "1xbet"
SNAPSHOT_LABEL = "T24"
ASYNC_THRESHOLD_SECONDS = 3600


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(f"Invalid --date value: {value}; expected YYYY-MM-DD") from exc


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None


def _parse_timestamp(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def load_oddspapi_capture_evidence(target_date: date) -> dict:
    """Load only already-frozen OddsPapi filesystem evidence."""
    root = (
        Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"
        / "shadow" / target_date.isoformat() / ODDSPAPI_BOOKMAKER / SNAPSHOT_LABEL
    )
    manifest_path = root / "target_manifest.json"
    board_path = root / "fixture_board.json"
    manifest = _read_json(manifest_path)
    board_payload = _read_json(board_path)
    if not isinstance(manifest, dict) or board_payload is None:
        return {
            "available": False,
            "root": root,
            "manifest": {},
            "board": [],
            "board_matches": {},
            "returned_fixture_ids": set(),
            "cached_tournament_ids": set(),
            "captured_at": None,
        }
    board = [row for row in extract_fixtures(board_payload) if isinstance(row, dict)]
    board_matches = {
        int(row["local_match_id"]): row
        for row in (manifest.get("board_matches") or manifest.get("targets") or [])
        if isinstance(row, dict) and row.get("local_match_id") is not None
    }
    returned = set()
    cached_tournaments = set()
    mtimes = [manifest_path.stat().st_mtime, board_path.stat().st_mtime]
    tournament_ids = [str(value) for value in manifest.get("tournament_ids") or []]
    for batch_number, offset in enumerate(range(0, len(tournament_ids), 5), start=1):
        batch = root / f"batch_{batch_number:03d}.json"
        if not batch.exists():
            continue
        mtimes.append(batch.stat().st_mtime)
        cached_tournaments.update(tournament_ids[offset:offset + 5])
        payload = _read_json(batch)
        returned.update(
            str(row["fixtureId"])
            for row in extract_fixtures(payload)
            if isinstance(row, dict) and row.get("fixtureId") is not None
        )
    captured_at = _parse_timestamp(manifest.get("generated_at"))
    if captured_at is None and mtimes:
        captured_at = datetime.fromtimestamp(max(mtimes), tz=ZoneInfo("UTC"))
    return {
        "available": True,
        "root": root,
        "manifest": manifest,
        "board": board,
        "board_matches": board_matches,
        "returned_fixture_ids": returned,
        "cached_tournament_ids": cached_tournaments,
        "captured_at": captured_at,
    }


def _fixture_manifest_row(context, fixture) -> dict:
    if context and context.status == ApiContextStatus.AVAILABLE_VALID:
        return next(
            row for row in context.fixtures if int(row["match_id"]) == fixture.match_id
        )
    return {
        "match_id": fixture.match_id,
        "api_fixture_id": fixture.api_football_fixture_id,
        "kickoff_utc": fixture.kickoff.isoformat(),
        "api_league_name": fixture.league_name,
        "canonical_home_internal_team_id": fixture.home_team_id,
        "canonical_home_name": fixture.home_name,
        "canonical_away_internal_team_id": fixture.away_team_id,
        "canonical_away_name": fixture.away_name,
        "api_home_team_id": fixture.home_api_team_id,
        "api_away_team_id": fixture.away_api_team_id,
        "raw_home_team_id": None,
        "raw_home_name": None,
        "raw_away_team_id": None,
        "raw_away_name": None,
    }


def _frozen_match(row: dict):
    home = SimpleNamespace(name=row["canonical_home_name"])
    away = SimpleNamespace(name=row["canonical_away_name"])
    return SimpleNamespace(
        home_team_id=row.get("canonical_home_internal_team_id"),
        away_team_id=row.get("canonical_away_internal_team_id"),
        home_team=home,
        away_team=away,
        raw_data={"api_football": {"teams": {
            "home": {"id": row.get("raw_home_team_id"), "name": row.get("raw_home_name")},
            "away": {"id": row.get("raw_away_team_id"), "name": row.get("raw_away_name")},
        }}},
    )


def _market_flags(books: dict, match_id: int) -> dict[str, bool]:
    return {
        "1x2": (match_id, "1X2", None) in books,
        "total_2_5": any(
            key[0] == match_id and key[1] == "TOTALS" and float(key[2]) == 2.5
            for key in books if key[2] is not None
        ),
        "btts": (match_id, "BTTS", None) in books,
    }


def _candidate_identity_compatible(source: str, candidate: dict) -> bool:
    if source == "BETON":
        return bool(
            candidate["home_identity_supported"]
            and candidate["away_identity_supported"]
            and not candidate["semantic_identity_conflict"]
        )
    return bool(
        candidate["exact_or_safe_home"]
        and candidate["exact_or_safe_away"]
        and not candidate["semantic_identity_conflict"]
    )


def _candidate_is_assigned_elsewhere(source: str, candidate: dict) -> bool:
    if source == "BETON":
        return bool(candidate["assigned_to_different_fixture"])
    return bool(candidate["competing_mapped_api_fixture_ids"])


def _primary_candidate(source: str, candidates: list[dict]) -> dict | None:
    """Choose one diagnostic candidate without promoting it to a match.

    An already-assigned event that is plainly a different identity remains useful
    collision evidence, but cannot displace a plausible candidate for this target.
    A genuinely shared source fixture remains eligible, so true one-to-one conflicts
    are still attributed to that exact candidate.
    """
    if not candidates:
        return None
    eligible = [
        candidate for candidate in candidates
        if not _candidate_is_assigned_elsewhere(source, candidate)
        or _candidate_identity_compatible(source, candidate)
    ]
    # If every nearby event is already assigned to a clearly different API
    # identity, there is no defensible primary candidate.  They remain visible
    # exclusively as secondary collisions.
    if not eligible:
        return None
    pool = eligible
    id_key = "event_id" if source == "BETON" else "fixture_id"
    return min(pool, key=lambda candidate: (
        candidate["kickoff_delta_seconds"],
        not candidate["competition_compatible"],
        not _candidate_identity_compatible(source, candidate),
        not candidate["structural_compatible"],
        -min(candidate["home_similarity"], candidate["away_similarity"]),
        -(candidate["home_similarity"] + candidate["away_similarity"]),
        str(candidate[id_key]),
    ))


def _primary_candidate_rejection(source: str, candidate: dict | None, source_row: dict) -> str:
    if candidate is None:
        return "NOT_QUERIED" if source == "ODDSPAPI" and source_row["query_state"] == "NOT_QUERIED" else "OTHER"
    if _candidate_is_assigned_elsewhere(source, candidate):
        return "ONE_TO_ONE_CONFLICT"
    if not _candidate_identity_compatible(source, candidate):
        return "TEAM_IDENTITY"
    if not candidate["competition_compatible"]:
        return "COMPETITION"
    if not candidate["structural_compatible"]:
        return "STRUCTURAL"
    if source == "BETON":
        if (
            candidate["one_to_one_mapping_conflict"]
            or candidate["safe_resolution_outcome"] == MatchClassification.AMBIGUOUS.value
        ):
            return "AMBIGUOUS"
        has_market = any((
            candidate["candidate_has_complete_1x2"],
            candidate["candidate_has_complete_total_2_5"],
            candidate["candidate_has_complete_btts"],
        ))
    else:
        if "margin" in candidate["failed_gates"]:
            return "AMBIGUOUS"
        if not candidate["candidate_was_queried"]:
            return "NOT_QUERIED"
        has_market = any((
            candidate["candidate_has_1x2"],
            candidate["candidate_has_total_2_5"],
            candidate["candidate_has_btts"],
        ))
    return "NONE" if has_market else "NO_MARKET"


def _primary_first(candidates: list[dict], primary: dict | None) -> list[dict]:
    if primary is None:
        return candidates
    return [primary, *(candidate for candidate in candidates if candidate is not primary)]


def _api_coverage(fixtures, rows_by_match, manifest_rows):
    result = {}
    for fixture in fixtures:
        snapshot = rows_by_match.get(fixture.match_id)
        if snapshot is None:
            result[fixture.match_id] = {
                "states": ["NO_USABLE_ODDS"],
                "usable": False,
                "snapshot_present": False,
                "captured_at": None,
                "direction_consistency": "NOT_AVAILABLE",
                "direction_reason": "NO_API_FOOTBALL_ODDS_SNAPSHOT",
                "direction_unsafe": False,
                "unsafe_1x2_present": False,
            }
            continue
        row = manifest_rows[fixture.match_id]
        frozen = _frozen_match(row)
        external_ids = {
            frozen.home_team_id: row.get("api_home_team_id"),
            frozen.away_team_id: row.get("api_away_team_id"),
        }
        consistency = assess_fixture_side_consistency(
            frozen,
            external_team_ids=external_ids,
            capture_raw_data=snapshot.raw_data,
        )
        all_books = (
            api_books_from_snapshot(snapshot)
            if getattr(snapshot, "available", True)
            else {}
        )
        accepted, excluded = partition_api_books_by_direction_safety(all_books, consistency)
        flags = _market_flags(accepted, fixture.match_id)
        states = []
        if flags["1x2"]:
            states.append("HAS_USABLE_1X2")
        if flags["total_2_5"]:
            states.append("HAS_USABLE_TOTAL_2_5")
        if flags["btts"]:
            states.append("HAS_USABLE_BTTS")
        unsafe_1x2 = (fixture.match_id, "1X2", None) in excluded
        if not consistency.is_direction_safe and unsafe_1x2:
            states.append("DIRECTION_UNSAFE")
        if not any(flags.values()):
            states.append("NO_USABLE_ODDS")
        result[fixture.match_id] = {
            "states": states,
            "usable": any(flags.values()),
            "snapshot_present": True,
            "captured_at": snapshot.captured_at,
            "direction_consistency": consistency.classification.value,
            "direction_reason": consistency.reason,
            "direction_unsafe": not consistency.is_direction_safe,
            "unsafe_1x2_present": unsafe_1x2,
        }
    return result


def _oddspapi_coverage(fixtures, snapshots_by_match, quotes, cache):
    books = oddspapi_books(quotes)
    snapshots_by_fixture_id = {}
    for row in snapshots_by_match.values():
        snapshots_by_fixture_id.setdefault(str(row.fixture_id), []).append(row)
    quote_snapshot_ids = {row.oddspapi_snapshot_id for row in quotes}
    mapped_matches_by_fixture_id = {}
    for match_id, row in cache["board_matches"].items():
        source_fixture_id = str(row.get("fixture_id") or "")
        if source_fixture_id:
            mapped_matches_by_fixture_id.setdefault(source_fixture_id, set()).add(match_id)
    result = {}
    for fixture in fixtures:
        snapshot = snapshots_by_match.get(fixture.match_id)
        flags = _market_flags(books, fixture.match_id)
        if snapshot is not None and not getattr(snapshot, "available", True):
            flags = {key: False for key in flags}
        states = []
        if flags["1x2"]:
            states.append("HAS_USABLE_1X2")
        if flags["total_2_5"]:
            states.append("HAS_USABLE_TOTAL_2_5")
        if flags["btts"]:
            states.append("HAS_USABLE_BTTS")
        candidates = oddspapi_candidate_diagnostics(
            fixture, cache["board"], fixtures, limit=None,
        ) if cache["available"] else []
        for candidate in candidates:
            source_fixture_id = candidate["fixture_id"]
            source_snapshots = snapshots_by_fixture_id.get(source_fixture_id, [])
            candidate_match_ids = {row.match_id for row in source_snapshots}
            candidate_flags = {
                "1x2": any((match_id, "1X2", None) in books for match_id in candidate_match_ids),
                "total_2_5": any(
                    (match_id, "TOTALS", key[2]) in books and float(key[2]) == 2.5
                    for match_id in candidate_match_ids for key in books
                    if key[0] == match_id and key[1] == "TOTALS" and key[2] is not None
                ),
                "btts": any((match_id, "BTTS", None) in books for match_id in candidate_match_ids),
            }
            mapped_matches = mapped_matches_by_fixture_id.get(source_fixture_id, set()) | candidate_match_ids
            competing = sorted(match_id for match_id in mapped_matches if match_id != fixture.match_id)
            candidate["candidate_was_queried"] = bool(
                candidate["tournament_id"] in cache["cached_tournament_ids"]
            )
            candidate["candidate_returned_detailed_odds"] = (
                source_fixture_id in cache["returned_fixture_ids"]
            )
            candidate["candidate_has_canonical_quotes"] = any(
                getattr(row, "pk", None) in quote_snapshot_ids for row in source_snapshots
            )
            candidate["candidate_has_1x2"] = candidate_flags["1x2"]
            candidate["candidate_has_total_2_5"] = candidate_flags["total_2_5"]
            candidate["candidate_has_btts"] = candidate_flags["btts"]
            candidate["competing_mapped_api_fixture_ids"] = competing
            candidate["one_to_one_mapping_conflict"] = bool(competing)
            candidate["concrete_identity_candidate"] = bool(
                candidate["kickoff_delta_seconds"] <= LEGACY_TRUSTED_DELTA_MINUTES * 60
                and candidate["competition_compatible"]
                and candidate["structural_compatible"]
                and candidate["exact_or_safe_home"]
                and candidate["exact_or_safe_away"]
                and not candidate["semantic_identity_conflict"]
                and not competing
            )
            candidate["candidate_availability_classification"] = (
                "MATCHING_PROBLEM_WITH_ODDS_AVAILABLE"
                if candidate["concrete_identity_candidate"] and any(candidate_flags.values()) else
                "IDENTITY_RECOVERABLE_BUT_NO_ODDS_AVAILABLE"
                if candidate["concrete_identity_candidate"] else
                "UNSAFE_OR_INSUFFICIENT_IDENTITY_EVIDENCE"
            )
        primary_candidate = _primary_candidate("ODDSPAPI", candidates)
        candidates = _primary_first(candidates, primary_candidate)
        returned_fixture = snapshot.fixture_id if snapshot else None
        rejection = None
        if snapshot is not None:
            query_state = "QUERIED_HAS_ODDS" if any(flags.values()) else "QUERIED_NO_ODDS"
            if not any(flags.values()):
                states.append("QUERIED_NO_ODDS")
            captured_at = snapshot.captured_at
            rejection = getattr(snapshot, "normalization_error", "") or (
                "DETAILED_RESPONSE_HAS_NO_COMPLETE_CANONICAL_MARKET"
                if not any(flags.values()) else None
            )
        else:
            board_match = cache["board_matches"].get(fixture.match_id)
            captured_at = cache["captured_at"]
            if not cache["available"]:
                query_state = "NOT_QUERIED"
                rejection = "NO_FROZEN_ODDSPAPI_CAPTURE_EVIDENCE"
            elif board_match is None:
                query_state = "UNMATCHED_OR_AMBIGUOUS"
                if not candidates:
                    rejection = "NO_BOARD_FIXTURE_WITHIN_20_MINUTES"
                elif candidates[0]["rejection_reason"] == "ACCEPTED_BY_LEGACY_GATES":
                    rejection = "NOT_IN_FROZEN_BOARD_MATCHES:ONE_TO_ONE_OR_MAPPING_CONFLICT"
                else:
                    rejection = candidates[0]["rejection_reason"]
            else:
                returned_fixture = str(board_match.get("fixture_id") or "") or None
                tournament = str(board_match.get("tournament_id") or "")
                if board_match.get("global_has_odds") is False:
                    query_state = "QUERIED_NO_ODDS"
                    rejection = "FIXTURE_BOARD_HAS_ODDS_FALSE"
                elif tournament not in cache["cached_tournament_ids"]:
                    query_state = "NOT_QUERIED"
                    rejection = "DETAILED_BATCH_NOT_CAPTURED"
                elif returned_fixture not in cache["returned_fixture_ids"]:
                    query_state = "QUERIED_NO_ODDS"
                    rejection = "DETAILED_BATCH_QUERIED_FIXTURE_NOT_RETURNED"
                else:
                    query_state = "QUERIED_NO_ODDS"
                    rejection = "DETAILED_FIXTURE_RETURNED_WITHOUT_STORED_USABLE_MARKET"
            states.append(query_state)
        result[fixture.match_id] = {
            "states": states,
            "query_state": query_state,
            "usable": any(flags.values()),
            "captured_at": captured_at,
            "returned_fixture_id": returned_fixture,
            "candidate_state": "CANDIDATES_PRESENT" if candidates else "NO_CANDIDATE_EVIDENCE",
            "rejection_reason": rejection,
            "candidates": candidates,
            "primary_candidate": primary_candidate,
            "safe_mapping_available": snapshot is not None or cache["board_matches"].get(fixture.match_id) is not None,
            "concrete_identity_candidate": bool(
                primary_candidate and primary_candidate["concrete_identity_candidate"]
            ),
            "candidate_has_usable_odds": bool(
                primary_candidate
                and primary_candidate["concrete_identity_candidate"]
                and any((
                    primary_candidate["candidate_has_1x2"],
                    primary_candidate["candidate_has_total_2_5"],
                    primary_candidate["candidate_has_btts"],
                ))
            ),
            "unsafe_identity_candidate": bool(
                primary_candidate and (
                    primary_candidate["semantic_identity_conflict"]
                    or primary_candidate["one_to_one_mapping_conflict"]
                    or (
                        primary_candidate["rejection_reason"] == "ACCEPTED_BY_LEGACY_GATES"
                        and not primary_candidate["concrete_identity_candidate"]
                    )
                )
            ),
        }
    return result


def _beton_coverage(fixtures, events, resolution, captured_at):
    books = beton_books_from_matches(resolution.safe_results, captured_at)
    safe_by_match = {
        row.fixture.match_id: row
        for row in resolution.safe_results
        if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and row.fixture
    }
    alias_pairs = frozenset({
        (
            str(event_id),
            normalize_team_name(row.get("beton_name")),
            normalize_team_name(row.get("api_football_name")),
        )
        for row in resolution.team_report.get("true_alias_candidates", [])
        for event_id in row.get("event_ids", [])
    })
    result = {}
    for fixture in fixtures:
        flags = _market_flags(books, fixture.match_id)
        safe = safe_by_match.get(fixture.match_id)
        # Candidate-scoped alias evidence is passed only for the exact source
        # name/API name pair observed on this event.  Evidence elsewhere cannot
        # promote this fixture.
        candidates = beton_candidate_diagnostics(
            fixture, events, resolution, limit=None, alias_pairs=alias_pairs,
        )
        primary_candidate = _primary_candidate("BETON", candidates)
        candidates = _primary_first(candidates, primary_candidate)
        if safe:
            states = []
            if flags["1x2"]:
                states.append("SAFE_MATCH_HAS_1X2")
            if flags["total_2_5"]:
                states.append("SAFE_MATCH_HAS_TOTAL_2_5")
            if flags["btts"]:
                states.append("SAFE_MATCH_HAS_BTTS")
            if not any(flags.values()):
                states.append("SAFE_MATCH_NO_MARKET")
            state = states[-1] if not any(flags.values()) else states[0]
            rejection = None if any(flags.values()) else "SAFE_EVENT_HAS_NO_COMPLETE_USABLE_CANONICAL_MARKET"
        else:
            state = beton_unresolved_state(candidates)
            states = [state]
            rejection = candidates[0]["rejection_reason"] if candidates else "NO_EVENT_WITHIN_20_MINUTES"
        result[fixture.match_id] = {
            "states": states,
            "state": state,
            "usable": any(flags.values()),
            "captured_at": captured_at,
            "candidates": candidates,
            "event_exists_near_kickoff": bool(candidates),
            "candidate_event_ids": [row["event_id"] for row in candidates],
            "rejection_reason": rejection,
            "primary_candidate": primary_candidate,
            "safe_classification": (
                MatchClassification.MATCHED_HIGH_CONFIDENCE.value if safe else (
                    candidates[0]["safe_resolution_outcome"] if candidates else MatchClassification.UNMATCHED.value
                )
            ),
            "safe_rule_available": bool(safe),
            "alias_evidence_pending": any(
                candidate["concrete_identity_candidate"]
                and (candidate["home_rule"] == "NO_SAFE_RULE" or candidate["away_rule"] == "NO_SAFE_RULE")
                for candidate in candidates
            ),
            "concrete_identity_candidate": bool(safe) or bool(
                primary_candidate and primary_candidate["concrete_identity_candidate"]
            ),
            "candidate_has_usable_odds": bool(
                primary_candidate
                and primary_candidate["concrete_identity_candidate"]
                and any((
                    primary_candidate["candidate_has_complete_1x2"],
                    primary_candidate["candidate_has_complete_total_2_5"],
                    primary_candidate["candidate_has_complete_btts"],
                ))
            ),
            "unsafe_identity_candidate": bool(
                primary_candidate and (
                    primary_candidate["semantic_identity_conflict"]
                    or primary_candidate["assigned_to_different_fixture"]
                    or primary_candidate["one_to_one_mapping_conflict"]
                )
            ),
        }
    return result


def _apply_cross_source_corroboration(fixtures, beton, oddspapi):
    """Annotate exact, independent agreement; never alter a source mapping."""
    def linked_to_api(source_name, api_name):
        comparison = compare_team_names(source_name, api_name)
        if (
            comparison.source.punctuation_normalized
            == comparison.candidate.punctuation_normalized
            or comparison.safe_rule is not None
        ):
            return True
        source_tokens = set(comparison.source.lexical_tokens)
        api_tokens = set(comparison.candidate.lexical_tokens)
        # Deterministic containment is used only for corroboration.  No fuzzy
        # score can promote a candidate, and empty/generic overlap is rejected.
        return bool(source_tokens and api_tokens) and (
            source_tokens <= api_tokens or api_tokens <= source_tokens
        )

    for fixture in fixtures:
        beton_row = beton[fixture.match_id]
        odds_row = oddspapi[fixture.match_id]
        strong_pairs = []
        beton_primary = beton_row.get("primary_candidate") or next(
            iter(beton_row["candidates"]), None,
        )
        odds_primary = odds_row.get("primary_candidate") or next(
            iter(odds_row["candidates"]), None,
        )
        for beton_candidate in [beton_primary] if beton_primary else []:
            beton_eligible = (
                beton_candidate["competition_safely_aligned"]
                and beton_candidate["structural_compatible"]
                and not beton_candidate["semantic_identity_conflict"]
                and not beton_candidate["assigned_to_different_fixture"]
                and not beton_candidate["one_to_one_mapping_conflict"]
            )
            if not beton_eligible:
                continue
            for odds_candidate in [odds_primary] if odds_primary else []:
                odds_eligible = (
                    odds_candidate["competition_compatible"]
                    and odds_candidate["structural_compatible"]
                    and not odds_candidate["semantic_identity_conflict"]
                    and not odds_candidate["one_to_one_mapping_conflict"]
                    and odds_candidate["kickoff_delta_seconds"]
                    <= LEGACY_TRUSTED_DELTA_MINUTES * 60
                )
                exact_source_orientation = (
                    normalize_team_name(beton_candidate["home"])
                    == normalize_team_name(odds_candidate["home"])
                    and normalize_team_name(beton_candidate["away"])
                    == normalize_team_name(odds_candidate["away"])
                )
                api_linked = (
                    linked_to_api(beton_candidate["home"], fixture.home_name)
                    and linked_to_api(beton_candidate["away"], fixture.away_name)
                    and linked_to_api(odds_candidate["home"], fixture.home_name)
                    and linked_to_api(odds_candidate["away"], fixture.away_name)
                )
                if odds_eligible and exact_source_orientation and api_linked:
                    strong_pairs.append((beton_candidate, odds_candidate))
        strong = len(strong_pairs) == 1
        beton_row["multi_source_strong_identity"] = strong
        odds_row["multi_source_strong_identity"] = strong
        if strong:
            beton_candidate, odds_candidate = strong_pairs[0]
            beton_candidate["multi_source_strong_identity"] = True
            odds_candidate["multi_source_strong_identity"] = True
            beton_candidate["candidate_availability_classification"] = (
                "MATCHING_PROBLEM_WITH_ODDS_AVAILABLE"
                if any((
                    beton_candidate["candidate_has_complete_1x2"],
                    beton_candidate["candidate_has_complete_total_2_5"],
                    beton_candidate["candidate_has_complete_btts"],
                )) else "IDENTITY_RECOVERABLE_BUT_NO_ODDS_AVAILABLE"
            )
            odds_candidate["candidate_availability_classification"] = (
                "MATCHING_PROBLEM_WITH_ODDS_AVAILABLE"
                if any((
                    odds_candidate["candidate_has_1x2"],
                    odds_candidate["candidate_has_total_2_5"],
                    odds_candidate["candidate_has_btts"],
                )) else "IDENTITY_RECOVERABLE_BUT_NO_ODDS_AVAILABLE"
            )
            beton_row["concrete_identity_candidate"] = True
            odds_row["concrete_identity_candidate"] = True
            beton_row["candidate_has_usable_odds"] = any((
                beton_candidate["candidate_has_complete_1x2"],
                beton_candidate["candidate_has_complete_total_2_5"],
                beton_candidate["candidate_has_complete_btts"],
            ))
            odds_row["candidate_has_usable_odds"] = any((
                odds_candidate["candidate_has_1x2"],
                odds_candidate["candidate_has_total_2_5"],
                odds_candidate["candidate_has_btts"],
            ))


def _collision_record(source, fixture, candidate):
    if source == "BETON":
        competing = candidate["safe_resolution_match_id"]
        competing_ids = [competing] if competing is not None else []
        source_fixture_id = candidate["event_id"]
    else:
        competing_ids = candidate["competing_mapped_api_fixture_ids"]
        source_fixture_id = candidate["fixture_id"]
    return {
        "source": source,
        "target": fixture,
        "competing_api_match_ids": competing_ids,
        "source_fixture_id": source_fixture_id,
        "candidate": candidate,
        "reason": "DUPLICATE_API_FIXTURE_OR_STALE_MAPPING",
    }


def _one_to_one_conflicts(fixture, beton_row, odds_row):
    """Return conflicts belonging to the exact primary candidate only."""
    conflicts = []
    for source, row in (("BETON", beton_row), ("OddsPapi", odds_row)):
        candidate = row.get("primary_candidate")
        if candidate and _candidate_is_assigned_elsewhere(source.upper(), candidate):
            conflicts.append(_collision_record(source, fixture, candidate))
    return conflicts


def _secondary_candidate_collisions(fixture, beton_row, odds_row):
    collisions = []
    for source, row in (("BETON", beton_row), ("OddsPapi", odds_row)):
        primary = row.get("primary_candidate")
        for candidate in row["candidates"]:
            if candidate is primary:
                continue
            if _candidate_is_assigned_elsewhere(source.upper(), candidate):
                collisions.append(_collision_record(source, fixture, candidate))
    return collisions


class Command(BaseCommand):
    help = "Explain every fixture with no usable API-Football, OddsPapi, or BETON odds"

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

        history = discover_snapshots(HISTORY_ROOT)
        snapshot = next(
            (row for row in canonical_daily_snapshots(history) if row.local_date == target_date),
            None,
        )
        self.stdout.write("MAGICSCORE UNRESOLVED COVERAGE AUDIT v2")
        self.stdout.write(f"local_date: {target_date.isoformat()} ({settings.TIME_ZONE})")
        self.stdout.write("mode: STRICTLY OFFLINE / READ-ONLY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("aliases persisted: 0")
        self.stdout.write(
            f"material capture difference threshold seconds: {ASYNC_THRESHOLD_SECONDS}"
        )
        if snapshot is None:
            self.stdout.write("\nAPI CONTEXT")
            self.stdout.write("status: BETON_SNAPSHOT_MISSING")
            self.stdout.write("reconstruction: NOT_AVAILABLE")
            self.stdout.write("fixture universe: NOT_AVAILABLE (fail-closed)")
            return

        context = load_snapshot_api_context(snapshot)
        self.stdout.write("\nAPI CONTEXT")
        if context.status == ApiContextStatus.AVAILABLE_VALID:
            manifest = context.manifest or {}
            fixtures = fixtures_from_api_context(context)
            self.stdout.write("status: AVAILABLE_VALID")
            self.stdout.write(f"schema: {manifest['schema_version']}")
            self.stdout.write(f"manifest captured_at: {manifest['manifest_captured_at']}")
            self.stdout.write(f"BETON captured_at: {manifest['beton_snapshot_captured_at']}")
            self.stdout.write(f"capture delta seconds: {manifest['capture_delta_seconds']}")
            self.stdout.write(f"fixtures frozen: {manifest['fixture_count']}")
            self.stdout.write(f"manifest sha256: {manifest['manifest_sha256']}")
            self.stdout.write(f"BETON snapshot sha256: {manifest['beton_snapshot_sha256']}")
            self.stdout.write("reconstruction: IMMUTABLE_CAPTURE_TIME_CONTEXT")
        elif context.status == ApiContextStatus.MISSING_LEGACY:
            self.stdout.write("status: LEGACY_CONTEXT_MISSING")
            self.stdout.write("reconstruction: NOT_AVAILABLE")
            if not options["allow_legacy_current_db"]:
                self.stdout.write("fixture universe: NOT_AVAILABLE (fail-closed)")
                return
            self.stdout.write(self.style.WARNING("NON_REPRODUCIBLE_CURRENT_DB_FALLBACK"))
            day_start, day_end = local_day_bounds(target_date, settings.TIME_ZONE)
            fixtures = BetonAuditCommand()._load_api_fixtures([], start=day_start, end=day_end)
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

        odds_snapshots = list(OddsPapiOddsSnapshot.objects.filter(
            match_id__in=fixture_ids,
            bookmaker__iexact=ODDSPAPI_BOOKMAKER,
            snapshot_label=SNAPSHOT_LABEL,
        ).order_by("match_id", "-captured_at", "-pk"))
        odds_by_match = {}
        for row in odds_snapshots:
            odds_by_match.setdefault(row.match_id, row)
        quotes = list(CanonicalOddsQuote.objects.filter(
            oddspapi_snapshot__in=list(odds_by_match.values()),
            provider="oddspapi",
            bookmaker__iexact=ODDSPAPI_BOOKMAKER,
            snapshot_label=SNAPSHOT_LABEL,
        ).select_related("oddspapi_snapshot").order_by("match_id", "pk"))

        odds_cache = load_oddspapi_capture_evidence(target_date)
        api = _api_coverage(fixtures, api_by_match, manifest_rows)
        oddspapi = _oddspapi_coverage(fixtures, odds_by_match, quotes, odds_cache)
        beton = _beton_coverage(fixtures, events, resolution, snapshot.captured_at)
        _apply_cross_source_corroboration(fixtures, beton, oddspapi)

        none_records = []
        for fixture in fixtures:
            match_id = fixture.match_id
            if api[match_id]["usable"] or oddspapi[match_id]["usable"] or beton[match_id]["usable"]:
                continue
            asynchronous = materially_asynchronous(
                (api[match_id]["captured_at"], oddspapi[match_id]["captured_at"], beton[match_id]["captured_at"]),
                threshold_seconds=ASYNC_THRESHOLD_SECONDS,
            )
            primary, secondary = classify_root_cause(
                api=api[match_id], oddspapi=oddspapi[match_id], beton=beton[match_id],
                asynchronous=asynchronous,
            )
            recoverability = recoverability_for(
                primary=primary, beton=beton[match_id], oddspapi=oddspapi[match_id],
            )
            primary_conflicts = _one_to_one_conflicts(
                fixture, beton[match_id], oddspapi[match_id],
            )
            secondary_collisions = _secondary_candidate_collisions(
                fixture, beton[match_id], oddspapi[match_id],
            )
            beton_rejection = _primary_candidate_rejection(
                "BETON", beton[match_id].get("primary_candidate"), beton[match_id],
            )
            odds_rejection = _primary_candidate_rejection(
                "ODDSPAPI", oddspapi[match_id].get("primary_candidate"), oddspapi[match_id],
            )
            none_records.append({
                "fixture": fixture,
                "api": api[match_id],
                "oddspapi": oddspapi[match_id],
                "beton": beton[match_id],
                "asynchronous": asynchronous,
                "primary_root_cause": primary,
                "secondary_reasons": secondary,
                "recoverability": recoverability,
                "recovery_dimensions": recovery_dimensions(recoverability),
                "primary_candidate_rejections": {
                    "BETON": beton_rejection,
                    "ODDSPAPI": odds_rejection,
                },
                "one_to_one_conflicts": primary_conflicts,
                "secondary_candidate_collisions": secondary_collisions,
            })
            if primary_conflicts:
                recovery_reason = "ONE_TO_ONE_MAPPING_CONFLICT"
            elif "TEAM_IDENTITY" in {beton_rejection, odds_rejection}:
                recovery_reason = (
                    "MULTI_SOURCE_IDENTITY_EVIDENCE"
                    if beton[match_id].get("multi_source_strong_identity")
                    else "TEAM_IDENTITY_RULE_MISSING"
                )
            else:
                recovery_reason = recoverability
            none_records[-1]["recoverability_reason"] = recovery_reason

        covered = len(fixtures) - len(none_records)
        counts = root_cause_counts(none_records)
        recovery_counts = {
            label: sum(row["recovery_dimensions"][label] for row in none_records)
            for label in RECOVERY_SUMMARY_LABELS
        }
        multi_source_count = sum(
            row["beton"].get("multi_source_strong_identity", False)
            for row in none_records
        )
        conflict_count = sum(len(row["one_to_one_conflicts"]) for row in none_records)
        secondary_collision_count = sum(
            len(row["secondary_candidate_collisions"]) for row in none_records
        )
        odds_recoverable = recovery_counts["ODDS_RECOVERABLE_WITH_EXISTING_DATA"]
        potential_covered = covered + odds_recoverable

        self.stdout.write("\nUNRESOLVED COVERAGE SUMMARY")
        self.stdout.write(f"fixture universe: {len(fixtures)}")
        self.stdout.write(f"any-source covered: {covered}")
        self.stdout.write(f"NONE: {len(none_records)}")
        self.stdout.write(
            f"coverage pct: {(100.0 * covered / len(fixtures)) if fixtures else 0.0:.2f}%"
        )
        self.stdout.write("\nNONE ROOT CAUSES:")
        for cause in ROOT_CAUSES:
            self.stdout.write(f"{cause}: {counts[cause]}")
        self.stdout.write("\nRECOVERY SUMMARY")
        self.stdout.write(f"NONE total: {len(none_records)}")
        for label in RECOVERY_SUMMARY_LABELS:
            self.stdout.write(f"{label}: {recovery_counts[label]}")
        self.stdout.write(f"STRONG MULTI-SOURCE IDENTITY CANDIDATES: {multi_source_count}")
        self.stdout.write(f"PRIMARY ONE-TO-ONE CONFLICTS: {conflict_count}")
        self.stdout.write(f"SECONDARY CANDIDATE COLLISIONS: {secondary_collision_count}")
        self.stdout.write(
            "Potential coverage after SAFE existing-data recovery: "
            f"{covered} + {odds_recoverable} = {potential_covered} "
            f"({(100.0 * potential_covered / len(fixtures)) if fixtures else 0.0:.2f}%)"
        )

        self.stdout.write("\nNONE_ANY_SOURCE DETAILS")
        for row in none_records[:options["examples"]]:
            fixture = row["fixture"]
            api_row = row["api"]
            odds_row = row["oddspapi"]
            beton_row = row["beton"]
            self.stdout.write("\n" + "-" * 70)
            self.stdout.write(
                f"match_id={fixture.match_id} api_fixture_id={fixture.api_football_fixture_id} "
                f"kickoff={fixture.kickoff.isoformat()}"
            )
            self.stdout.write(
                f"competition={fixture.league_name or 'N/A'} home={fixture.home_name} away={fixture.away_name}"
            )
            self.stdout.write(f"primary_root_cause={row['primary_root_cause']}")
            self.stdout.write(f"secondary_reasons={','.join(row['secondary_reasons']) or 'NONE'}")
            self.stdout.write(f"recoverability={row['recoverability']}")
            self.stdout.write(f"recoverability_reason={row['recoverability_reason']}")
            self.stdout.write(
                "identity_recoverable_with_existing_evidence="
                f"{row['recovery_dimensions']['IDENTITY_RECOVERABLE_WITH_EXISTING_EVIDENCE']}"
            )
            if row["asynchronous"]:
                self.stdout.write("ASYNCHRONOUS_CAPTURE_EVIDENCE")
            self.stdout.write(
                "timestamps: "
                f"API={api_row['captured_at'].isoformat() if api_row['captured_at'] else 'N/A'} "
                f"OddsPapi={odds_row['captured_at'].isoformat() if odds_row['captured_at'] else 'N/A'} "
                f"BETON={beton_row['captured_at'].isoformat() if beton_row['captured_at'] else 'N/A'}"
            )
            self.stdout.write("API:")
            self.stdout.write(f"  coverage state: {','.join(api_row['states'])}")
            self.stdout.write(
                f"  direction consistency: {api_row['direction_consistency']} "
                f"reason={api_row['direction_reason']}"
            )
            self.stdout.write("OddsPapi:")
            self.stdout.write(f"  coverage state: {','.join(odds_row['states'])}")
            self.stdout.write(f"  query state: {odds_row['query_state']}")
            self.stdout.write(f"  candidate state: {odds_row['candidate_state']}")
            self.stdout.write(f"  returned fixture: {odds_row['returned_fixture_id'] or 'N/A'}")
            self.stdout.write(f"  exact rejection reason: {odds_row['rejection_reason'] or 'N/A'}")
            self.stdout.write("BETON:")
            self.stdout.write(f"  coverage state: {','.join(beton_row['states'])}")
            self.stdout.write(f"  source event near kickoff: {beton_row['event_exists_near_kickoff']}")
            self.stdout.write(f"  candidate event ids: {beton_row['candidate_event_ids']}")
            self.stdout.write(f"  safe resolver classification: {beton_row['safe_classification']}")
            self.stdout.write(f"  exact rejection reason: {beton_row['rejection_reason']}")
            beton_primary = beton_row.get("primary_candidate")
            self.stdout.write("PRIMARY BETON CANDIDATE")
            if beton_primary is None:
                self.stdout.write("  candidate_id=N/A")
            else:
                self.stdout.write(
                    f"  candidate_id={beton_primary['event_id']} "
                    f"{beton_primary['home']} vs {beton_primary['away']}"
                )
                self.stdout.write(
                    f"  kickoff_delta_seconds={beton_primary['kickoff_delta_seconds']} "
                    f"kickoff_compatible={beton_primary['kickoff_delta_seconds'] == 0} "
                    f"competition_compatible={beton_primary['competition_compatible']} "
                    f"both_side_identities_compatible="
                    f"{_candidate_identity_compatible('BETON', beton_primary)} "
                    f"structural_compatible={beton_primary['structural_compatible']}"
                )
                self.stdout.write(
                    f"  stored_odds_available={any((beton_primary['candidate_has_complete_1x2'], beton_primary['candidate_has_complete_total_2_5'], beton_primary['candidate_has_complete_btts']))} "
                    f"one_to_one_conflict={_candidate_is_assigned_elsewhere('BETON', beton_primary)} "
                    f"identity_strength=({beton_primary['home_similarity']:.3f},{beton_primary['away_similarity']:.3f})"
                )
            self.stdout.write(
                "  PRIMARY_CANDIDATE_REJECTION: "
                f"{row['primary_candidate_rejections']['BETON']}"
            )
            self.stdout.write("  BETON nearest candidates (diagnostic only; never promoted):")
            for candidate in beton_row["candidates"][:3]:
                self.stdout.write(
                    f"    event_id={candidate['event_id']} "
                    f"BETON={candidate['home']} vs {candidate['away']} "
                    f"delta_seconds={candidate['kickoff_delta_seconds']} "
                    f"competition={candidate['competition'] or 'N/A'} "
                    f"competition_compatible={candidate['competition_compatible']}"
                )
                self.stdout.write(
                    "      candidate_has_complete_1x2="
                    f"{candidate['candidate_has_complete_1x2']} "
                    "candidate_has_complete_total_2_5="
                    f"{candidate['candidate_has_complete_total_2_5']} "
                    "candidate_has_complete_btts="
                    f"{candidate['candidate_has_complete_btts']}"
                )
                self.stdout.write(
                    "      candidate_availability_classification="
                    f"{candidate['candidate_availability_classification']}"
                )
                self.stdout.write(
                    f"      home_normalized={candidate['home_normalized']} -> "
                    f"{candidate['canonical_home_normalized']} "
                    f"home_rule={candidate['home_rule']} "
                    f"away_normalized={candidate['away_normalized']} -> "
                    f"{candidate['canonical_away_normalized']} "
                    f"away_rule={candidate['away_rule']} "
                    f"structural_compatible={candidate['structural_compatible']}"
                )
                self.stdout.write(
                    f"      baseline={candidate['baseline_classification']} "
                    f"pair_baseline={candidate['pair_baseline_classification']} "
                    f"safe_outcome={candidate['safe_resolution_outcome']} "
                    f"rejection={candidate['rejection_reason']}"
                )
            odds_primary = odds_row.get("primary_candidate")
            self.stdout.write("PRIMARY ODDSPAPI CANDIDATE")
            if odds_primary is None:
                self.stdout.write("  candidate_id=N/A")
            else:
                self.stdout.write(
                    f"  candidate_id={odds_primary['fixture_id']} "
                    f"{odds_primary['home']} vs {odds_primary['away']}"
                )
                self.stdout.write(
                    f"  kickoff_delta_seconds={odds_primary['kickoff_delta_seconds']} "
                    f"kickoff_compatible={odds_primary['kickoff_delta_seconds'] == 0} "
                    f"competition_compatible={odds_primary['competition_compatible']} "
                    f"both_side_identities_compatible="
                    f"{_candidate_identity_compatible('ODDSPAPI', odds_primary)} "
                    f"structural_compatible={odds_primary['structural_compatible']}"
                )
                self.stdout.write(
                    f"  stored_odds_available={any((odds_primary['candidate_has_1x2'], odds_primary['candidate_has_total_2_5'], odds_primary['candidate_has_btts']))} "
                    f"one_to_one_conflict={_candidate_is_assigned_elsewhere('ODDSPAPI', odds_primary)} "
                    f"identity_strength=({odds_primary['home_similarity']:.3f},{odds_primary['away_similarity']:.3f})"
                )
            self.stdout.write(
                "  PRIMARY_CANDIDATE_REJECTION: "
                f"{row['primary_candidate_rejections']['ODDSPAPI']}"
            )
            self.stdout.write("  OddsPapi nearest candidates (diagnostic only):")
            for candidate in odds_row["candidates"][:3]:
                self.stdout.write(
                    f"    fixture_id={candidate['fixture_id']} "
                    f"{candidate['home']} vs {candidate['away']} "
                    f"delta_seconds={candidate['kickoff_delta_seconds']} "
                    f"tournament={candidate['tournament'] or 'N/A'} "
                    f"structural_compatible={candidate['structural_compatible']} "
                    f"rejection={candidate['rejection_reason']}"
                )
                self.stdout.write(
                    "      candidate_was_queried="
                    f"{candidate['candidate_was_queried']} "
                    "candidate_returned_detailed_odds="
                    f"{candidate['candidate_returned_detailed_odds']} "
                    "candidate_has_canonical_quotes="
                    f"{candidate['candidate_has_canonical_quotes']}"
                )
                self.stdout.write(
                    "      candidate_has_1x2="
                    f"{candidate['candidate_has_1x2']} "
                    "candidate_has_total_2_5="
                    f"{candidate['candidate_has_total_2_5']} "
                    "candidate_has_btts="
                    f"{candidate['candidate_has_btts']}"
                )
                self.stdout.write(
                    "      candidate_availability_classification="
                    f"{candidate['candidate_availability_classification']}"
                )
            self.stdout.write(
                "SECONDARY_CANDIDATE_COLLISIONS: "
                f"{len(row['secondary_candidate_collisions'])}"
            )

        all_conflicts = [
            conflict for row in none_records for conflict in row["one_to_one_conflicts"]
        ]
        if all_conflicts:
            fixture_by_id = {fixture.match_id: fixture for fixture in fixtures}
            self.stdout.write("\nPRIMARY ONE-TO-ONE CONFLICT DETAILS")
            for conflict in all_conflicts:
                target = conflict["target"]
                candidate = conflict["candidate"]
                self.stdout.write("\nONE_TO_ONE_MAPPING_CONFLICT")
                self.stdout.write(
                    f"target API fixture: match_id={target.match_id} "
                    f"{target.home_name} vs {target.away_name} kickoff={target.kickoff.isoformat()} "
                    f"competition={target.league_name or 'N/A'}"
                )
                competing_text = []
                for match_id in conflict["competing_api_match_ids"]:
                    competing = fixture_by_id.get(match_id)
                    competing_text.append(
                        f"{match_id} ({competing.home_name} vs {competing.away_name})"
                        if competing else str(match_id)
                    )
                self.stdout.write(
                    "competing mapped API fixture: "
                    + (", ".join(competing_text) if competing_text else "N/A")
                )
                self.stdout.write(
                    f"source fixture: source={conflict['source']} "
                    f"id={conflict['source_fixture_id']} "
                    f"{candidate['home']} vs {candidate['away']} "
                    f"kickoff_delta_seconds={candidate['kickoff_delta_seconds']} "
                    f"competition={candidate.get('competition') or candidate.get('tournament') or 'N/A'}"
                )
                self.stdout.write(f"why rejected: {conflict['reason']}")

        if len(none_records) > options["examples"]:
            self.stdout.write(
                f"\nDetailed fixtures shown: {options['examples']} of {len(none_records)}; "
                "summary includes the full universe."
            )
        self.stdout.write("\nSAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("aliases persisted: 0")
        self.stdout.write("production matcher modifications: 0")
