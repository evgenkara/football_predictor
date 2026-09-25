"""Read-only application boundary for deterministic opportunity selection."""

from dataclasses import replace
from datetime import timezone

from django.core.exceptions import ValidationError

from content_engine.opportunities.features import (
    competition_priority,
    data_completeness,
    post_match_recency,
    prediction_signal_features,
    time_proximity,
)
from content_engine.opportunities.models import (
    ContentOpportunity,
    OpportunityContentType,
    OpportunityFeatures,
)
from content_engine.opportunities.scoring import score_features
from football.application.matches import normalize_public_status
from football.models import Match
from football.services.recent_form import recent_form_for_targets
from predictions.services.snapshots import get_official_prediction_snapshots


CONTENT_TYPE_ORDER = {
    OpportunityContentType.MATCH_PREVIEW: 0,
    OpportunityContentType.PREDICTION_OF_DAY: 1,
    OpportunityContentType.STAT_BATTLE: 2,
    OpportunityContentType.POST_MATCH_REVIEW: 3,
    OpportunityContentType.WEEKEND_RADAR: 4,
}


def _aware_utc(value, field_name):
    if value is None or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


def _normalize_content_types(content_types):
    normalized = []
    for content_type in content_types:
        try:
            value = OpportunityContentType(content_type)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Unsupported opportunity content type: {content_type!r}.") from exc
        if value not in normalized:
            normalized.append(value)
    if not normalized:
        raise ValueError("At least one opportunity content type is required.")
    return tuple(normalized)


def is_match_preview_eligible(match, *, now, start_at, end_at):
    """Accept only complete canonical matches in scheduled pre-kickoff state."""

    if not isinstance(match, Match) or match.pk is None:
        return False
    kickoff = getattr(match, "start_timestamp", None)
    if kickoff is None or kickoff.tzinfo is None or kickoff.utcoffset() is None:
        return False
    kickoff = kickoff.astimezone(timezone.utc)
    return (
        start_at <= kickoff < end_at
        and kickoff > now
        and normalize_public_status(match.status) == "scheduled"
        and data_completeness(match) == 1.0
    )


def _valid_official_snapshot(match, snapshot):
    return (
        snapshot is not None
        and snapshot.pk is not None
        and snapshot.match_id == match.pk
        and snapshot.data_cutoff_at is not None
        and snapshot.data_cutoff_at.tzinfo is not None
        and snapshot.data_cutoff_at.utcoffset() is not None
        and snapshot.data_cutoff_at < match.start_timestamp
    )


def is_post_match_review_eligible(match, *, now, start_at, end_at, snapshot):
    if not isinstance(match, Match) or match.pk is None:
        return False
    kickoff = match.start_timestamp
    return (
        kickoff is not None
        and kickoff.tzinfo is not None
        and kickoff.utcoffset() is not None
        and start_at <= kickoff < end_at
        and kickoff < now
        and normalize_public_status(match.status) == "finished"
        and match.home_score is not None
        and match.away_score is not None
        and data_completeness(match) == 1.0
        and _valid_official_snapshot(match, snapshot)
        and snapshot.generated_at < kickoff
    )


def _reason_labels(features, *, competition_overridden):
    if features.time_proximity == 1.0:
        labels = ["Kickoff within 6 hours"]
    elif features.time_proximity == 0.8:
        labels = ["Kickoff within 12 hours"]
    elif features.time_proximity == 0.6:
        labels = ["Kickoff within 24 hours"]
    else:
        labels = ["Kickoff beyond 24 hours"]
    if features.prediction_available:
        labels.append("Official prediction available")
    if features.prediction_strength >= 0.25:
        labels.append("Distinct published prediction signal")
    if features.prediction_market_count >= 2:
        labels.append("Multiple prediction signals available")
    if competition_overridden:
        labels.append("Configured competition priority applied")
    if features.data_completeness == 1.0:
        labels.append("Required canonical match data complete")
    return tuple(labels)


def _build_for_match(
    match,
    *,
    snapshot,
    now,
    competition_priorities,
    content_types,
    recent_form=None,
):
    prediction_is_valid = _valid_official_snapshot(match, snapshot)
    strength = 0.0
    signal_count = 0
    coverage = 0.0
    if prediction_is_valid:
        try:
            strength, signal_count, coverage = prediction_signal_features(
                snapshot.markets,
                snapshot.markets_schema_version,
            )
        except ValidationError:
            prediction_is_valid = False

    features = OpportunityFeatures(
        time_proximity=time_proximity(match.start_timestamp, now),
        prediction_available=1.0 if prediction_is_valid else 0.0,
        prediction_strength=strength if prediction_is_valid else 0.0,
        prediction_market_count=signal_count if prediction_is_valid else 0,
        market_coverage=coverage if prediction_is_valid else 0.0,
        competition_priority=competition_priority(
            match.tournament_id,
            competition_priorities,
        ),
        data_completeness=data_completeness(match),
    )
    snapshot_id = snapshot.pk if prediction_is_valid else None
    reasons = _reason_labels(
        features,
        competition_overridden=match.tournament_id in competition_priorities,
    )
    opportunities = []
    for content_type in content_types:
        if content_type == OpportunityContentType.PREDICTION_OF_DAY and not prediction_is_valid:
            continue
        if content_type == OpportunityContentType.STAT_BATTLE and recent_form is None:
            continue
        score, components = score_features(content_type, features)
        opportunities.append(
            ContentOpportunity(
                match_id=match.pk,
                content_type=content_type,
                kickoff_at=match.start_timestamp.astimezone(timezone.utc),
                score=score,
                rank=None,
                features=features,
                score_components=components,
                reasons=reasons,
                prediction_snapshot_id=(
                    None
                    if content_type == OpportunityContentType.STAT_BATTLE
                    else snapshot_id
                ),
            )
        )
    return opportunities


