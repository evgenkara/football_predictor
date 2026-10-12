"""Manually collect OddsPapi/1xbet coverage gaps into shadow-only tables."""

from __future__ import annotations

import json
import os

from collections import defaultdict
from datetime import date as date_type, datetime, time as datetime_time, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.utils import timezone

from football.models import ExternalMatchId, ExternalProvider, Match
from predictions.management.commands.validate_oddspapi_fallback import (
    MATCHER_PROFILE,
    MATCH_TIME_TOLERANCE_SECONDS,
    OddsPapiClient,
    chunked,
    extract_fixtures,
    match_oddspapi_v1_legacy,
    parse_datetime,
    write_json,
)
from predictions.models import ApiFootballOddsSnapshot, OddsPapiOddsSnapshot
from predictions.services.oddspapi_odds import (
    load_market_definitions,
    normalize_snapshot,
    parse_bookmaker_payload,
)


SPORT_ID = 10


class ShadowOddsPapiClient(OddsPapiClient):
    def fixture_board(self, day_start, day_end, bookmaker):
        params = {
            "apiKey": self.api_key,
            "sportId": SPORT_ID,
            "from": day_start.isoformat(),
            "to": day_end.isoformat(),
            "bookmakers": bookmaker,
            "language": "en",
        }
        return self._get("fixtures", params)

    def _get(self, path, params):
        # Reuse the validator's bounded 429 implementation without exposing keys.
        if path == "odds-by-tournaments":
            return self.odds_by_tournaments(
                params["tournamentIds"].split(","), params["bookmakers"]
            )
        from predictions.management.commands.validate_oddspapi_fallback import (
            BASE_URL,
            MAX_RATE_LIMIT_RETRIES,
            retry_delay_seconds,
        )
        for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
            response = self.session.get(f"{BASE_URL}/{path}", params=params, timeout=60)
            try:
                payload = response.json()
            except (TypeError, ValueError):
                payload = None
            if response.status_code == 200:
                return payload
            if response.status_code == 429 and attempt < MAX_RATE_LIMIT_RETRIES:
                self.sleep(retry_delay_seconds(payload))
                continue
            raise CommandError(f"OddsPapi fixture request failed with HTTP {response.status_code}")
        raise CommandError("OddsPapi rate-limit retry budget exhausted")


def local_date_bounds(requested_date):
    zone = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(requested_date, datetime_time.min), zone)
    return start, start + timedelta(days=1)


def usable_api_match_ids(matches, snapshot_label):
    return set(
        ApiFootballOddsSnapshot.objects.filter(
            match__in=matches,
            snapshot_label=snapshot_label,
            available=True,
            bookmaker_count__gt=0,
            bet_count__gt=0,
        ).values_list("match_id", flat=True)
    )


def resolve_fixture_mappings(local_targets, fixtures):
    """Resolve known IDs first, then reuse oddspapi_match_v1_legacy exactly."""
    local_by_id = {match.pk: match for match in local_targets}
    fixtures_by_id = {
        str(row.get("fixtureId")): row for row in fixtures if row.get("fixtureId")
    }
    all_mapping_rows = list(ExternalMatchId.objects.filter(
        provider=ExternalProvider.ODDSPAPI,
        external_id__in=fixtures_by_id,
    ).select_related("match"))
    known_rows = [row for row in all_mapping_rows if row.match_id in local_by_id]
    conflicting_fixture_ids = {
        row.external_id for row in all_mapping_rows if row.match_id not in local_by_id
    }
    known = []
    known_fixture_ids = set()
    known_match_ids = set()
    for mapping in known_rows:
        known.append((mapping.match, fixtures_by_id[mapping.external_id], "known"))
        known_fixture_ids.add(mapping.external_id)
        known_match_ids.add(mapping.match_id)
    unknown_fixtures = [
        fixture for fixture_id, fixture in fixtures_by_id.items()
        if fixture_id not in known_fixture_ids and fixture_id not in conflicting_fixture_ids
    ]
    mapped_local_ids = set(ExternalMatchId.objects.filter(
        provider=ExternalProvider.ODDSPAPI,
        match_id__in=local_by_id,
    ).values_list("match_id", flat=True))
    unmatched_locals = [
        match for match in local_targets
        if match.pk not in known_match_ids and match.pk not in mapped_local_ids
    ]
    inferred, audit = match_oddspapi_v1_legacy(unmatched_locals, unknown_fixtures)
    audit["mapping_conflicts"] = (
        len(conflicting_fixture_ids) + len(mapped_local_ids - known_match_ids)
    )
    return known + [(match, fixture, "inferred") for match, fixture in inferred], audit


