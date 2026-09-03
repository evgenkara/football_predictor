"""Deterministic factual summaries for one persisted canonical round."""

from dataclasses import dataclass
from enum import Enum

from football.application.matches import normalize_public_status
from football.models import Match, Season, Tournament


MAX_ROUND_MEMBERS = 40


class RoundFactsError(ValueError):
    """Base error for controlled round-facts failures."""


class InvalidRoundIdentity(RoundFactsError):
    """Raised when canonical round identity is missing or inconsistent."""


class EmptyRound(RoundFactsError):
    """Raised when canonical storage contains no members for the round."""


class RoundMemberLimitExceeded(RoundFactsError):
    """Raised before constructing facts for a pathologically large round."""

    def __init__(self, *, maximum: int):
        self.maximum = maximum
        super().__init__(f"Round exceeds the safety maximum of {maximum} members.")


class RoundMemberState(str, Enum):
    FINISHED = "finished"
    POSTPONED = "postponed"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"
    AWARDED = "awarded"
    WALKOVER = "walkover"
    PENDING_OR_ACTIVE = "pending_or_active"
    INVALID = "invalid"


class MatchWinner(str, Enum):
    HOME = "home"
    AWAY = "away"
    DRAW = "draw"


class RoundDataQualityIssueCode(str, Enum):
    DUPLICATE_FIXTURE = "duplicate_fixture"
    DUPLICATE_TEAM = "duplicate_team"
    INVALID_TEAM_ASSIGNMENT = "invalid_team_assignment"
    MISSING_SCORE_FOR_FINISHED = "missing_score_for_finished"
    UNKNOWN_STATUS = "unknown_status"


@dataclass(frozen=True, slots=True)
class RoundIdentity:
    tournament: Tournament
    season: Season
    round_number: int

    def __post_init__(self):
        if not isinstance(self.tournament, Tournament) or self.tournament.pk is None:
            raise InvalidRoundIdentity("A persisted canonical Tournament is required.")
        if not isinstance(self.season, Season) or self.season.pk is None:
            raise InvalidRoundIdentity("A persisted canonical Season is required.")
        if self.season.tournament_id != self.tournament.pk:
            raise InvalidRoundIdentity(
                "The canonical Season must belong to the supplied Tournament."
            )
        if (
            isinstance(self.round_number, bool)
            or not isinstance(self.round_number, int)
            or self.round_number <= 0
        ):
            raise InvalidRoundIdentity("round_number must be a positive integer.")


@dataclass(frozen=True, slots=True)
class RoundDataQualityIssue:
    code: RoundDataQualityIssueCode
    match_ids: tuple[int, ...]
    team_id: int | None = None


@dataclass(frozen=True, slots=True)
class RoundMemberFact:
    match: Match
    normalized_status: str
    state: RoundMemberState

    @property
    def match_id(self) -> int:
        return self.match.pk


@dataclass(frozen=True, slots=True)
class ResultMatchFact:
    match: Match
    home_score: int
    away_score: int
    total_goals: int
    goal_difference: int
    winner: MatchWinner
    clean_sheet: bool

    @property
    def match_id(self) -> int:
        return self.match.pk

    @property
    def home_goals(self) -> int:
        return self.home_score

    @property
    def away_goals(self) -> int:
        return self.away_score


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundFacts:
    tournament_id: int
    season_id: int
    round_number: int
    persisted_member_count: int
    expected_member_count: int | None
    result_match_count: int
    finished_count: int
    postponed_count: int
    cancelled_count: int
    abandoned_count: int
    awarded_count: int
    walkover_count: int
    pending_or_active_count: int
    blocking_count: int
    invalid_count: int
    terminal_count: int
    closed: bool
    data_quality_valid: bool
    issues: tuple[RoundDataQualityIssue, ...]
    members: tuple[RoundMemberFact, ...]
    matches: tuple[Match, ...]
    result_matches: tuple[ResultMatchFact, ...]
    total_goals: int
    home_wins: int
    away_wins: int
    draws: int
    clean_sheet_wins: int
    highest_scoring_match: ResultMatchFact | None
    biggest_winning_margin: ResultMatchFact | None
    highest_scoring_draw: ResultMatchFact | None
    most_goals_by_one_team_match: ResultMatchFact | None


