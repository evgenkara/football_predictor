"""Round in 60 multi-match factual recap definition."""

from content_engine.formats.base import ContentFormatDefinition
from content_engine.rendering.models import RenderRoundIn60, RenderRoundResult


MAX_RESULT_MATCHES = 40


def _object(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object.")
    return value


def _text(value, name, *, allow_blank=False):
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        raise ValueError(f"{name} must be single-line text.")
    value = value.strip()
    if not value and not allow_blank:
        raise ValueError(f"{name} must be non-empty text.")
    return value


def _integer(value, name, *, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum}.")
    return value


def _positive_id(value, name):
    return _integer(value, name, minimum=1)


def _result(raw, position):
    raw = _object(raw, "round result")
    if _integer(raw.get("position"), "position") != position:
        raise ValueError("Round result positions must be contiguous and ordered.")
    home_score = _integer(raw.get("home_score"), "home_score")
    away_score = _integer(raw.get("away_score"), "away_score")
    total_goals = _integer(raw.get("total_goals"), "total_goals")
    goal_difference = raw.get("goal_difference")
    if isinstance(goal_difference, bool) or not isinstance(goal_difference, int):
        raise ValueError("goal_difference must be an integer.")
    if total_goals != home_score + away_score:
        raise ValueError("Round result total_goals is inconsistent with its score.")
    if goal_difference != home_score - away_score:
        raise ValueError("Round result goal_difference is inconsistent with its score.")
    expected_winner = "home" if home_score > away_score else "away" if away_score > home_score else "draw"
    winner = _text(raw.get("winner"), "winner")
    if winner != expected_winner:
        raise ValueError("Round result winner is inconsistent with its score.")
    clean_sheet = raw.get("clean_sheet")
    if not isinstance(clean_sheet, bool):
        raise ValueError("clean_sheet must be boolean.")
    expected_clean_sheet = winner != "draw" and min(home_score, away_score) == 0
    if clean_sheet != expected_clean_sheet:
        raise ValueError("Round result clean_sheet is inconsistent with its score.")
    home_team_id = _positive_id(raw.get("home_team_id"), "home_team_id")
    away_team_id = _positive_id(raw.get("away_team_id"), "away_team_id")
    if home_team_id == away_team_id:
        raise ValueError("Round result teams must differ.")
    return RenderRoundResult(
        position=position,
        match_id=_positive_id(raw.get("match_id"), "match_id"),
        home_team_id=home_team_id,
        away_team_id=away_team_id,
        home_team=_text(raw.get("home_team"), "home_team"),
        away_team=_text(raw.get("away_team"), "away_team"),
        kickoff_at=_text(raw.get("kickoff"), "kickoff"),
        home_score=home_score,
        away_score=away_score,
        total_goals=total_goals,
        goal_difference=goal_difference,
        winner=winner,
        clean_sheet=clean_sheet,
    )


def _highlight(raw, *, name, by_match_id, required):
    if raw is None:
        if required:
            raise ValueError(f"{name} is required.")
        return None
    raw = _object(raw, name)
    match_id = _positive_id(raw.get("match_id"), f"{name}.match_id")
    result = by_match_id.get(match_id)
    if result is None:
        raise ValueError(f"{name} must reference an ordered round result.")
    if raw != _result_dict(result):
        raise ValueError(f"{name} must mirror its ordered round result.")
    return result


def _result_dict(result):
    return {
        "position": result.position,
        "match_id": result.match_id,
        "home_team_id": result.home_team_id,
        "away_team_id": result.away_team_id,
        "home_team": result.home_team,
        "away_team": result.away_team,
        "kickoff": result.kickoff_at,
        "home_score": result.home_score,
        "away_score": result.away_score,
        "total_goals": result.total_goals,
        "goal_difference": result.goal_difference,
        "winner": result.winner,
        "clean_sheet": result.clean_sheet,
    }


def validate_payload(payload, *, match, signals, content_item=None):
    if signals:
        raise ValueError("Round in 60 does not accept prediction signals.")
    data = _object(payload.get("round_in_60"), "Round in 60 payload namespace")
    tournament = _object(data.get("tournament"), "tournament")
    season = _object(data.get("season"), "season")
    tournament_id = _positive_id(tournament.get("id"), "tournament.id")
    season_id = _positive_id(season.get("id"), "season.id")
    tournament_name = _text(tournament.get("name"), "tournament.name")
    season_name = _text(season.get("name"), "season.name")
    _text(tournament.get("country_code"), "tournament.country_code", allow_blank=True)
    round_number = _integer(data.get("round_number"), "round_number", minimum=1)
    persisted_member_count = _integer(
        data.get("persisted_member_count"), "persisted_member_count", minimum=1
    )
    result_match_count = _integer(
        data.get("result_match_count"), "result_match_count", minimum=1
    )
    counts = {
        name: _integer(data.get(name), name)
        for name in (
            "postponed_count",
            "cancelled_count",
            "abandoned_count",
            "awarded_count",
            "walkover_count",
            "total_goals",
            "home_wins",
            "away_wins",
            "draws",
            "clean_sheet_wins",
        )
    }
    raw_results = data.get("result_matches")
    if (
        not isinstance(raw_results, list)
        or not 1 <= len(raw_results) <= MAX_RESULT_MATCHES
        or len(raw_results) != result_match_count
    ):
        raise ValueError("Round in 60 requires its declared one to forty results.")
    results = tuple(_result(raw, position) for position, raw in enumerate(raw_results))
    match_ids = [result.match_id for result in results]
    team_ids = [
        team_id
        for result in results
        for team_id in (result.home_team_id, result.away_team_id)
    ]
    if len(match_ids) != len(set(match_ids)) or len(team_ids) != len(set(team_ids)):
        raise ValueError("Round in 60 result match and team identities must be unique.")
    if persisted_member_count != result_match_count + sum(
        counts[name]
        for name in (
            "postponed_count",
            "cancelled_count",
            "abandoned_count",
            "awarded_count",
            "walkover_count",
        )
    ):
        raise ValueError("Round in 60 terminal member counts are inconsistent.")
    if counts["total_goals"] != sum(result.total_goals for result in results):
        raise ValueError("Round in 60 total goals are inconsistent with its results.")
    if counts["home_wins"] != sum(result.winner == "home" for result in results):
        raise ValueError("Round in 60 home wins are inconsistent with its results.")
    if counts["away_wins"] != sum(result.winner == "away" for result in results):
        raise ValueError("Round in 60 away wins are inconsistent with its results.")
    if counts["draws"] != sum(result.winner == "draw" for result in results):
        raise ValueError("Round in 60 draws are inconsistent with its results.")
    if counts["clean_sheet_wins"] != sum(result.clean_sheet for result in results):
        raise ValueError("Round in 60 clean-sheet wins are inconsistent with its results.")
    if match_ids[0] != payload.get("match", {}).get("id"):
        raise ValueError("The first round result must match the core content.v1 match.")
    if match.tournament != tournament_name:
        raise ValueError("Round in 60 tournament differs from the core match.")
    by_match_id = {result.match_id: result for result in results}
    highest = _highlight(
        data.get("highest_scoring_match"),
        name="highest_scoring_match",
        by_match_id=by_match_id,
        required=True,
    )
    biggest = _highlight(
        data.get("biggest_winning_margin"),
        name="biggest_winning_margin",
        by_match_id=by_match_id,
        required=False,
    )
    highest_draw = _highlight(
        data.get("highest_scoring_draw"),
        name="highest_scoring_draw",
        by_match_id=by_match_id,
        required=False,
    )
    most_team_goals = _highlight(
        data.get("most_goals_by_one_team_match"),
        name="most_goals_by_one_team_match",
        by_match_id=by_match_id,
        required=True,
    )
    return RenderRoundIn60(
        tournament_id=tournament_id,
        tournament=tournament_name,
        season_id=season_id,
        season=season_name,
        round_number=round_number,
        persisted_member_count=persisted_member_count,
        result_match_count=result_match_count,
        postponed_count=counts["postponed_count"],
        cancelled_count=counts["cancelled_count"],
        abandoned_count=counts["abandoned_count"],
        awarded_count=counts["awarded_count"],
        walkover_count=counts["walkover_count"],
        total_goals=counts["total_goals"],
        home_wins=counts["home_wins"],
        away_wins=counts["away_wins"],
        draws=counts["draws"],
        clean_sheet_wins=counts["clean_sheet_wins"],
        result_matches=results,
        highest_scoring_match=highest,
        biggest_winning_margin=biggest,
        highest_scoring_draw=highest_draw,
        most_goals_by_one_team_match=most_team_goals,
    )


def build_scene_plan(content):
    from content_engine.rendering.scenes import build_round_in_60_timeline

    return build_round_in_60_timeline(content)


def build_narration_plan(content_item, content, timeline, *, presentation_timezone):
    from content_engine.audio.narration import build_round_in_60_narration_plan

    return build_round_in_60_narration_plan(
        content_item,
        content,
        timeline,
        presentation_timezone=presentation_timezone,
    )


DEFINITION = ContentFormatDefinition(
    content_type="round_in_60",
    display_name="Round in 60",
    lifecycle="post_match",
    payload_validator=validate_payload,
    scene_plan_builder=build_scene_plan,
    narration_plan_builder=build_narration_plan,
)
