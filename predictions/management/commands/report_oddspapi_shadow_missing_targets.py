"""Report cached OddsPapi fixture-board and detailed-response consistency."""

from __future__ import annotations

import json

from datetime import date as date_type
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.validate_oddspapi_fallback import (
    chunked,
    extract_fixtures,
)
from predictions.management.commands.collect_oddspapi_fallback_shadow import (
    board_has_odds,
)


def _load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CommandError(f"Required cached JSON is missing: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(f"Cannot read cached JSON: {path}") from exc


def _explicit_bookmaker_metadata(fixture):
    """Return board fields that explicitly describe bookmakers, unchanged."""
    return {
        key: value
        for key, value in fixture.items()
        if "bookmaker" in str(key).casefold()
    }


def _contains_bookmaker(value, bookmaker):
    expected = "".join(
        character for character in bookmaker.casefold() if character.isalnum()
    )
    if isinstance(value, dict):
        return any(
            _contains_bookmaker(key, bookmaker)
            or _contains_bookmaker(item, bookmaker)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(_contains_bookmaker(item, bookmaker) for item in value)
    if isinstance(value, str):
        actual = "".join(character for character in value.casefold() if character.isalnum())
        return actual == expected
    return False


def _board_timestamps(fixture):
    return {
        key: value
        for key, value in fixture.items()
        if value is not None
        and (
            str(key).casefold().endswith("at")
            or str(key).casefold().endswith("time")
        )
    }


def build_missing_targets_report(cache_dir):
    """Build a filesystem-only audit of the frozen target response coverage."""
    cache_dir = Path(cache_dir)
    manifest = _load_json(cache_dir / "target_manifest.json")
    board_fixtures = extract_fixtures(_load_json(cache_dir / "fixture_board.json"))
    manifest_target_rows = manifest.get("targets")
    board_match_rows = manifest.get("board_matches", manifest_target_rows)
    tournament_ids = manifest.get("tournament_ids")
    if (
        not isinstance(manifest_target_rows, list)
        or not isinstance(board_match_rows, list)
        or not isinstance(tournament_ids, list)
    ):
        raise CommandError("Frozen target manifest lacks targets or tournament_ids")

    board_by_fixture_id = {}
    duplicate_board_fixture_ids = set()
    for fixture in board_fixtures:
        if not isinstance(fixture, dict) or fixture.get("fixtureId") is None:
            continue
        fixture_id = str(fixture["fixtureId"])
        if fixture_id in board_by_fixture_id:
            duplicate_board_fixture_ids.add(fixture_id)
            continue
        board_by_fixture_id[fixture_id] = fixture

    # Schema v1 manifests contain every board match. Reconstruct the corrected
    # semantic target set from the immutable board cache. Schema v2 targets are
    # already filtered, but applying the same predicate keeps diagnostics honest.
    target_rows = [
        row for row in manifest_target_rows
        if board_has_odds(board_by_fixture_id.get(str(row.get("fixture_id"))))
    ]

    targets_by_tournament = {str(tournament_id): [] for tournament_id in tournament_ids}
    all_target_ids = set()
    for row in target_rows:
        try:
            fixture_id = str(row["fixture_id"])
            tournament_id = str(row["tournament_id"])
        except (KeyError, TypeError) as exc:
            raise CommandError("Frozen target manifest contains an invalid target row") from exc
        if fixture_id in all_target_ids:
            raise CommandError(f"Frozen target manifest repeats fixture_id {fixture_id}")
        if tournament_id not in targets_by_tournament:
            raise CommandError(
                f"Target fixture {fixture_id} references unbatched tournament {tournament_id}"
            )
        all_target_ids.add(fixture_id)
        targets_by_tournament[tournament_id].append(fixture_id)

    response_ids_anywhere = set()
    batch_reports = []
    for batch_number, tournament_batch in enumerate(chunked(tournament_ids, 5), start=1):
        tournament_batch = [str(value) for value in tournament_batch]
        batch_target_ids = {
            fixture_id
            for tournament_id in tournament_batch
            for fixture_id in targets_by_tournament[tournament_id]
        }
        batch_path = cache_dir / f"batch_{batch_number:03d}.json"
        if batch_path.exists():
            fixtures = extract_fixtures(_load_json(batch_path))
            response_ids = {
                str(fixture.get("fixtureId"))
                for fixture in fixtures
                if isinstance(fixture, dict) and fixture.get("fixtureId") is not None
            }
        else:
            response_ids = set()
        response_ids_anywhere.update(response_ids)
        returned_ids = batch_target_ids & response_ids
        missing_ids = batch_target_ids - returned_ids
        batch_reports.append({
            "batch": batch_number,
            "cache_file": batch_path.name,
            "cache_present": batch_path.exists(),
            "tournament_ids": tournament_batch,
            "target_count": len(batch_target_ids),
            "returned_count": len(returned_ids),
            "missing_count": len(missing_ids),
            "returned_fixture_ids": sorted(returned_ids),
            "missing_fixture_ids": sorted(missing_ids),
        })

    tournament_reports = []
    for tournament_id in map(str, tournament_ids):
        target_ids = set(targets_by_tournament[tournament_id])
        returned_ids = target_ids & response_ids_anywhere
        missing_ids = target_ids - returned_ids
        tournament_reports.append({
            "tournament_id": tournament_id,
            "target_count": len(target_ids),
            "returned_count": len(returned_ids),
            "missing_count": len(missing_ids),
            "returned_fixture_ids": sorted(returned_ids),
            "missing_fixture_ids": sorted(missing_ids),
        })

    returned_anywhere = all_target_ids & response_ids_anywhere
    missing_ids = all_target_ids - returned_anywhere

    target_diagnostics = []
    cross_tab = {
        "has_odds_true_returned": 0,
        "has_odds_true_missing": 0,
        "has_odds_false_returned": 0,
        "has_odds_false_missing": 0,
    }
    unclassified_target_ids = []
    tournament_mismatch_fixture_ids = []
    all_board_match_ids = set()
    for target in board_match_rows:
        fixture_id = str(target["fixture_id"])
        all_board_match_ids.add(fixture_id)
        manifest_tournament_id = str(target["tournament_id"])
        board_fixture = board_by_fixture_id.get(fixture_id)
        metadata = (
            _explicit_bookmaker_metadata(board_fixture) if board_fixture else {}
        )
        explicit_1xbet = _contains_bookmaker(metadata, "1xbet")
        global_has_odds = (
            board_fixture.get("hasOdds") if board_fixture is not None else None
        )
        detailed_returned = fixture_id in response_ids_anywhere
        board_tournament_id = (
            str(board_fixture["tournamentId"])
            if board_fixture is not None
            and board_fixture.get("tournamentId") is not None
            else None
        )
        tournament_matches_manifest = (
            board_tournament_id == manifest_tournament_id
            if board_tournament_id is not None
            else None
        )
        if tournament_matches_manifest is False:
            tournament_mismatch_fixture_ids.append(fixture_id)
        if global_has_odds is True:
            classification = "has_odds_true"
        elif global_has_odds is False:
            classification = "has_odds_false"
        else:
            classification = None
            unclassified_target_ids.append(fixture_id)
        if classification is not None:
            suffix = "returned" if detailed_returned else "missing"
            cross_tab[f"{classification}_{suffix}"] += 1

        target_diagnostics.append({
            "fixture_id": fixture_id,
            "tournament_id": board_tournament_id,
            "manifest_tournament_id": manifest_tournament_id,
            "tournament_id_matches_manifest": tournament_matches_manifest,
            "teams": {
                "home": board_fixture.get("participant1Name") if board_fixture else None,
                "away": board_fixture.get("participant2Name") if board_fixture else None,
            },
            "board_fixture_found": board_fixture is not None,
            "global_has_odds": global_has_odds,
            "explicit_bookmaker_availability_metadata": metadata,
            "board_explicit_1xbet": explicit_1xbet,
            "board_provider_timestamps": (
                _board_timestamps(board_fixture) if board_fixture else {}
            ),
            "appeared_in_detailed_batch_response": detailed_returned,
        })

    return {
        "date": manifest.get("date"),
        "bookmaker": manifest.get("bookmaker"),
        "snapshot_label": manifest.get("snapshot_label"),
        "target_count": len(all_target_ids),
        "returned_count": len(returned_anywhere),
        "missing_count": len(missing_ids),
        "detailed_availability_gap": len(missing_ids),
        "missing_target_fixture_ids": sorted(missing_ids),
        "fixture_board_consistency": {
            "board_fixture_count": len(board_by_fixture_id),
            "duplicate_board_fixture_ids": sorted(duplicate_board_fixture_ids),
            "target_board_missing_fixture_ids": sorted(
                all_board_match_ids - set(board_by_fixture_id)
            ),
            "target_board_tournament_mismatch_fixture_ids": sorted(
                tournament_mismatch_fixture_ids
            ),
            "unclassified_target_fixture_ids": sorted(unclassified_target_ids),
            "board_detailed_cross_tab": cross_tab,
            "targets": target_diagnostics,
        },
        "tournaments": tournament_reports,
        "batches": batch_reports,
    }


class Command(BaseCommand):
    help = (
        "Report frozen OddsPapi target board/batch consistency "
        "(no HTTP or DB writes)"
    )

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=date_type.fromisoformat)
        parser.add_argument("--snapshot-label", default="T24")
        parser.add_argument("--bookmaker", default="1xbet")

    def handle(self, *args, **options):
        requested_date = options["date"]
        if isinstance(requested_date, str):
            requested_date = date_type.fromisoformat(requested_date)
        bookmaker = options["bookmaker"].strip().lower()
        snapshot_label = options["snapshot_label"]
        cache_dir = (
            Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"
            / "shadow" / requested_date.isoformat() / bookmaker / snapshot_label
        )
        report = build_missing_targets_report(cache_dir)
        expected_identity = (requested_date.isoformat(), bookmaker, snapshot_label)
        actual_identity = (
            report["date"], report["bookmaker"], report["snapshot_label"]
        )
        if actual_identity != expected_identity:
            raise CommandError(
                "Frozen manifest identity does not match the requested date/bookmaker/snapshot"
            )
        self.stdout.write(json.dumps(report, indent=2, sort_keys=True))
