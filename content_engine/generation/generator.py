"""Transaction-safe deterministic ContentItem generation from FC-002 opportunities."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from content_engine.generation.formatting import format_kickoff_iso
from content_engine.generation.models import (
    ContentGenerationResult,
    ContentProvenanceConflict,
    GeneratedContent,
    GeneratedContentValidationError,
    GeneratedPredictionSignal,
    GenerationDisposition,
    InvalidGenerationInput,
    InvalidOpportunityProvenance,
    StaleOpportunity,
    UnavailablePrediction,
    UnsupportedContentType,
)
from content_engine.generation.payloads import generated_content_payload
from content_engine.generation.templates import (
    match_preview_template,
    prediction_of_day_template,
    render_script,
)
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.opportunities.models import (
    ContentOpportunity,
    OpportunityContentType,
    build_content_key_preview,
)
from content_engine.opportunities.selector import is_match_preview_eligible
from football.models import Match
from predictions.models import PredictionPublication, PredictionSnapshot
from predictions.services.snapshots import validate_markets_payload


GENERATOR_NAME = "deterministic_template"
GENERATOR_VERSION = "fc003.v1"
MIN_SCRIPT_LENGTH = 80
MAX_SCRIPT_LENGTH = 600
MAX_TITLE_LENGTH = 255

# Separation and probability determine signal strength. This order is a stable
# readability tie-breaker only: broad match outcome, BTTS, total, then team total.
MARKET_READABILITY_PRIORITY = {
    "match_result": 0,
    "both_teams_to_score": 1,
    "total_goals": 2,
    "team_totals": 3,
}


def _selected_outcome(group, outcome_order):
    outcome = min(outcome_order, key=lambda key: (-group[key], outcome_order.index(key)))
    ordered_probabilities = sorted(group.values(), reverse=True)
    return outcome, float(ordered_probabilities[0] - ordered_probabilities[1])


def prediction_signal_candidates(match, snapshot):
    """Build one strongest displayed outcome per persisted probability group."""

    validate_markets_payload(snapshot.markets_schema_version, snapshot.markets)
    markets = snapshot.markets
    candidates = []

    if "match_result" in markets:
        group = markets["match_result"]
        outcome, separation = _selected_outcome(group, ("home", "draw", "away"))
        labels = {
            "home": f"{match.home_team.name} win",
            "draw": "Draw",
            "away": f"{match.away_team.name} win",
        }
        candidates.append(
            GeneratedPredictionSignal(
                market="match_result",
                label=labels[outcome],
                probability=group[outcome],
                separation=separation,
            )
        )

    if "both_teams_to_score" in markets:
        group = markets["both_teams_to_score"]
        outcome, separation = _selected_outcome(group, ("yes", "no"))
        candidates.append(
            GeneratedPredictionSignal(
                market="both_teams_to_score",
                label=f"Both teams to score — {outcome.title()}",
                probability=group[outcome],
                separation=separation,
            )
        )

    for line in sorted(markets.get("total_goals", {}), key=float):
        group = markets["total_goals"][line]
        outcome, separation = _selected_outcome(group, ("over", "under"))
        candidates.append(
            GeneratedPredictionSignal(
                market="total_goals",
                label=f"{outcome.title()} {line} goals",
                probability=group[outcome],
                separation=separation,
            )
        )

    team_names = {"home": match.home_team.name, "away": match.away_team.name}
    team_totals = markets.get("team_totals", {})
    for side in ("home", "away"):
        if side not in team_totals:
            continue
        for line in sorted(team_totals[side], key=float):
            group = team_totals[side][line]
            outcome, separation = _selected_outcome(group, ("over", "under"))
            candidates.append(
                GeneratedPredictionSignal(
                    market="team_totals",
                    label=f"{team_names[side]} {outcome} {line} goals",
                    probability=group[outcome],
                    separation=separation,
                    team=team_names[side],
                )
            )
    return tuple(candidates)


def rank_prediction_signals(signals, *, limit=3):
    """Rank by distinction, preferring diverse namespaces for supporting slots."""

    ordered = sorted(
        signals,
        key=lambda signal: (
            -signal.separation,
            -signal.probability,
            MARKET_READABILITY_PRIORITY[signal.market],
            signal.label,
        ),
    )
    if not ordered or limit <= 0:
        return ()
    chosen = [ordered[0]]
    used_markets = {ordered[0].market}
    for signal in ordered[1:]:
        if signal.market not in used_markets:
            chosen.append(signal)
            used_markets.add(signal.market)
            if len(chosen) == limit:
                return tuple(chosen)
    for signal in ordered[1:]:
        if signal not in chosen:
            chosen.append(signal)
            if len(chosen) == limit:
                break
    return tuple(chosen)


def _validate_generated_text(title, script_text):
    if not title or len(title) > MAX_TITLE_LENGTH:
        raise GeneratedContentValidationError(
            f"Generated title must contain 1..{MAX_TITLE_LENGTH} characters."
        )
    if not MIN_SCRIPT_LENGTH <= len(script_text) <= MAX_SCRIPT_LENGTH:
        raise GeneratedContentValidationError(
            f"Generated script must contain {MIN_SCRIPT_LENGTH}..{MAX_SCRIPT_LENGTH} characters."
        )


def _build_generated_content(match, content_type, snapshot):
    signals = ()
    if snapshot is not None:
        try:
            signals = rank_prediction_signals(
                prediction_signal_candidates(match, snapshot),
            )
        except ValidationError as exc:
            raise UnavailablePrediction(
                "Prediction markets are not valid for generation."
            ) from exc
        if not signals:
            raise UnavailablePrediction("Prediction has no supported public signals.")

    if content_type == OpportunityContentType.MATCH_PREVIEW:
        title, hook, sections, cta = match_preview_template(match, signals)
    elif content_type == OpportunityContentType.PREDICTION_OF_DAY:
        if snapshot is None:
            raise UnavailablePrediction("Prediction of the Day requires a prediction snapshot.")
        title, hook, sections, cta = prediction_of_day_template(match, signals)
    else:
        raise UnsupportedContentType(f"FC-003 does not support {content_type!r}.")

    script_text = render_script(sections)
    _validate_generated_text(title, script_text)
    return GeneratedContent(
        content_type=content_type.value,
        match_id=match.pk,
        home_team=match.home_team.name,
        away_team=match.away_team.name,
        tournament=match.tournament.name,
        country_code=match.tournament.country_code,
        kickoff_at=format_kickoff_iso(match.start_timestamp),
        prediction_snapshot_id=snapshot.pk if snapshot is not None else None,
        title=title,
        hook=hook,
        sections=sections,
        signals=signals,
        cta=cta,
        script_text=script_text,
        payload_version=CONTENT_PAYLOAD_VERSION,
        generator_name=GENERATOR_NAME,
        generator_version=GENERATOR_VERSION,
    )


def _load_snapshot(opportunity):
    if opportunity.prediction_snapshot_id is None:
        if opportunity.content_type == OpportunityContentType.PREDICTION_OF_DAY:
            raise UnavailablePrediction("Prediction of the Day opportunity has no snapshot.")
        return None
    try:
        return PredictionSnapshot.objects.select_for_update().get(
            pk=opportunity.prediction_snapshot_id
        )
    except PredictionSnapshot.DoesNotExist as exc:
        raise UnavailablePrediction("Opportunity prediction snapshot no longer exists.") from exc


def _revalidate_opportunity(opportunity, now):
    snapshot = _load_snapshot(opportunity)
    try:
        match = (
            Match.objects.select_for_update()
            .select_related("home_team", "away_team", "tournament", "season")
            .get(pk=opportunity.match_id)
        )
    except Match.DoesNotExist as exc:
        raise StaleOpportunity("Opportunity match no longer exists.") from exc

    if snapshot is not None and snapshot.match_id != match.pk:
        raise InvalidOpportunityProvenance(
            "Opportunity snapshot does not belong to its canonical match."
        )
    if not opportunity.eligible:
        raise StaleOpportunity("Opportunity is no longer marked eligible.")
    if match.start_timestamp != opportunity.kickoff_at:
        raise StaleOpportunity("Canonical kickoff changed after opportunity selection.")
    if not is_match_preview_eligible(
        match,
        now=now,
        start_at=opportunity.kickoff_at,
        end_at=opportunity.kickoff_at + timedelta(microseconds=1),
    ):
        raise StaleOpportunity("Match is no longer eligible for pre-match content.")

    if snapshot is not None:
        cutoff = snapshot.data_cutoff_at
        if (
            cutoff is None
            or cutoff.tzinfo is None
            or cutoff.utcoffset() is None
            or cutoff >= match.start_timestamp
        ):
            raise UnavailablePrediction("Snapshot data cutoff is not valid before kickoff.")

    if opportunity.content_type == OpportunityContentType.PREDICTION_OF_DAY:
        publication = (
            PredictionPublication.objects.select_for_update()
            .filter(match_id=match.pk)
            .first()
        )
        if publication is None:
            raise UnavailablePrediction("Match has no current official prediction.")
        if publication.snapshot_id != opportunity.prediction_snapshot_id:
            raise StaleOpportunity(
                "Current official prediction changed after opportunity selection."
            )
    return match, snapshot


def _equivalent_item(item, *, match, snapshot, generated, payload):
    return (
        item.content_type == generated.content_type
        and item.primary_match_id == match.pk
        and item.prediction_snapshot_id == (snapshot.pk if snapshot else None)
        and item.payload_version == generated.payload_version
        and item.language == "en"
        and item.title == generated.title
        and item.hook == generated.hook
        and item.script_text == generated.script_text
        and item.structured_payload == payload
    )


def _existing_result(content_key, *, match, snapshot, generated, payload):
    item = ContentItem.objects.select_for_update().filter(content_key=content_key).first()
    if item is None:
        return None
    if not _equivalent_item(
        item,
        match=match,
        snapshot=snapshot,
        generated=generated,
        payload=payload,
    ):
        raise ContentProvenanceConflict(
            f"Content key {content_key!r} already has incompatible provenance or content."
        )
    return ContentGenerationResult(GenerationDisposition.EXISTING, item)


@transaction.atomic
def generate_content_from_opportunity(opportunity, *, now):
    """Revalidate one ephemeral opportunity and idempotently persist ready content."""

    if not isinstance(opportunity, ContentOpportunity):
        raise InvalidGenerationInput("A ContentOpportunity instance is required.")
    if now is None or now.tzinfo is None or now.utcoffset() is None:
        raise InvalidGenerationInput("now must be a timezone-aware datetime.")
    if opportunity.content_type not in (
        OpportunityContentType.MATCH_PREVIEW,
        OpportunityContentType.PREDICTION_OF_DAY,
    ):
        raise UnsupportedContentType(
            f"FC-003 does not support {opportunity.content_type!r}."
        )

    match, snapshot = _revalidate_opportunity(opportunity, now)
    generated = _build_generated_content(match, opportunity.content_type, snapshot)
    payload = generated_content_payload(generated)
    content_key = build_content_key_preview(opportunity)
    existing = _existing_result(
        content_key,
        match=match,
        snapshot=snapshot,
        generated=generated,
        payload=payload,
    )
    if existing is not None:
        return existing

    item = ContentItem(
        content_key=content_key,
        content_type=generated.content_type,
        status=ContentItem.Status.READY,
        language="en",
        primary_match=match,
        prediction_snapshot=snapshot,
        title=generated.title,
        hook=generated.hook,
        script_text=generated.script_text,
        structured_payload=payload,
        payload_version=generated.payload_version,
    )
    try:
        with transaction.atomic():
            item.save()
    except (IntegrityError, ValidationError) as exc:
        existing = _existing_result(
            content_key,
            match=match,
            snapshot=snapshot,
            generated=generated,
            payload=payload,
        )
        if existing is not None:
            return existing
        if isinstance(exc, ValidationError):
            raise GeneratedContentValidationError(
                "Generated ContentItem did not satisfy the persistence contract."
            ) from exc
        raise
    return ContentGenerationResult(GenerationDisposition.CREATED, item)
