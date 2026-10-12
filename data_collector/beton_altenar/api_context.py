"""Immutable capture-time API-Football context for BETON snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping

from django.db.models import Prefetch

from data_collector.api_football.fixture_consistency import (
    assess_fixture_side_consistency,
    provider_sides_from_match_raw,
)
from data_collector.beton_altenar.matcher import FixtureCandidate
from data_collector.beton_altenar.target_coverage import TargetUniverse, local_day_bounds
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
)
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION
from predictions.services.official_picks_v2 import evaluate_snapshot


SCHEMA_VERSION = "beton_api_context_v1"
UPCOMING_STATUSES = frozenset({"scheduled", "not_started", "upcoming"})
SNAPSHOT_LABEL = "PROSPECTIVE"


class ApiContextStatus(StrEnum):
    AVAILABLE_VALID = "AVAILABLE_VALID"
    MISSING_LEGACY = "MISSING_LEGACY"
    HASH_MISMATCH = "HASH_MISMATCH"
    SCHEMA_UNSUPPORTED = "SCHEMA_UNSUPPORTED"
    INVALID = "INVALID"


@dataclass(frozen=True)
class SnapshotApiContext:
    status: ApiContextStatus
    path: Path | None = None
    manifest: dict[str, Any] | None = None
    reason: str | None = None

    @property
    def fixtures(self) -> list[dict[str, Any]]:
        return list((self.manifest or {}).get("fixtures") or [])


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("capture timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def canonical_manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    """Canonical bytes covered by manifest_sha256 (excluding that field)."""
    content = dict(manifest)
    content.pop("manifest_sha256", None)
    return json.dumps(
        content,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def manifest_sha256(manifest: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_manifest_bytes(manifest)).hexdigest()


def _raw_api(match) -> dict[str, Any]:
    raw = match.raw_data if isinstance(match.raw_data, dict) else {}
    value = raw.get("api_football")
    return value if isinstance(value, dict) else {}


def _reason_for_model_universe(match, captured_at: datetime) -> tuple[bool, str]:
    if match.status not in UPCOMING_STATUSES:
        return False, f"STATUS_NOT_ELIGIBLE:{match.status or 'EMPTY'}"
    if match.start_timestamp <= captured_at:
        return False, "KICKOFF_NOT_AFTER_MANIFEST_CAPTURE"
    return True, "ELIGIBLE_STATUS_AND_FUTURE_KICKOFF"


def build_snapshot_api_context(
    *,
    local_date: date,
    scope: str,
    culture: str,
    timezone_name: str,
    manifest_captured_at: datetime,
) -> dict[str, Any]:
    """Freeze all DB-derived context before the BETON HTTP request."""
    captured_at = manifest_captured_at.astimezone(timezone.utc)
    day_start, day_end = local_day_bounds(local_date, timezone_name)
    api_ids = ExternalMatchId.objects.filter(provider=ExternalProvider.API_FOOTBALL)
    matches = list(
        Match.objects.filter(
            external_ids__provider=ExternalProvider.API_FOOTBALL,
            start_timestamp__gte=day_start,
            start_timestamp__lt=day_end,
        )
        .select_related("home_team", "away_team", "tournament", "season")
        .prefetch_related(Prefetch("external_ids", queryset=api_ids, to_attr="api_football_ids"))
        .distinct()
        .order_by("start_timestamp", "pk")
    )
    team_ids = {
        team_id: str(external_id)
        for team_id, external_id in ExternalTeamId.objects.filter(
            provider=ExternalProvider.API_FOOTBALL,
            team_id__in={
                team_id
                for match in matches
                for team_id in (match.home_team_id, match.away_team_id)
            },
        ).values_list("team_id", "external_id")
    }
    tournament_ids = {
        tournament_id: str(external_id)
        for tournament_id, external_id in ExternalTournamentId.objects.filter(
            provider=ExternalProvider.API_FOOTBALL,
            tournament_id__in={match.tournament_id for match in matches},
        ).values_list("tournament_id", "external_id")
    }
    prediction_rows = list(
        MagicscorePredictionSnapshot.objects.filter(
            match_id__in=[match.pk for match in matches],
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
            generated_at__lte=captured_at,
            kickoff__gt=captured_at,
        ).order_by("match_id", "-generated_at", "-pk")
    )
    prediction_by_match = {}
    for row in prediction_rows:
        prediction_by_match.setdefault(row.match_id, row)

    fixtures = []
    for match in matches:
        if not match.api_football_ids:
            continue
        raw = _raw_api(match)
        raw_sides = provider_sides_from_match_raw(match.raw_data)
        raw_league = raw.get("league") if isinstance(raw.get("league"), dict) else {}
        consistency = assess_fixture_side_consistency(
            match,
            external_team_ids=team_ids,
        )
        model_member, model_reason = _reason_for_model_universe(match, captured_at)
        prediction = prediction_by_match.get(match.pk)
        if prediction is None:
            core_member = False
            core_reason = "NO_CAPTURE_TIME_PROSPECTIVE_SNAPSHOT"
            high_confidence = False
            official_candidate = False
            official_reason = "NO_CAPTURE_TIME_PROSPECTIVE_SNAPSHOT"
        else:
            core_member = True
            core_reason = "CAPTURE_TIME_PROSPECTIVE_SNAPSHOT_AVAILABLE"
            high_confidence = bool(prediction.high_confidence)
            evaluation = evaluate_snapshot(prediction, now=captured_at)
            official_candidate = bool(evaluation["eligible"])
            official_reason = str(evaluation["reason"])

        fixtures.append({
            "match_id": match.pk,
            "match_row_updated_at": _iso_utc(match.updated_at),
            "api_fixture_id": str(match.api_football_ids[0].external_id),
            "kickoff_utc": _iso_utc(match.start_timestamp),
            "status": match.status,
            "tournament_internal_id": match.tournament_id,
            "api_league_id": tournament_ids.get(match.tournament_id),
            "api_league_name": raw_league.get("name") or match.tournament.name,
            "season": raw_league.get("season") or getattr(match.season, "name", None),
            "canonical_home_internal_team_id": match.home_team_id,
            "canonical_home_name": match.home_team.name,
            "canonical_away_internal_team_id": match.away_team_id,
            "canonical_away_name": match.away_team.name,
            "api_home_team_id": team_ids.get(match.home_team_id),
            "api_home_name": match.home_team.name,
            "api_away_team_id": team_ids.get(match.away_team_id),
            "api_away_name": match.away_team.name,
            "raw_home_team_id": raw_sides.home_id if raw_sides else None,
            "raw_home_name": raw_sides.home_name if raw_sides else None,
            "raw_away_team_id": raw_sides.away_id if raw_sides else None,
            "raw_away_name": raw_sides.away_name if raw_sides else None,
            "side_consistency_classification": consistency.classification.value,
            "direction_safe": consistency.is_direction_safe,
            "consistency_reason": consistency.reason,
            "api_day_universe": True,
            "magicscore_model_universe": model_member,
            "magicscore_model_universe_reason": model_reason,
            "core_product_universe": core_member,
            "core_product_universe_reason": core_reason,
            "magicscore_high_confidence": high_confidence,
            "official_pick_candidate": official_candidate,
            "official_pick_reason": official_reason,
            # Matcher inputs are frozen too; these are deliberately diagnostic,
            # never persisted aliases.
            "canonical_home_short_name": match.home_team.short_name or None,
            "canonical_away_short_name": match.away_team.short_name or None,
            "country_code": match.tournament.country_code or None,
            "api_country_name": raw_league.get("country"),
            "api_league_type": raw_league.get("type"),
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": _iso_utc(captured_at),
        "manifest_captured_at": _iso_utc(captured_at),
        "beton_snapshot_captured_at": None,
        "capture_delta_seconds": None,
        "beton_snapshot_sha256": None,
        "beton_snapshot_filename": None,
        "local_date": local_date.isoformat(),
        "scope": scope,
        "culture": culture,
        "timezone": timezone_name,
        "fixture_count": len(fixtures),
        "local_db_provenance": {
            "database_alias": "default",
            "selection": "API_FOOTBALL_EXTERNAL_ID_AND_LOCAL_CALENDAR_DAY",
            "day_start_utc": _iso_utc(day_start),
            "day_end_utc_exclusive": _iso_utc(day_end),
            "match_rows_ordered_by": ["start_timestamp", "pk"],
        },
        "fixtures": fixtures,
        "manifest_sha256": None,
    }


def fixtures_from_api_context(context: SnapshotApiContext) -> list[FixtureCandidate]:
    if context.status != ApiContextStatus.AVAILABLE_VALID:
        raise ValueError(f"API context is not available: {context.status}")
    result = []
    for row in context.fixtures:
        result.append(FixtureCandidate(
            match_id=int(row["match_id"]),
            api_football_fixture_id=str(row["api_fixture_id"]),
            kickoff=datetime.fromisoformat(str(row["kickoff_utc"])),
            home_name=str(row["canonical_home_name"]),
            away_name=str(row["canonical_away_name"]),
            league_name=str(row["api_league_name"]) if row.get("api_league_name") else None,
            country_code=row.get("country_code"),
            home_aliases=tuple(value for value in (
                row.get("canonical_home_short_name"), row.get("raw_home_name")
            ) if value),
            away_aliases=tuple(value for value in (
                row.get("canonical_away_short_name"), row.get("raw_away_name")
            ) if value),
            home_team_id=row.get("canonical_home_internal_team_id"),
            away_team_id=row.get("canonical_away_internal_team_id"),
            home_api_team_id=row.get("api_home_team_id"),
            away_api_team_id=row.get("api_away_team_id"),
            tournament_id=row.get("tournament_internal_id"),
            api_league_id=row.get("api_league_id"),
            league_aliases=tuple(value for value in (row.get("api_league_name"),) if value),
            country_name=row.get("api_country_name"),
            api_season=row.get("season"),
            league_type=row.get("api_league_type"),
        ))
    return result


def universes_from_api_context(context: SnapshotApiContext) -> tuple[list[TargetUniverse], dict[str, int]]:
    rows = context.fixtures
    definitions = {
        "API_FOOTBALL_TODAY_ALL": "Immutable capture-time API-Football local-day fixtures.",
        "MAGICSCORE_MODEL_UNIVERSE": "Immutable capture-time model-eligible fixtures.",
        "CORE_PRODUCT_UNIVERSE": "Immutable capture-time prospective product snapshots.",
        "MAGICSCORE_HIGH_CONFIDENCE": "Immutable capture-time high-confidence membership.",
        "OFFICIAL_PICK_CANDIDATES": "Immutable capture-time official-pick eligibility.",
    }
    fields = {
        "API_FOOTBALL_TODAY_ALL": "api_day_universe",
        "MAGICSCORE_MODEL_UNIVERSE": "magicscore_model_universe",
        "CORE_PRODUCT_UNIVERSE": "core_product_universe",
        "MAGICSCORE_HIGH_CONFIDENCE": "magicscore_high_confidence",
        "OFFICIAL_PICK_CANDIDATES": "official_pick_candidate",
    }
    universes = [
        TargetUniverse(
            name,
            frozenset(int(row["match_id"]) for row in rows if row.get(field) is True),
            definitions[name],
        )
        for name, field in fields.items()
    ]
    reasons: dict[str, int] = {}
    for row in rows:
        reason = str(row.get("official_pick_reason") or "UNKNOWN")
        reasons[reason] = reasons.get(reason, 0) + 1
    return universes, reasons


def load_snapshot_api_context(snapshot_or_metadata: Any) -> SnapshotApiContext:
    """Load and independently verify a snapshot's immutable API context."""
    try:
        if hasattr(snapshot_or_metadata, "metadata_path"):
            metadata_path = Path(snapshot_or_metadata.metadata_path)
            snapshot_sha = str(snapshot_or_metadata.sha256)
            payload_filename = Path(snapshot_or_metadata.payload_path).name
        else:
            metadata_path = Path(snapshot_or_metadata)
            metadata_probe = json.loads(metadata_path.read_text(encoding="utf-8"))
            snapshot_sha = str(metadata_probe.get("sha256") or "")
            payload_filename = str(metadata_probe.get("payload_file") or "")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return SnapshotApiContext(ApiContextStatus.INVALID, reason=f"METADATA_INVALID:{exc}")

    filename = metadata.get("api_context_filename")
    expected_sha = metadata.get("api_context_sha256")
    expected_schema = metadata.get("api_context_schema_version")
    if not filename and not expected_sha and not expected_schema:
        return SnapshotApiContext(
            ApiContextStatus.MISSING_LEGACY,
            reason="LEGACY_CONTEXT_MISSING",
        )
    if not all((filename, expected_sha, expected_schema)):
        return SnapshotApiContext(ApiContextStatus.INVALID, reason="INCOMPLETE_METADATA_REFERENCE")
    path = metadata_path.with_name(str(filename))
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return SnapshotApiContext(ApiContextStatus.INVALID, path=path, reason=f"MANIFEST_INVALID:{exc}")
    if not isinstance(manifest, dict):
        return SnapshotApiContext(ApiContextStatus.INVALID, path=path, reason="MANIFEST_NOT_OBJECT")
    actual_sha = manifest_sha256(manifest)
    embedded_sha = str(manifest.get("manifest_sha256") or "")
    if actual_sha != str(expected_sha) or actual_sha != embedded_sha:
        return SnapshotApiContext(
            ApiContextStatus.HASH_MISMATCH,
            path=path,
            manifest=manifest,
            reason=f"expected={expected_sha} embedded={embedded_sha} actual={actual_sha}",
        )
    if manifest.get("schema_version") != SCHEMA_VERSION or expected_schema != SCHEMA_VERSION:
        return SnapshotApiContext(
            ApiContextStatus.SCHEMA_UNSUPPORTED,
            path=path,
            manifest=manifest,
            reason=str(manifest.get("schema_version")),
        )
    required = {
        "created_at", "manifest_captured_at", "beton_snapshot_captured_at",
        "beton_snapshot_sha256", "beton_snapshot_filename", "local_date",
        "scope", "culture", "timezone", "fixture_count", "fixtures",
    }
    if not required <= manifest.keys() or not isinstance(manifest.get("fixtures"), list):
        return SnapshotApiContext(ApiContextStatus.INVALID, path=path, manifest=manifest, reason="REQUIRED_FIELDS_MISSING")
    if manifest["fixture_count"] != len(manifest["fixtures"]):
        return SnapshotApiContext(ApiContextStatus.INVALID, path=path, manifest=manifest, reason="FIXTURE_COUNT_MISMATCH")
    if manifest["beton_snapshot_sha256"] != snapshot_sha or manifest["beton_snapshot_filename"] != payload_filename:
        return SnapshotApiContext(ApiContextStatus.INVALID, path=path, manifest=manifest, reason="BETON_BACKLINK_MISMATCH")
    fixture_required = {
        "match_id", "api_fixture_id", "kickoff_utc", "status",
        "tournament_internal_id", "api_league_id", "api_league_name", "season",
        "canonical_home_internal_team_id", "canonical_home_name",
        "canonical_away_internal_team_id", "canonical_away_name",
        "api_home_team_id", "api_home_name", "api_away_team_id", "api_away_name",
        "raw_home_team_id", "raw_home_name", "raw_away_team_id", "raw_away_name",
        "side_consistency_classification", "direction_safe", "consistency_reason",
        "api_day_universe", "magicscore_model_universe",
        "magicscore_model_universe_reason", "core_product_universe",
        "core_product_universe_reason",
        "magicscore_high_confidence", "official_pick_candidate", "official_pick_reason",
    }
    try:
        date.fromisoformat(str(manifest["local_date"]))
        for field in ("created_at", "manifest_captured_at", "beton_snapshot_captured_at"):
            parsed = datetime.fromisoformat(str(manifest[field]))
            if parsed.tzinfo is None:
                raise ValueError(f"{field} is not timezone-aware")
        float(manifest["capture_delta_seconds"])
        for row in manifest["fixtures"]:
            if not isinstance(row, dict) or not fixture_required <= row.keys():
                raise ValueError("fixture required fields missing")
            kickoff = datetime.fromisoformat(str(row["kickoff_utc"]))
            if kickoff.tzinfo is None:
                raise ValueError("fixture kickoff is not timezone-aware")
            for field in (
                "direction_safe", "api_day_universe", "magicscore_model_universe",
                "core_product_universe", "magicscore_high_confidence",
                "official_pick_candidate",
            ):
                if not isinstance(row[field], bool):
                    raise ValueError(f"fixture {field} is not boolean")
    except (TypeError, ValueError, KeyError) as exc:
        return SnapshotApiContext(
            ApiContextStatus.INVALID,
            path=path,
            manifest=manifest,
            reason=f"SCHEMA_VALIDATION_FAILED:{exc}",
        )
    return SnapshotApiContext(ApiContextStatus.AVAILABLE_VALID, path=path, manifest=manifest)