_TERMINAL_STATES = frozenset(
    {
        RoundMemberState.FINISHED,
        RoundMemberState.POSTPONED,
        RoundMemberState.CANCELLED,
        RoundMemberState.ABANDONED,
        RoundMemberState.AWARDED,
        RoundMemberState.WALKOVER,
    }
)

_TERMINAL_NON_RESULT_STATUSES = {
    "postponed": RoundMemberState.POSTPONED,
    "cancelled": RoundMemberState.CANCELLED,
    "abandoned": RoundMemberState.ABANDONED,
    "awarded": RoundMemberState.AWARDED,
    "walkover": RoundMemberState.WALKOVER,
}

_PENDING_OR_ACTIVE_STATUSES = frozenset(
    {"scheduled", "live", "interrupted", "suspended"}
)


def _classify_member(match: Match):
    normalized_status = normalize_public_status(match.status)
    issue_code = None

    if normalized_status == "finished":
        if match.home_score is None or match.away_score is None:
            state = RoundMemberState.INVALID
            issue_code = RoundDataQualityIssueCode.MISSING_SCORE_FOR_FINISHED
        else:
            state = RoundMemberState.FINISHED
    elif normalized_status in _TERMINAL_NON_RESULT_STATUSES:
        state = _TERMINAL_NON_RESULT_STATUSES[normalized_status]
    elif normalized_status in _PENDING_OR_ACTIVE_STATUSES:
        state = RoundMemberState.PENDING_OR_ACTIVE
    else:
        state = RoundMemberState.INVALID
        issue_code = RoundDataQualityIssueCode.UNKNOWN_STATUS

    return RoundMemberFact(match, normalized_status, state), issue_code


def _result_fact(match: Match) -> ResultMatchFact:
    goal_difference = match.home_score - match.away_score
    if goal_difference > 0:
        winner = MatchWinner.HOME
    elif goal_difference < 0:
        winner = MatchWinner.AWAY
    else:
        winner = MatchWinner.DRAW

    return ResultMatchFact(
        match=match,
        home_score=match.home_score,
        away_score=match.away_score,
        total_goals=match.home_score + match.away_score,
        goal_difference=goal_difference,
        winner=winner,
        clean_sheet=(winner != MatchWinner.DRAW and min(match.home_score, match.away_score) == 0),
    )


def _issue_sort_key(issue: RoundDataQualityIssue):
    return issue.code.value, -1 if issue.team_id is None else issue.team_id, issue.match_ids


def _structure_issues(matches: tuple[Match, ...]):
    issues = []
    team_match_ids = {}
    fixture_match_ids = {}

    for match in matches:
        if match.home_team_id == match.away_team_id:
            issues.append(
                RoundDataQualityIssue(
                    RoundDataQualityIssueCode.INVALID_TEAM_ASSIGNMENT,
                    (match.pk,),
                    match.home_team_id,
                )
            )

        for team_id in {match.home_team_id, match.away_team_id}:
            team_match_ids.setdefault(team_id, []).append(match.pk)

        fixture_key = (
            match.home_team_id,
            match.away_team_id,
            match.start_timestamp,
        )
        fixture_match_ids.setdefault(fixture_key, []).append(match.pk)

    for team_id, match_ids in team_match_ids.items():
        if len(match_ids) > 1:
            issues.append(
                RoundDataQualityIssue(
                    RoundDataQualityIssueCode.DUPLICATE_TEAM,
                    tuple(sorted(match_ids)),
                    team_id,
                )
            )

    for match_ids in fixture_match_ids.values():
        if len(match_ids) > 1:
            issues.append(
                RoundDataQualityIssue(
                    RoundDataQualityIssueCode.DUPLICATE_FIXTURE,
                    tuple(sorted(match_ids)),
                )
            )

    return issues


def _select_result(result_matches, key):
    return min(result_matches, key=key) if result_matches else None


