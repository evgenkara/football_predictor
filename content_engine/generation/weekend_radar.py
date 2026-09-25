"""Atomic deterministic Weekend Radar content generation."""

from datetime import timezone

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from content_engine.generation.formatting import format_kickoff_iso
from content_engine.generation.generator import (
    prediction_signal_candidates,
    rank_prediction_signals,
)
from content_engine.generation.models import (
    ContentGenerationResult,
    ContentProvenanceConflict,
    GeneratedContentValidationError,
    GenerationDisposition,
    InvalidGenerationInput,
    StaleOpportunity,
)
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.opportunities.weekend_radar import (
    WeekendRadarSelection,
    select_weekend_radar,
)
from content_engine.services.provenance import (
    MatchProvenanceInput,
    attach_match_provenance,
    ordered_match_provenance,
)
from football.models import Match


GENERATOR_NAME = "deterministic_template"
GENERATOR_VERSION = "fc007b2.v1"
CTA_TEXT = "See the full analysis in Magicscore."


def build_weekend_radar_content_key(selection):
    if not isinstance(selection, WeekendRadarSelection):
        raise TypeError("WeekendRadarSelection is required.")
    return f"weekend-radar:{selection.window.start_date.isoformat()}:v1"


def _signal_payload(candidate):
    snapshot = candidate.prediction_snapshot
    if snapshot is None:
        return None
    signals = rank_prediction_signals(
        prediction_signal_candidates(candidate.match, snapshot), limit=1
    )
    if not signals:
        return None
    signal = signals[0]
    label = signal.label
    if signal.market == "both_teams_to_score":
        label = f"BTTS {signal.selection.title()}"
    elif signal.market == "total_goals":
        label = f"{signal.selection.title()} {signal.line}"
    return {
        "market": signal.market,
        "label": label,
        "probability": signal.probability,
        "snapshot_id": snapshot.pk,
    }


def _payload(selection):
    first = selection.matches[0].match
    match_count = len(selection.matches)
    match_payloads = []
    sections = [
        {"kind": "hook", "text": f"{match_count} matches to watch this weekend.", "facts": []}
    ]
    script_lines = [f"{match_count} matches to watch this weekend."]
    for rank, candidate in enumerate(selection.matches, start=1):
        match = candidate.match
        signal = _signal_payload(candidate)
        entry = {
            "rank": rank,
            "match_id": match.pk,
            "home_team_id": match.home_team_id,
            "away_team_id": match.away_team_id,
            "home_team": match.home_team.name,
            "away_team": match.away_team.name,
            "tournament": match.tournament.name,
            "kickoff": format_kickoff_iso(match.start_timestamp),
            "prediction_snapshot_id": (
                candidate.prediction_snapshot.pk
                if candidate.prediction_snapshot is not None
                else None
            ),
            "ranking_score": candidate.score,
            "ranking_factors": dict(candidate.score_factors),
            "optional_signal": signal,
        }
        match_payloads.append(entry)
        line = f"Number {rank}: {match.home_team.name} face {match.away_team.name}."
        sections.append(
            {
                "kind": "fixture",
                "text": line,
                "facts": [{"name": "match_id", "value": str(match.pk)}],
            }
        )
        script_lines.append(line)
    sections.append({"kind": "cta", "text": CTA_TEXT, "facts": []})
    script_lines.append(CTA_TEXT)
    return {
        "version": CONTENT_PAYLOAD_VERSION,
        "content_type": ContentItem.ContentType.WEEKEND_RADAR,
        "generator": {"name": GENERATOR_NAME, "version": GENERATOR_VERSION},
        # The generic content.v1 match is rank #1 for backward-compatible core
        # tooling. The complete authoritative identity is relational provenance.
        "match": {
            "id": first.pk,
            "home_team_id": first.home_team_id,
            "away_team_id": first.away_team_id,
            "home_team": first.home_team.name,
            "away_team": first.away_team.name,
            "tournament": first.tournament.name,
            "country_code": first.tournament.country_code,
            "kickoff_at": format_kickoff_iso(first.start_timestamp),
        },
        "narrative": {
            "hook": f"{match_count} matches to watch this weekend.",
            "sections": sections,
        },
        "cta": {"text": CTA_TEXT},
        "weekend_radar": {
            "timezone": selection.window.timezone,
            "weekend_start": format_kickoff_iso(selection.window.start_at),
            "weekend_end": format_kickoff_iso(selection.window.end_at),
            "matches": match_payloads,
        },
        "_script_text": " ".join(script_lines),
    }


