"""Canonical score-only recent form for leakage-safe downstream content."""

from dataclasses import dataclass
from datetime import timezone
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Q

from football.application.matches import normalize_public_status
from football.models import Match


@dataclass(frozen=True, slots=True)
class TeamFormMatch:
    match_id: int
    kickoff_at: object
    goals_for: int
    goals_against: int
    points: int


@dataclass(frozen=True, slots=True)
class TeamFormSummary:
    team_id: int
    matches: tuple[TeamFormMatch, ...]
    points_per_match: float
    goals_scored_per_match: float
    goals_conceded_per_match: float
    win_rate: float

    @property
    def sample_size(self):
        return len(self.matches)


@dataclass(frozen=True, slots=True)
class MatchRecentForm:
    home: TeamFormSummary
    away: TeamFormSummary


def _rounded(value):
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def summarize_team_form(team_id, matches):
    matches = tuple(matches)
    if not matches:
        raise ValueError("Recent form cannot summarize an empty sample.")
    count = len(matches)
    return TeamFormSummary(
        team_id=team_id,
        matches=matches,
        points_per_match=_rounded(sum(item.points for item in matches) / count),
        goals_scored_per_match=_rounded(sum(item.goals_for for item in matches) / count),
        goals_conceded_per_match=_rounded(sum(item.goals_against for item in matches) / count),
        win_rate=_rounded(sum(item.points == 3 for item in matches) * 100 / count),
    )


def _team_result(match, team_id):
    if match.home_team_id == team_id:
        goals_for, goals_against = match.home_score, match.away_score
    elif match.away_team_id == team_id:
        goals_for, goals_against = match.away_score, match.home_score
    else:
        raise ValueError("Historical match does not contain requested team.")
    points = 3 if goals_for > goals_against else 1 if goals_for == goals_against else 0
    return TeamFormMatch(
        match_id=match.pk,
        kickoff_at=match.start_timestamp.astimezone(timezone.utc),
        goals_for=goals_for,
        goals_against=goals_against,
        points=points,
    )


def recent_form_for_targets(target_matches, *, window=5, minimum=3, history_queryset=None):
    """Return eligible target form in one history query, never one query per team/stat."""

    targets = tuple(target_matches)
    if not targets:
        return {}
    if (
        isinstance(window, bool)
        or not isinstance(window, int)
        or isinstance(minimum, bool)
        or not isinstance(minimum, int)
        or not 1 <= minimum <= window
    ):
        raise ValueError("Recent-form window/minimum must be positive and ordered.")
    team_ids = {
        team_id
        for target in targets
        for team_id in (target.home_team_id, target.away_team_id)
    }
    maximum_kickoff = max(target.start_timestamp for target in targets)
    queryset = Match.objects.all() if history_queryset is None else history_queryset
    historical = list(
        queryset.filter(
            Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids),
            start_timestamp__lt=maximum_kickoff,
            home_score__isnull=False,
            away_score__isnull=False,
        ).order_by("-start_timestamp", "-id")
    )
    result = {}
    for target in targets:
        sides = {}
        for side, team_id in (("home", target.home_team_id), ("away", target.away_team_id)):
            selected = []
            for match in historical:
                if len(selected) == window:
                    break
                if (
                    match.pk == target.pk
                    or match.start_timestamp >= target.start_timestamp
                    or normalize_public_status(match.status) != "finished"
                    or team_id not in (match.home_team_id, match.away_team_id)
                ):
                    continue
                selected.append(_team_result(match, team_id))
            if len(selected) < minimum:
                break
            sides[side] = summarize_team_form(team_id, selected)
        if len(sides) == 2:
            result[target.pk] = MatchRecentForm(sides["home"], sides["away"])
    return result


def recent_form_for_match(target_match, *, window=5, minimum=3, history_queryset=None):
    if not isinstance(target_match, Match) or target_match.pk is None:
        raise TypeError("A persisted canonical Match is required.")
    return recent_form_for_targets(
        (target_match,),
        window=window,
        minimum=minimum,
        history_queryset=history_queryset,
    ).get(target_match.pk)