def persist_mapping_safely(match, fixture_id):
    """Return created/existing/conflict and never overwrite either side."""
    fixture_id = str(fixture_id)
    with transaction.atomic():
        external = ExternalMatchId.objects.select_for_update().filter(
            provider=ExternalProvider.ODDSPAPI,
            external_id=fixture_id,
        ).first()
        if external:
            return "existing" if external.match_id == match.pk else "conflict"
        local = ExternalMatchId.objects.select_for_update().filter(
            provider=ExternalProvider.ODDSPAPI,
            match=match,
        ).first()
        if local:
            return "existing" if local.external_id == fixture_id else "conflict"
        try:
            ExternalMatchId.objects.create(
                provider=ExternalProvider.ODDSPAPI,
                external_id=fixture_id,
                match=match,
            )
        except IntegrityError:
            return "conflict"
    return "created"


def filter_target_fixtures(fixtures, target_manifest_rows):
    targets = {str(row["fixture_id"]): row for row in target_manifest_rows}
    accepted = {}
    for fixture in fixtures:
        fixture_id = str(fixture.get("fixtureId") or "")
        target = targets.get(fixture_id)
        start = parse_datetime(fixture.get("startTime"))
        target_start = parse_datetime(target.get("start_time")) if target else None
        if not target or not start or not target_start:
            continue
        if str(fixture.get("tournamentId")) != str(target["tournament_id"]):
            continue
        if abs((start - target_start).total_seconds()) > MATCH_TIME_TOLERANCE_SECONDS:
            continue
        accepted[fixture_id] = fixture
    return accepted


def board_has_odds(fixture):
    """The board flag is a global eligibility hint, not bookmaker proof."""
    return isinstance(fixture, dict) and fixture.get("hasOdds") is True


def eligible_manifest_targets(rows, board_fixtures):
    """Apply current board semantics to new or legacy manifest rows."""
    board_by_id = {
        str(fixture["fixtureId"]): fixture
        for fixture in board_fixtures
        if isinstance(fixture, dict) and fixture.get("fixtureId") is not None
    }
    return [
        row for row in rows
        if board_has_odds(board_by_id.get(str(row.get("fixture_id"))))
    ]


