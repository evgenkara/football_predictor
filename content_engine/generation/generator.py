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
from content_engine.formats.settlement import settle_signal
from content_engine.generation.ru_templates import (
    RU_GENERATOR_VERSION, localized_signal, match_preview_ru,
    prediction_of_day_ru, stat_battle_ru, post_match_ru,
)
from content_engine.generation.templates import (
    match_preview_template,
    post_match_review_template,
    prediction_of_day_template,
    render_script,
    stat_battle_template,
)
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.opportunities.models import (
    ContentOpportunity,
    OpportunityContentType,
    build_content_key_preview,
)
from content_engine.opportunities.selector import is_match_preview_eligible
from football.models import Match
from football.application.matches import normalize_public_status
from football.services.recent_form import recent_form_for_match
from predictions.models import PredictionPublication, PredictionSnapshot
from predictions.services.snapshots import validate_markets_payload


GENERATOR_NAME = "deterministic_template"
GENERATOR_VERSION = "fc003.v1"
FC007A_GENERATOR_VERSION = "fc007a.v1"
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
                selection=outcome,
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
                selection=outcome,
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
                selection=outcome,
                line=line,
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
                    selection=outcome,
                    line=line,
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


def _history_payload(summary):
    return [
        {
            "match_id": item.match_id,
            "kickoff_at": format_kickoff_iso(item.kickoff_at),
            "status": "finished",
            "goals_for": item.goals_for,
            "goals_against": item.goals_against,
            "points": item.points,
        }
        for item in summary.matches
    ]


def _stat_battle_payload(form):
    return {
        "stat_battle": {
            "window": 5,
            "history_policy": "overall_last_completed_before_kickoff",
            "sample_size": {
                "home": form.home.sample_size,
                "away": form.away.sample_size,
            },
            "history": {
                "home": _history_payload(form.home),
                "away": _history_payload(form.away),
            },
            "metrics": [
                {
                    "key": "points_per_match",
                    "label": "POINTS PER MATCH",
                    "home": form.home.points_per_match,
                    "away": form.away.points_per_match,
                    "unit": "decimal",
                    "lower_is_better": False,
                },
                {
                    "key": "goals_scored_per_match",
                    "label": "GOALS SCORED / MATCH",
                    "home": form.home.goals_scored_per_match,
                    "away": form.away.goals_scored_per_match,
                    "unit": "decimal",
                    "lower_is_better": False,
                },
                {
                    "key": "goals_conceded_per_match",
                    "label": "GOALS CONCEDED / MATCH",
                    "home": form.home.goals_conceded_per_match,
                    "away": form.away.goals_conceded_per_match,
                    "unit": "decimal",
                    "lower_is_better": True,
                },
                {
                    "key": "win_rate",
                    "label": "WIN RATE",
                    "home": form.home.win_rate,
                    "away": form.away.win_rate,
                    "unit": "percent",
                    "lower_is_better": False,
                },
            ],
        }
    }


def _post_match_payload(match, settled):
    return {
        "post_match_review": {
            "final_score": {"home": match.home_score, "away": match.away_score},
            "reviewed_signals": [
                {
                    "market": item.market,
                    "label": item.label,
                    "probability": item.probability,
                    "outcome_status": item.outcome_status,
                    "selection": item.selection,
                    "line": item.line,
                }
                for item in settled
            ],
            "selection_policy": "pre_match_ranked_supported_signals.v1",
        }
    }


def _build_generated_content(match, content_type, snapshot, *, recent_form=None, language="en"):
    signals = ()
    if snapshot is not None:
        try:
            candidates = prediction_signal_candidates(match, snapshot)
            if content_type == OpportunityContentType.POST_MATCH_REVIEW:
                candidates = tuple(
                    signal
                    for signal in candidates
                    if signal.market in {
                        "match_result",
                        "both_teams_to_score",
                        "total_goals",
                    }
                )
            signals = rank_prediction_signals(candidates)
        except ValidationError as exc:
            raise UnavailablePrediction(
                "Prediction markets are not valid for generation."
            ) from exc
        if not signals:
            raise UnavailablePrediction("Prediction has no supported public signals.")

    if language == "ru":
        signals = tuple(localized_signal(signal, match) for signal in signals)
    format_payload = None
    generator_version = GENERATOR_VERSION if language == "en" else RU_GENERATOR_VERSION
    if content_type == OpportunityContentType.MATCH_PREVIEW:
        signals = signals[:1]
        title, hook, sections, cta = match_preview_ru(match, signals) if language == "ru" else match_preview_template(match, signals)
    elif content_type == OpportunityContentType.PREDICTION_OF_DAY:
        if snapshot is None:
            raise UnavailablePrediction("Prediction of the Day requires a prediction snapshot.")
        title, hook, sections, cta = prediction_of_day_ru(match, signals) if language == "ru" else prediction_of_day_template(match, signals)
    elif content_type == OpportunityContentType.STAT_BATTLE:
        if recent_form is None:
            raise StaleOpportunity("Stat Battle requires at least three prior results per team.")
        title, hook, sections, cta = stat_battle_ru(match, recent_form) if language == "ru" else stat_battle_template(match, recent_form)
        format_payload = _stat_battle_payload(recent_form)
        generator_version = FC007A_GENERATOR_VERSION if language == "en" else RU_GENERATOR_VERSION
    elif content_type == OpportunityContentType.POST_MATCH_REVIEW:
        if snapshot is None:
            raise UnavailablePrediction("Post-match Review requires a prediction snapshot.")
        settled = tuple(
            settle_signal(
                signal,
                home_score=match.home_score,
                away_score=match.away_score,
            )
            for signal in signals
        )
        title, hook, sections, cta = post_match_ru(match, settled) if language == "ru" else post_match_review_template(match, settled)
        format_payload = _post_match_payload(match, settled)
        generator_version = FC007A_GENERATOR_VERSION if language == "en" else RU_GENERATOR_VERSION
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
        generator_version=generator_version,
        format_payload=format_payload,
    )