def _payload_without_internal(payload):
    result = dict(payload)
    result.pop("_script_text")
    return result


def _equivalent(item, *, payload, selection):
    expected_rows = tuple(
        (
            index,
            candidate.match.pk,
            candidate.prediction_snapshot.pk
            if candidate.prediction_snapshot is not None
            else None,
        )
        for index, candidate in enumerate(selection.matches)
    )
    actual_rows = tuple(
        (row.position, row.match_id, row.prediction_snapshot_id)
        for row in ordered_match_provenance(item)
    )
    return (
        item.content_type == ContentItem.ContentType.WEEKEND_RADAR
        and item.primary_match_id == selection.matches[0].match.pk
        and item.prediction_snapshot_id is None
        and item.payload_version == CONTENT_PAYLOAD_VERSION
        and item.language == "en"
        and item.title == f"Weekend Radar — {len(selection.matches)} Matches to Watch"
        and item.hook == f"{len(selection.matches)} matches to watch this weekend."
        and item.script_text == payload["_script_text"]
        and item.structured_payload == _payload_without_internal(payload)
        and actual_rows == expected_rows
    )


@transaction.atomic
def generate_weekend_radar_content(
    selection, *, now, competition_priorities=None, asset_root=None
):
    """Revalidate, persist idempotently, and attach rank-ordered provenance."""

    if not isinstance(selection, WeekendRadarSelection):
        raise InvalidGenerationInput("A WeekendRadarSelection is required.")
    if now is None or now.tzinfo is None or now.utcoffset() is None:
        raise InvalidGenerationInput("now must be a timezone-aware datetime.")
    match_ids = tuple(candidate.match.pk for candidate in selection.matches)
    refreshed = select_weekend_radar(
        now=now.astimezone(timezone.utc),
        match_queryset=Match.objects.filter(pk__in=match_ids),
        competition_priorities=competition_priorities,
        asset_root=asset_root,
        timezone_name=selection.window.timezone,
    )
    expected_identity = tuple(
        (
            candidate.match.pk,
            candidate.prediction_snapshot.pk
            if candidate.prediction_snapshot is not None
            else None,
        )
        for candidate in selection.matches
    )
    refreshed_identity = () if refreshed is None else tuple(
        (
            candidate.match.pk,
            candidate.prediction_snapshot.pk
            if candidate.prediction_snapshot is not None
            else None,
        )
        for candidate in refreshed.matches
    )
    if refreshed_identity != expected_identity:
        raise StaleOpportunity("Weekend Radar selection changed during generation.")
    selection = refreshed
    payload = _payload(selection)
    content_key = build_weekend_radar_content_key(selection)
    existing = ContentItem.objects.select_for_update().filter(
        content_key=content_key
    ).first()
    if existing is not None:
        if not _equivalent(existing, payload=payload, selection=selection):
            raise ContentProvenanceConflict(
                f"Content key {content_key!r} already has incompatible content."
            )
        return ContentGenerationResult(GenerationDisposition.EXISTING, existing)

    item = ContentItem(
        content_key=content_key,
        content_type=ContentItem.ContentType.WEEKEND_RADAR,
        status=ContentItem.Status.READY,
        language="en",
        primary_match=selection.matches[0].match,
        prediction_snapshot=None,
        title=f"Weekend Radar — {len(selection.matches)} Matches to Watch",
        hook=f"{len(selection.matches)} matches to watch this weekend.",
        script_text=payload["_script_text"],
        structured_payload=_payload_without_internal(payload),
        payload_version=CONTENT_PAYLOAD_VERSION,
    )
    try:
        item.save()
        attach_match_provenance(
            item,
            tuple(
                MatchProvenanceInput(
                    candidate.match, candidate.prediction_snapshot
                )
                for candidate in selection.matches
            ),
            require_pre_kickoff_snapshot=True,
        )
    except (IntegrityError, ValidationError) as exc:
        raise GeneratedContentValidationError(
            "Weekend Radar did not satisfy the persistence contract."
        ) from exc
    return ContentGenerationResult(GenerationDisposition.CREATED, item)
