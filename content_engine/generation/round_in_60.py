"""Atomic deterministic Round in 60 content generation."""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from content_engine.generation.formatting import format_kickoff_iso
from content_engine.generation.models import (
    ContentGenerationResult,
    ContentProvenanceConflict,
    GeneratedContentValidationError,
    GenerationDisposition,
    InvalidGenerationInput,
    StaleOpportunity,
)
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.opportunities.round_in_60 import (
    RoundIn60Selection,
    select_round_in_60,
)
from content_engine.services.provenance import (
    MatchProvenanceInput,
    attach_match_provenance,
    ordered_match_provenance,
)
from football.services.round_facts import MatchWinner


GENERATOR_NAME = "deterministic_template"
GENERATOR_VERSION = "fc007b3d.v1"
CTA_TEXT = "More football stories in Magicscore."


def build_round_in_60_content_key(selection):
    if not isinstance(selection, RoundIn60Selection):
        raise TypeError("RoundIn60Selection is required.")
    facts = selection.facts
    return (
        f"round-in-60:t{facts.tournament_id}:s{facts.season_id}:"
        f"r{facts.round_number}:v1"
    )


def _result_payload(result):
    match = result.match
    return {
        "position": None,
        "match_id": match.pk,
        "home_team_id": match.home_team_id,
        "away_team_id": match.away_team_id,
        "home_team": match.home_team.name,
        "away_team": match.away_team.name,
        "kickoff": format_kickoff_iso(match.start_timestamp),
        "home_score": result.home_score,
        "away_score": result.away_score,
        "total_goals": result.total_goals,
        "goal_difference": result.goal_difference,
        "winner": result.winner.value,
        "clean_sheet": result.clean_sheet,
    }


def _score_phrase(result):
    if result.winner == MatchWinner.HOME:
        winner = result.match.home_team.name
        loser = result.match.away_team.name
        winner_score, loser_score = result.home_score, result.away_score
    else:
        winner = result.match.away_team.name
        loser = result.match.home_team.name
        winner_score, loser_score = result.away_score, result.home_score
    score = (
        f"{winner_score} nil"
        if loser_score == 0
        else f"{winner_score} to {loser_score}"
    )
    return winner, loser, score


def _biggest_margin_text(result):
    winner, loser, score = _score_phrase(result)
    return f"The biggest winning margin came from {winner}, {score} against {loser}."


def _highest_scoring_text(result):
    match = result.match
    if result.winner == MatchWinner.DRAW:
        return (
            f"The highest-scoring match finished {result.home_score} all between "
            f"{match.home_team.name} and {match.away_team.name}."
        )
    return (
        f"The highest-scoring match was {match.home_team.name} "
        f"{result.home_score}, {match.away_team.name} {result.away_score}."
    )


def _outcome_text(facts):
    return (
        f"{facts.home_wins} home wins, {facts.away_wins} away wins, "
        f"and {facts.draws} draws."
    )


def _terminal_summary(facts):
    parts = [f"{facts.result_match_count} results"]
    for count, label in (
        (facts.postponed_count, "postponed"),
        (facts.cancelled_count, "cancelled"),
        (facts.abandoned_count, "abandoned"),
        (facts.awarded_count, "awarded"),
        (facts.walkover_count, "walkover"),
    ):
        if count:
            parts.append(f"{count} {label}")
    return ", ".join(parts) + "."


def _payload(selection):
    facts = selection.facts
    tournament = facts.matches[0].tournament
    season = facts.matches[0].season
    first = facts.result_matches[0].match
    result_matches = []
    by_match_id = {}
    for position, result in enumerate(facts.result_matches):
        entry = _result_payload(result)
        entry["position"] = position
        result_matches.append(entry)
        by_match_id[result.match_id] = entry

    title_text = f"{tournament.name}, round {facts.round_number}."
    totals_text = (
        f"{facts.result_match_count} results produced {facts.total_goals} goals."
    )
    outcome_text = _outcome_text(facts)
    biggest_text = (
        _biggest_margin_text(facts.biggest_winning_margin)
        if facts.biggest_winning_margin is not None
        else None
    )
    highest_text = _highest_scoring_text(facts.highest_scoring_match)
    summary_text = _terminal_summary(facts)
    sections = [
        {"kind": "round_title", "text": title_text, "facts": []},
        {"kind": "round_numbers", "text": f"{totals_text} {outcome_text}", "facts": []},
        {"kind": "highest_scoring", "text": highest_text, "facts": []},
        {"kind": "round_summary", "text": summary_text, "facts": []},
        {"kind": "cta", "text": CTA_TEXT, "facts": []},
    ]
    script_lines = [
        title_text,
        totals_text,
        outcome_text,
        highest_text,
        summary_text,
        CTA_TEXT,
    ]
    if biggest_text is not None:
        sections.insert(2, {"kind": "biggest_margin", "text": biggest_text, "facts": []})
        script_lines.insert(3, biggest_text)
    return {
        "version": CONTENT_PAYLOAD_VERSION,
        "content_type": ContentItem.ContentType.ROUND_IN_60,
        "generator": {"name": GENERATOR_NAME, "version": GENERATOR_VERSION},
        # The first ordered result remains the core content.v1 match for shared
        # tooling. Complete identity and ordering live in relational provenance.
        "match": {
            "id": first.pk,
            "home_team_id": first.home_team_id,
            "away_team_id": first.away_team_id,
            "home_team": first.home_team.name,
            "away_team": first.away_team.name,
            "tournament": tournament.name,
            "country_code": tournament.country_code,
            "kickoff_at": format_kickoff_iso(first.start_timestamp),
        },
        "narrative": {"hook": title_text, "sections": sections},
        "cta": {"text": CTA_TEXT},
        "round_in_60": {
            "tournament": {
                "id": facts.tournament_id,
                "name": tournament.name,
                "country_code": tournament.country_code,
            },
            "season": {"id": facts.season_id, "name": season.name},
            "round_number": facts.round_number,
            "persisted_member_count": facts.persisted_member_count,
            "result_match_count": facts.result_match_count,
            "postponed_count": facts.postponed_count,
            "cancelled_count": facts.cancelled_count,
            "abandoned_count": facts.abandoned_count,
            "awarded_count": facts.awarded_count,
            "walkover_count": facts.walkover_count,
            "total_goals": facts.total_goals,
            "home_wins": facts.home_wins,
            "away_wins": facts.away_wins,
            "draws": facts.draws,
            "clean_sheet_wins": facts.clean_sheet_wins,
            "result_matches": result_matches,
            "highest_scoring_match": dict(
                by_match_id[facts.highest_scoring_match.match_id]
            ),
            "biggest_winning_margin": (
                dict(by_match_id[facts.biggest_winning_margin.match_id])
                if facts.biggest_winning_margin is not None
                else None
            ),
            "highest_scoring_draw": (
                dict(by_match_id[facts.highest_scoring_draw.match_id])
                if facts.highest_scoring_draw is not None
                else None
            ),
            "most_goals_by_one_team_match": dict(
                by_match_id[facts.most_goals_by_one_team_match.match_id]
            ),
        },
        "_script_text": " ".join(script_lines),
    }