class RoundFactsService:
    """Load and summarize one canonical round in a single bounded ORM query."""

    def load(self, *, tournament, season, round_number) -> RoundFacts:
        identity = RoundIdentity(tournament, season, round_number)
        matches = tuple(
            Match.objects.filter(
                tournament=identity.tournament,
                season=identity.season,
                round_number=identity.round_number,
            )
            .select_related(
                "home_team",
                "away_team",
                "tournament",
                "season",
            )
            .order_by("start_timestamp", "id")[: MAX_ROUND_MEMBERS + 1]
        )
        if not matches:
            raise EmptyRound("No persisted canonical members exist for this round.")
        if len(matches) > MAX_ROUND_MEMBERS:
            raise RoundMemberLimitExceeded(maximum=MAX_ROUND_MEMBERS)

        members = []
        issues = _structure_issues(matches)
        for match in matches:
            member, issue_code = _classify_member(match)
            members.append(member)
            if issue_code is not None:
                issues.append(RoundDataQualityIssue(issue_code, (match.pk,)))

        members = tuple(members)
        result_matches = tuple(
            _result_fact(member.match)
            for member in members
            if member.state == RoundMemberState.FINISHED
        )
        state_counts = {
            state: sum(member.state == state for member in members)
            for state in RoundMemberState
        }
        terminal_count = sum(
            count for state, count in state_counts.items() if state in _TERMINAL_STATES
        )
        blocking_count = len(members) - terminal_count
        winning_results = tuple(
            result for result in result_matches if result.winner != MatchWinner.DRAW
        )
        drawing_results = tuple(
            result for result in result_matches if result.winner == MatchWinner.DRAW
        )
        highest_scoring_match = _select_result(
            result_matches,
            lambda result: (
                -result.total_goals,
                result.match.start_timestamp,
                result.match.pk,
            ),
        )
        biggest_winning_margin = _select_result(
            winning_results,
            lambda result: (
                -abs(result.goal_difference),
                -result.total_goals,
                result.match.start_timestamp,
                result.match.pk,
            ),
        )
        highest_scoring_draw = _select_result(
            drawing_results,
            lambda result: (
                -result.total_goals,
                result.match.start_timestamp,
                result.match.pk,
            ),
        )
        most_goals_by_one_team_match = _select_result(
            result_matches,
            lambda result: (
                -max(result.home_score, result.away_score),
                -result.total_goals,
                result.match.start_timestamp,
                result.match.pk,
            ),
        )
        issues = tuple(sorted(issues, key=_issue_sort_key))

        return RoundFacts(
            tournament_id=identity.tournament.pk,
            season_id=identity.season.pk,
            round_number=identity.round_number,
            persisted_member_count=len(members),
            expected_member_count=None,
            result_match_count=len(result_matches),
            finished_count=state_counts[RoundMemberState.FINISHED],
            postponed_count=state_counts[RoundMemberState.POSTPONED],
            cancelled_count=state_counts[RoundMemberState.CANCELLED],
            abandoned_count=state_counts[RoundMemberState.ABANDONED],
            awarded_count=state_counts[RoundMemberState.AWARDED],
            walkover_count=state_counts[RoundMemberState.WALKOVER],
            pending_or_active_count=state_counts[RoundMemberState.PENDING_OR_ACTIVE],
            blocking_count=blocking_count,
            invalid_count=state_counts[RoundMemberState.INVALID],
            terminal_count=terminal_count,
            closed=blocking_count == 0,
            data_quality_valid=not issues,
            issues=issues,
            members=members,
            matches=matches,
            result_matches=result_matches,
            total_goals=sum(result.total_goals for result in result_matches),
            home_wins=sum(result.winner == MatchWinner.HOME for result in result_matches),
            away_wins=sum(result.winner == MatchWinner.AWAY for result in result_matches),
            draws=len(drawing_results),
            clean_sheet_wins=sum(result.clean_sheet for result in result_matches),
            highest_scoring_match=highest_scoring_match,
            biggest_winning_margin=biggest_winning_margin,
            highest_scoring_draw=highest_scoring_draw,
            most_goals_by_one_team_match=most_goals_by_one_team_match,
        )


def load_round_facts(*, tournament, season, round_number) -> RoundFacts:
    return RoundFactsService().load(
        tournament=tournament,
        season=season,
        round_number=round_number,
    )