def _load_snapshot(opportunity):
    if opportunity.prediction_snapshot_id is None:
        if opportunity.content_type in (
            OpportunityContentType.PREDICTION_OF_DAY,
            OpportunityContentType.POST_MATCH_REVIEW,
        ):
            raise UnavailablePrediction("Prediction-backed opportunity has no snapshot.")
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
    if opportunity.content_type == OpportunityContentType.POST_MATCH_REVIEW:
        if (
            match.start_timestamp >= now
            or normalize_public_status(match.status) != "finished"
            or match.home_score is None
            or match.away_score is None
        ):
            raise StaleOpportunity("Match is no longer eligible for post-match review.")
    elif not is_match_preview_eligible(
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
        if (
            opportunity.content_type == OpportunityContentType.POST_MATCH_REVIEW
            and snapshot.generated_at >= match.start_timestamp
        ):
            raise UnavailablePrediction(
                "Post-match Review requires a snapshot generated before kickoff."
            )

    if opportunity.content_type in (
        OpportunityContentType.PREDICTION_OF_DAY,
        OpportunityContentType.POST_MATCH_REVIEW,
    ):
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


def _equivalent_item(item, *, match, snapshot, generated, payload, language="en"):
    return (
        item.content_type == generated.content_type
        and item.primary_match_id == match.pk
        and item.prediction_snapshot_id == (snapshot.pk if snapshot else None)
        and item.payload_version == generated.payload_version
        and item.language == language
        and item.title == generated.title
        and item.hook == generated.hook
        and item.script_text == generated.script_text
        and item.structured_payload == payload
    )


def _existing_result(content_key, *, match, snapshot, generated, payload, language="en"):
    item = ContentItem.objects.select_for_update().filter(content_key=content_key).first()
    if item is None:
        return None
    if not _equivalent_item(
        item,
        match=match,
        snapshot=snapshot,
        generated=generated,
        payload=payload,
        language=language,
    ):
        raise ContentProvenanceConflict(
            f"Content key {content_key!r} already has incompatible provenance or content."
        )
    return ContentGenerationResult(GenerationDisposition.EXISTING, item)


@transaction.atomic
def generate_content_from_opportunity(opportunity, *, now, language="en"):
    """Revalidate one ephemeral opportunity and idempotently persist ready content."""

    if language not in {"en", "ru"}:
        raise InvalidGenerationInput("Only English and Russian are supported.")
    if not isinstance(opportunity, ContentOpportunity):
        raise InvalidGenerationInput("A ContentOpportunity instance is required.")
    if now is None or now.tzinfo is None or now.utcoffset() is None:
        raise InvalidGenerationInput("now must be a timezone-aware datetime.")
    if not isinstance(opportunity.content_type, OpportunityContentType):
        raise UnsupportedContentType(
            f"FC-003 does not support {opportunity.content_type!r}."
        )

    match, snapshot = _revalidate_opportunity(opportunity, now)
    recent_form = None
    if opportunity.content_type == OpportunityContentType.STAT_BATTLE:
        recent_form = recent_form_for_match(match, window=5, minimum=3)
    generated = _build_generated_content(
        match,
        opportunity.content_type,
        snapshot,
        recent_form=recent_form,
        language=language,
    )
    payload = generated_content_payload(generated)
    content_key = build_content_key_preview(opportunity)
    if language == "ru":
        content_key = f"{content_key}:ru:v1"
    existing = _existing_result(
        content_key,
        match=match,
        snapshot=snapshot,
        generated=generated,
        payload=payload,
        language=language,
    )
    if existing is not None:
        return existing

    item = ContentItem(
        content_key=content_key,
        content_type=generated.content_type,
        status=ContentItem.Status.READY,
        language=language,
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
            language=language,
        )
        if existing is not None:
            return existing
        if isinstance(exc, ValidationError):
            raise GeneratedContentValidationError(
                "Generated ContentItem did not satisfy the persistence contract."
            ) from exc
        raise
    return ContentGenerationResult(GenerationDisposition.CREATED, item)