def rank_opportunities(opportunities, *, limit=None):
    """Deduplicate, deterministically order, rank, and optionally limit candidates."""

    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
    ):
        raise ValueError("limit must be a positive integer or None.")
    ordered = sorted(
        opportunities,
        key=lambda item: (
            -item.score,
            item.kickoff_at,
            item.match_id,
            CONTENT_TYPE_ORDER[item.content_type],
        ),
    )
    unique = []
    seen = set()
    for opportunity in ordered:
        identity = (opportunity.match_id, opportunity.content_type)
        if identity not in seen:
            seen.add(identity)
            unique.append(opportunity)
    ranked = tuple(
        replace(opportunity, rank=index)
        for index, opportunity in enumerate(unique, start=1)
    )
    return ranked if limit is None else ranked[:limit]


def rank_opportunities_within_formats(opportunities, *, limit=None):
    """Rank independently so unlike format scores are never compared as equivalents."""

    ranked = []
    for content_type in sorted(CONTENT_TYPE_ORDER, key=CONTENT_TYPE_ORDER.get):
        group = tuple(item for item in opportunities if item.content_type == content_type)
        if group:
            ranked.extend(rank_opportunities(group, limit=limit))
    return tuple(ranked)


def select_content_opportunities(
    *,
    start_at,
    end_at,
    now,
    match_queryset=None,
    content_types=(
        OpportunityContentType.MATCH_PREVIEW,
        OpportunityContentType.PREDICTION_OF_DAY,
    ),
    competition_priorities=None,
    limit=None,
):
    """Select opportunities with bounded bulk reads and no writes.

    The window is ``start_at <= kickoff < end_at``. Pre-match formats require
    ``kickoff > now``; post-match review requires ``kickoff < now``. Snapshot
    provenance is bulk-read once and Stat Battle adds one bulk history query.
    All three datetime inputs must be timezone-aware.
    """

    start_at = _aware_utc(start_at, "start_at")
    end_at = _aware_utc(end_at, "end_at")
    now = _aware_utc(now, "now")
    if start_at >= end_at:
        raise ValueError("start_at must be before end_at.")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
    ):
        raise ValueError("limit must be a positive integer or None.")
    normalized_types = _normalize_content_types(content_types)
    if OpportunityContentType.WEEKEND_RADAR in normalized_types:
        raise ValueError(
            "Weekend Radar is a collection; use select_weekend_radar()."
        )
    competition_priorities = dict(competition_priorities or {})
    # Validate all overrides even when the candidate set is empty.
    competition_priority(None, competition_priorities)

    queryset = Match.objects.all() if match_queryset is None else match_queryset
    pre_types = tuple(
        value
        for value in normalized_types
        if value != OpportunityContentType.POST_MATCH_REVIEW
    )
    post_types = tuple(
        value
        for value in normalized_types
        if value == OpportunityContentType.POST_MATCH_REVIEW
    )
    matches = []
    if pre_types:
        matches = list(
            queryset.filter(
                start_timestamp__gte=start_at,
                start_timestamp__lt=end_at,
                start_timestamp__gt=now,
            )
            .select_related("home_team", "away_team", "tournament", "season")
            .order_by("start_timestamp", "id")
        )
    eligible_matches = [
        match
        for match in matches
        if is_match_preview_eligible(
            match,
            now=now,
            start_at=start_at,
            end_at=end_at,
        )
    ]
    post_matches = []
    if post_types:
        post_matches = list(
            queryset.filter(
                start_timestamp__gte=start_at,
                start_timestamp__lt=end_at,
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .filter(start_timestamp__lt=now)
            .select_related("home_team", "away_team", "tournament", "season")
            .order_by("start_timestamp", "id")
        )
    snapshots = get_official_prediction_snapshots(
        match.pk for match in (*eligible_matches, *post_matches)
    )
    forms = (
        recent_form_for_targets(eligible_matches, window=5, minimum=3)
        if OpportunityContentType.STAT_BATTLE in pre_types
        else {}
    )
    opportunities = []
    for match in eligible_matches:
        opportunities.extend(
            _build_for_match(
                match,
                snapshot=snapshots.get(match.pk),
                now=now,
                competition_priorities=competition_priorities,
                content_types=pre_types,
                recent_form=forms.get(match.pk),
            )
        )
    for match in post_matches:
        snapshot = snapshots.get(match.pk)
        if not is_post_match_review_eligible(
            match,
            now=now,
            start_at=start_at,
            end_at=end_at,
            snapshot=snapshot,
        ):
            continue
        try:
            strength, signal_count, coverage = prediction_signal_features(
                snapshot.markets,
                snapshot.markets_schema_version,
            )
        except ValidationError:
            continue
        features = OpportunityFeatures(
            time_proximity=post_match_recency(match.start_timestamp, now),
            prediction_available=1.0,
            prediction_strength=strength,
            prediction_market_count=signal_count,
            market_coverage=coverage,
            competition_priority=competition_priority(
                match.tournament_id, competition_priorities
            ),
            data_completeness=data_completeness(match),
        )
        score, components = score_features(
            OpportunityContentType.POST_MATCH_REVIEW, features
        )
        opportunities.append(
            ContentOpportunity(
                match_id=match.pk,
                content_type=OpportunityContentType.POST_MATCH_REVIEW,
                kickoff_at=match.start_timestamp.astimezone(timezone.utc),
                score=score,
                rank=None,
                features=features,
                score_components=components,
                reasons=(
                    "Finished canonical result available",
                    "Official pre-kickoff prediction available",
                ),
                prediction_snapshot_id=snapshot.pk,
            )
        )
    return rank_opportunities_within_formats(opportunities, limit=limit)