class Command(BaseCommand):
    help = (
        "Manually collect OddsPapi fallback snapshots for shadow analysis only. "
        "--dry-run performs no database writes and never requests detailed odds; "
        "it requires a cached fixture board or uses the legacy cached board."
    )

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=date_type.fromisoformat)
        parser.add_argument(
            "--snapshot-label",
            choices=[choice for choice, _label in OddsPapiOddsSnapshot.SnapshotLabel.choices],
            default=OddsPapiOddsSnapshot.SnapshotLabel.T24,
        )
        parser.add_argument("--bookmaker", default="1xbet")
        parser.add_argument("--persist-mappings", action="store_true")
        parser.add_argument("--dry-run", action="store_true")

    def cache_dir(self, requested_date, bookmaker, snapshot_label):
        return (
            Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"
            / "shadow" / requested_date.isoformat() / bookmaker / snapshot_label
        )

    def client(self):
        api_key = os.getenv("ODDSPAPI_API_KEY")
        if not api_key:
            raise CommandError("ODDSPAPI_API_KEY is missing")
        return ShadowOddsPapiClient(api_key)

    def _fixture_board(self, cache_dir, requested_date, bookmaker, start, end, dry_run):
        path = cache_dir / "fixture_board.json"
        legacy = (
            Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"
            / "bookmaker_coverage" / f"{bookmaker}_{requested_date.isoformat()}.json"
        )
        source = path if path.exists() else legacy if legacy.exists() else None
        if source:
            fixtures = extract_fixtures(json.loads(source.read_text(encoding="utf-8")))
            if source != path:
                write_json(path, fixtures)
            return fixtures
        if dry_run:
            raise CommandError("Dry-run needs cached fixture_board.json (no live request was made)")
        payload = self.client().fixture_board(start, end, bookmaker)
        write_json(path, payload)
        return extract_fixtures(payload)

    def handle(self, *args, **options):
        requested_date = options["date"]
        if isinstance(requested_date, str):
            requested_date = date_type.fromisoformat(requested_date)
        snapshot_label = options["snapshot_label"]
        bookmaker = options["bookmaker"].strip().lower()
        dry_run = options["dry_run"]
        if bookmaker != "1xbet":
            raise CommandError("This coverage fallback collector is restricted to 1xbet")

        start, end = local_date_bounds(requested_date)
        local_matches = list(
            Match.objects.filter(start_timestamp__gte=start, start_timestamp__lt=end)
            .select_related("home_team", "away_team", "tournament")
            .order_by("start_timestamp", "pk")
        )
        usable_ids = usable_api_match_ids(local_matches, snapshot_label)
        fallback_targets = [match for match in local_matches if match.pk not in usable_ids]
        cache_dir = self.cache_dir(requested_date, bookmaker, snapshot_label)
        fixtures = self._fixture_board(
            cache_dir, requested_date, bookmaker, start, end, dry_run
        )
        resolved, matcher_audit = resolve_fixture_mappings(fallback_targets, fixtures)

        counters = defaultdict(int)
        counters["mapping_conflicts"] = matcher_audit.get("mapping_conflicts", 0)
        board_match_rows = []
        seen_matches = set()
        for match, fixture, method in resolved:
            if match.pk in seen_matches:
                counters["mapping_conflicts"] += 1
                continue
            seen_matches.add(match.pk)
            fixture_id = str(fixture["fixtureId"])
            if method == "known":
                counters["mappings_existing"] += 1
            elif options["persist_mappings"] and not dry_run:
                result = persist_mapping_safely(match, fixture_id)
                counters[f"mappings_{result}"] += 1
                if result == "conflict":
                    continue
            board_match_rows.append({
                "local_match_id": match.pk,
                "fixture_id": fixture_id,
                "tournament_id": str(fixture.get("tournamentId")),
                "start_time": fixture.get("startTime"),
                "mapping_method": method,
                "global_has_odds": board_has_odds(fixture),
            })

        target_rows = [row for row in board_match_rows if row["global_has_odds"]]

        tournament_ids = sorted(
            {row["tournament_id"] for row in target_rows},
            key=lambda value: (not value.isdigit(), int(value) if value.isdigit() else value),
        )
        manifest = {
            "schema_version": 1,
            "date": requested_date.isoformat(),
            "bookmaker": bookmaker,
            "snapshot_label": snapshot_label,
            "matcher_profile": MATCHER_PROFILE,
            "matcher_thresholds": {
                "kickoff_candidate_minutes": 20,
                "kickoff_trusted_minutes": 5,
                "minimum_average_similarity": 88,
                "minimum_weak_similarity": 82,
                "minimum_margin": 7,
            },
            "local_universe_count": len(local_matches),
            "api_football_usable_count": len(usable_ids),
            "fallback_target_count": len(fallback_targets),
            "fixture_board_count": len(fixtures),
            "oddspapi_matched_count": len(board_match_rows),
            "oddspapi_board_has_odds_count": len(target_rows),
            "oddspapi_board_no_odds_count": len(board_match_rows) - len(target_rows),
            "tournament_ids": tournament_ids,
            "fixture_ids": sorted(row["fixture_id"] for row in target_rows),
            "targets": target_rows,
            "board_matches": board_match_rows,
            "mapping": {
                "known": sum(row["mapping_method"] == "known" for row in board_match_rows),
                "newly_matched": sum(row["mapping_method"] == "inferred" for row in board_match_rows),
                "rejected_or_ambiguous": len(fixtures) - len(resolved),
                "conflicts": counters["mapping_conflicts"],
            },
            "generated_at": timezone.now().isoformat(),
        }
        manifest_path = cache_dir / "target_manifest.json"
        legacy_manifest = False
        if manifest_path.exists():
            frozen = json.loads(manifest_path.read_text(encoding="utf-8"))
            legacy_manifest = not isinstance(frozen.get("board_matches"), list)
            current_pairs = {
                (row["local_match_id"], row["fixture_id"])
                for row in board_match_rows
            }
            frozen_pairs = {
                (row["local_match_id"], row["fixture_id"])
                for row in frozen.get("board_matches", frozen.get("targets", []))
            }
            if current_pairs != frozen_pairs:
                raise CommandError(
                    "Frozen target_manifest.json differs from the current fallback "
                    "universe; refusing to spend requests against stale targets"
                )
            manifest = frozen
            frozen_rows = frozen["targets"]
            target_rows = eligible_manifest_targets(frozen_rows, fixtures)
            if legacy_manifest:
                # Preserve the old batch-to-file mapping so a fully cached Day-1
                # rerun stays idempotent. Missing legacy batches are never fetched.
                tournament_ids = frozen["tournament_ids"]
            else:
                tournament_ids = frozen["tournament_ids"]
        else:
            write_json(manifest_path, manifest)
        self.stdout.write(
            f"local={len(local_matches)} api_usable={len(usable_ids)} "
            f"fallback_targets={len(fallback_targets)} matched={len(board_match_rows)} "
            f"board_has_odds={len(target_rows)} "
            f"batches={len(chunked(tournament_ids, 5)) if tournament_ids else 0}"
        )
        if dry_run:
            self.stdout.write("dry-run: no database writes and no detailed odds requests")
            return

        client = None
        returned = []
        for batch_number, tournament_batch in enumerate(chunked(tournament_ids, 5), start=1):
            path = cache_dir / f"batch_{batch_number:03d}.json"
            if path.exists():
                payload = json.loads(path.read_text(encoding="utf-8"))
            else:
                if legacy_manifest:
                    raise CommandError(
                        "Legacy frozen manifest has a missing detailed batch; "
                        "refusing to issue requests or rewrite its batch layout"
                    )
                client = client or self.client()
                payload = client.odds_by_tournaments(tournament_batch, bookmaker)
                write_json(path, payload)
            returned.extend(extract_fixtures(payload))

        accepted = filter_target_fixtures(returned, target_rows)
        markets = load_market_definitions(
            Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"
            / "football_markets.json"
        )
        matches = {match.pk: match for match in fallback_targets}
        for row in target_rows:
            fixture = accepted.get(row["fixture_id"])
            if fixture is None:
                continue
            bookmaker_data = (fixture.get("bookmakerOdds") or {}).get(bookmaker) or {}
            source_markets = bookmaker_data.get("markets") or {}
            parsed = parse_bookmaker_payload(fixture, bookmaker, markets)
            captured_at = timezone.now()
            match = matches[row["local_match_id"]]
            defaults = {
                "fixture_id": row["fixture_id"],
                "kickoff": match.start_timestamp,
                "captured_at": captured_at,
                "hours_to_kickoff": (
                    match.start_timestamp - captured_at
                ).total_seconds() / 3600.0,
                "available": parsed.canonical_quote_count > 0,
                "market_count": len(source_markets) if isinstance(source_markets, dict) else 0,
                "source_updated_at": parse_datetime(fixture.get("updatedAt")),
                "raw_data": fixture,
            }
            snapshot, created = OddsPapiOddsSnapshot.objects.get_or_create(
                match=match,
                bookmaker=bookmaker,
                snapshot_label=snapshot_label,
                defaults=defaults,
            )
            counters["snapshots_created" if created else "snapshots_existing"] += 1
            normalized = normalize_snapshot(snapshot, markets)
            counters["quotes_created"] += normalized["quotes_created"]
            counters["quotes_existing"] += normalized["quotes_existing"]

        report = {
            "date": requested_date.isoformat(),
            "bookmaker": bookmaker,
            "snapshot_label": snapshot_label,
            **{key: counters[key] for key in (
                "snapshots_existing", "snapshots_created",
                "quotes_existing", "quotes_created",
                "mappings_existing", "mappings_created", "mapping_conflicts",
            )},
            "exact_target_fixture_count": len(target_rows),
            "returned_target_fixture_count": len(accepted),
        }
        write_json(cache_dir / "report.json", report)
        self.stdout.write(json.dumps(report, indent=2, sort_keys=True))
        self.stdout.write(self.style.SUCCESS("ODDS-ENABLED SHADOW UNIVERSE collection complete"))