def _payload_without_internal(payload):
    result = dict(payload)
    result.pop("_script_text")
    return result


def _equivalent(item, *, payload, selection):
    expected_rows = tuple(
        (position, result.match_id, None)
        for position, result in enumerate(selection.facts.result_matches)
    )
    actual_rows = tuple(
        (row.position, row.match_id, row.prediction_snapshot_id)
        for row in ordered_match_provenance(item)
    )
    facts = selection.facts
    return (
        item.content_type == ContentItem.ContentType.ROUND_IN_60
        and item.primary_match_id == facts.result_matches[0].match_id
        and item.prediction_snapshot_id is None
        and item.payload_version == CONTENT_PAYLOAD_VERSION
        and item.language == "en"
        and item.title == f"Round in 60 — {facts.matches[0].tournament.name} Round {facts.round_number}"
        and item.hook == f"{facts.matches[0].tournament.name}, round {facts.round_number}."
        and item.script_text == payload["_script_text"]
        and item.structured_payload == _payload_without_internal(payload)
        and actual_rows == expected_rows
    )


def _selection_fingerprint(selection):
    facts = selection.facts
    payload = _payload(selection)["round_in_60"]
    return (
        facts.tournament_id,
        facts.season_id,
        facts.round_number,
        payload,
    )


@transaction.atomic
def generate_round_in_60_content(selection):
    """Revalidate facts, persist idempotently, and attach result-only provenance."""

    if not isinstance(selection, RoundIn60Selection):
        raise InvalidGenerationInput("A RoundIn60Selection is required.")
    facts = selection.facts
    first_member = facts.matches[0]
    refreshed = select_round_in_60(
        tournament=first_member.tournament,
        season=first_member.season,
        round_number=facts.round_number,
    )
    if refreshed is None or _selection_fingerprint(refreshed) != _selection_fingerprint(selection):
        raise StaleOpportunity("Round in 60 facts changed during generation.")
    selection = refreshed
    facts = selection.facts
    payload = _payload(selection)
    content_key = build_round_in_60_content_key(selection)
    existing = ContentItem.objects.select_for_update().filter(
        content_key=content_key
    ).first()
    if existing is not None:
        if not _equivalent(existing, payload=payload, selection=selection):
            raise ContentProvenanceConflict(
                f"Content key {content_key!r} already has incompatible content."
            )
        return ContentGenerationResult(GenerationDisposition.EXISTING, existing)

    tournament_name = facts.matches[0].tournament.name
    item = ContentItem(
        content_key=content_key,
        content_type=ContentItem.ContentType.ROUND_IN_60,
        status=ContentItem.Status.READY,
        language="en",
        primary_match=facts.result_matches[0].match,
        prediction_snapshot=None,
        title=f"Round in 60 — {tournament_name} Round {facts.round_number}",
        hook=f"{tournament_name}, round {facts.round_number}.",
        script_text=payload["_script_text"],
        structured_payload=_payload_without_internal(payload),
        payload_version=CONTENT_PAYLOAD_VERSION,
    )
    try:
        item.save()
        attach_match_provenance(
            item,
            tuple(
                MatchProvenanceInput(result.match)
                for result in facts.result_matches
            ),
        )
    except (IntegrityError, ValidationError) as exc:
        raise GeneratedContentValidationError(
            "Round in 60 did not satisfy the persistence contract."
        ) from exc
    return ContentGenerationResult(GenerationDisposition.CREATED, item)
