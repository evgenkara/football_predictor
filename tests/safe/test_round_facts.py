"""Safe deterministic coverage for FC-007B.3C round facts."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from football.models import Match, Season, Team, Tournament
from football.services.round_facts import (
    MAX_ROUND_MEMBERS,
    EmptyRound,
    InvalidRoundIdentity,
    MatchWinner,
    RoundDataQualityIssueCode,
    RoundFactsService,
    RoundMemberLimitExceeded,
    RoundMemberState,
)


KICKOFF = datetime(2026, 8, 15, 14, 0, tzinfo=timezone.utc)


class RoundFactsFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(name="Test League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.other_tournament = Tournament.objects.create(name="Other League")
        cls.other_season = Season.objects.create(
            tournament=cls.other_tournament,
            name="2026/27",
        )

    def setUp(self):
        super().setUp()
        self.service = RoundFactsService()
        self.team_counter = 0
        self.match_counter = 0

    def team(self, name=None):
        self.team_counter += 1
        return Team.objects.create(name=name or f"Team {self.team_counter}")

    def match(
        self,
        *,
        status="finished",
        home_score=1,
        away_score=0,
        kickoff=None,
        home_team=None,
        away_team=None,
        tournament=None,
        season=None,
        round_number=7,
    ):
        self.match_counter += 1
        return Match.objects.create(
            home_team=home_team or self.team(),
            away_team=away_team or self.team(),
            tournament=tournament or self.tournament,
            season=season or self.season,
            start_timestamp=kickoff or KICKOFF + timedelta(hours=self.match_counter),
            status=status,
            home_score=home_score,
            away_score=away_score,
            round_number=round_number,
        )

    def facts(self, **overrides):
        values = {
            "tournament": self.tournament,
            "season": self.season,
            "round_number": 7,
        }
        values.update(overrides)
        return self.service.load(**values)


class RoundFactsIdentityAndQueryTests(RoundFactsFixtureMixin, TestCase):
    def test_normal_complete_round_has_canonical_identity_and_member_count(self):
        matches = [self.match(home_score=index + 1) for index in range(3)]

        facts = self.facts()

        self.assertEqual(facts.tournament_id, self.tournament.pk)
        self.assertEqual(facts.season_id, self.season.pk)
        self.assertEqual(facts.round_number, 7)
        self.assertEqual(facts.persisted_member_count, 3)
        self.assertIsNone(facts.expected_member_count)
        self.assertEqual(facts.result_match_count, 3)
        self.assertEqual(tuple(facts.matches), tuple(matches))
        self.assertTrue(facts.closed)

    def test_members_are_ordered_by_kickoff_then_canonical_id(self):
        later = self.match(kickoff=KICKOFF + timedelta(hours=2))
        first_at_same_time = self.match(kickoff=KICKOFF)
        second_at_same_time = self.match(kickoff=KICKOFF)

        facts = self.facts()

        self.assertEqual(
            [match.pk for match in facts.matches],
            [first_at_same_time.pk, second_at_same_time.pk, later.pk],
        )
        self.assertEqual(
            [result.match_id for result in facts.result_matches],
            [first_at_same_time.pk, second_at_same_time.pk, later.pk],
        )

    def test_query_is_scoped_by_tournament_season_and_round(self):
        expected = self.match()
        self.match(round_number=8)
        self.match(
            tournament=self.other_tournament,
            season=self.other_season,
        )

        facts = self.facts()

        self.assertEqual(facts.persisted_member_count, 1)
        self.assertEqual(facts.matches, (expected,))

    def test_result_scores_and_immutable_value_objects_are_exposed(self):
        match = self.match(home_score=4, away_score=2)

        facts = self.facts()
        result = facts.result_matches[0]

        self.assertEqual(result.match, match)
        self.assertEqual(result.home_score, 4)
        self.assertEqual(result.away_score, 2)
        self.assertEqual(result.home_goals, 4)
        self.assertEqual(result.away_goals, 2)
        self.assertEqual(result.total_goals, 6)
        self.assertEqual(result.goal_difference, 2)
        self.assertEqual(result.winner, MatchWinner.HOME)
        with self.assertRaises(FrozenInstanceError):
            facts.closed = False

    def test_invalid_round_numbers_are_rejected_before_query(self):
        for value in (None, 0, -1, True, "7"):
            with self.subTest(value=value), self.assertNumQueries(0):
                with self.assertRaises(InvalidRoundIdentity):
                    self.facts(round_number=value)

    def test_unsaved_tournament_and_season_are_rejected(self):
        with self.assertNumQueries(0), self.assertRaises(InvalidRoundIdentity):
            self.facts(tournament=Tournament(name="Unsaved"))
        with self.assertNumQueries(0), self.assertRaises(InvalidRoundIdentity):
            self.facts(
                season=Season(tournament=self.tournament, name="Unsaved")
            )

    def test_mismatched_tournament_and_season_are_rejected(self):
        with self.assertNumQueries(0), self.assertRaises(InvalidRoundIdentity):
            self.facts(season=self.other_season)

    def test_empty_round_is_a_controlled_failure_not_closed(self):
        with self.assertRaises(EmptyRound):
            self.facts()

    def test_base_service_uses_one_bounded_eager_loading_query(self):
        self.match(status="scheduled", home_score=None, away_score=None)
        self.match(status="finished", home_score=2, away_score=1)

        with CaptureQueriesContext(connection) as queries:
            facts = self.facts()
            related_names = tuple(
                (
                    match.home_team.name,
                    match.away_team.name,
                    match.tournament.name,
                    match.season.name,
                )
                for match in facts.matches
            )

        self.assertEqual(len(queries), 1)
        self.assertEqual(len(related_names), 2)
        sql = queries[0]["sql"].upper()
        self.assertIn("LIMIT 41", sql)
        self.assertNotIn("STATUS", sql.split("WHERE", 1)[1])


class RoundFactsClosureTests(RoundFactsFixtureMixin, TestCase):
    def test_all_finished_is_closed(self):
        self.match(home_score=2, away_score=1)
        self.match(home_score=0, away_score=0)

        facts = self.facts()

        self.assertTrue(facts.closed)
        self.assertEqual(facts.finished_count, 2)
        self.assertEqual(facts.terminal_count, 2)
        self.assertEqual(facts.blocking_count, 0)

    def test_finished_and_postponed_is_closed(self):
        self.match()
        self.match(status="PST", home_score=None, away_score=None)

        facts = self.facts()

        self.assertTrue(facts.closed)
        self.assertEqual(facts.postponed_count, 1)

    def test_scheduled_member_blocks_closure(self):
        self.match(status="scheduled", home_score=None, away_score=None)

        facts = self.facts()

        self.assertFalse(facts.closed)
        self.assertEqual(facts.pending_or_active_count, 1)
        self.assertEqual(facts.blocking_count, 1)
        self.assertEqual(facts.members[0].state, RoundMemberState.PENDING_OR_ACTIVE)

    def test_live_member_blocks_closure(self):
        self.match(status="1H", home_score=1, away_score=0)

        facts = self.facts()

        self.assertFalse(facts.closed)
        self.assertEqual(facts.pending_or_active_count, 1)
        self.assertEqual(facts.result_match_count, 0)

    def test_interrupted_and_suspended_members_block_closure(self):
        self.match(status="INT", home_score=1, away_score=1)
        self.match(status="SUSP", home_score=0, away_score=0)

        facts = self.facts()

        self.assertFalse(facts.closed)
        self.assertEqual(facts.pending_or_active_count, 2)
        self.assertEqual(facts.blocking_count, 2)

    def test_finished_without_score_is_invalid_and_blocks_closure(self):
        match = self.match(status="FT", home_score=1, away_score=None)

        facts = self.facts()

        self.assertFalse(facts.closed)
        self.assertEqual(facts.finished_count, 0)
        self.assertEqual(facts.invalid_count, 1)
        self.assertEqual(facts.blocking_count, 1)
        self.assertEqual(facts.members[0].state, RoundMemberState.INVALID)
        self.assertEqual(len(facts.issues), 1)
        self.assertEqual(
            facts.issues[0].code,
            RoundDataQualityIssueCode.MISSING_SCORE_FOR_FINISHED,
        )
        self.assertEqual(facts.issues[0].match_ids, (match.pk,))

    def test_unknown_status_is_invalid_and_blocks_closure(self):
        match = self.match(status="mystery", home_score=1, away_score=0)

        facts = self.facts()

        self.assertFalse(facts.closed)
        self.assertEqual(facts.invalid_count, 1)
        self.assertEqual(facts.result_match_count, 0)
        self.assertEqual(facts.members[0].normalized_status, "unknown")
        self.assertEqual(facts.issues[0].code, RoundDataQualityIssueCode.UNKNOWN_STATUS)
        self.assertEqual(facts.issues[0].match_ids, (match.pk,))

    def test_all_terminal_non_result_statuses_close_without_fabricated_results(self):
        statuses = ("postponed", "cancelled", "abandoned", "awarded", "walkover")
        for status in statuses:
            self.match(status=status, home_score=3, away_score=0)

        facts = self.facts()

        self.assertTrue(facts.closed)
        self.assertEqual(facts.terminal_count, 5)
        self.assertEqual(facts.result_match_count, 0)
        self.assertEqual(facts.total_goals, 0)
        self.assertEqual(facts.postponed_count, 1)
        self.assertEqual(facts.cancelled_count, 1)
        self.assertEqual(facts.abandoned_count, 1)
        self.assertEqual(facts.awarded_count, 1)
        self.assertEqual(facts.walkover_count, 1)


class RoundFactsAggregateTests(RoundFactsFixtureMixin, TestCase):
    def test_aggregate_facts_use_only_valid_finished_results(self):
        home_win = self.match(home_score=3, away_score=0)
        away_win = self.match(home_score=1, away_score=2)
        draw = self.match(home_score=2, away_score=2)
        away_clean_sheet = self.match(home_score=0, away_score=1)
        self.match(status="postponed", home_score=None, away_score=None)

        facts = self.facts()

        self.assertEqual(facts.total_goals, 11)
        self.assertEqual(facts.home_wins, 1)
        self.assertEqual(facts.away_wins, 2)
        self.assertEqual(facts.draws, 1)
        self.assertEqual(facts.clean_sheet_wins, 2)
        self.assertTrue(facts.result_matches[0].clean_sheet)
        self.assertEqual(facts.result_matches[0].winner, MatchWinner.HOME)
        self.assertEqual(facts.result_matches[1].winner, MatchWinner.AWAY)
        self.assertFalse(
            next(result for result in facts.result_matches if result.match == draw).clean_sheet
        )
        self.assertEqual(
            next(result for result in facts.result_matches if result.match == draw).winner,
            MatchWinner.DRAW,
        )
        self.assertEqual(facts.highest_scoring_match.match, draw)
        self.assertEqual(facts.biggest_winning_margin.match, home_win)
        self.assertEqual(facts.highest_scoring_draw.match, draw)
        self.assertEqual(facts.most_goals_by_one_team_match.match, home_win)
        self.assertIn(away_win, facts.matches)
        self.assertIn(away_clean_sheet, facts.matches)

    def test_biggest_winning_margin_is_none_when_all_results_are_draws(self):
        self.match(home_score=0, away_score=0)
        self.match(home_score=3, away_score=3)

        facts = self.facts()

        self.assertIsNone(facts.biggest_winning_margin)
        self.assertEqual(facts.highest_scoring_draw.total_goals, 6)

    def test_empty_result_set_has_zero_aggregates_and_null_ranked_facts(self):
        self.match(status="cancelled", home_score=None, away_score=None)

        facts = self.facts()

        self.assertEqual(facts.total_goals, 0)
        self.assertEqual(facts.home_wins, 0)
        self.assertEqual(facts.away_wins, 0)
        self.assertEqual(facts.draws, 0)
        self.assertEqual(facts.clean_sheet_wins, 0)
        self.assertIsNone(facts.highest_scoring_match)
        self.assertIsNone(facts.biggest_winning_margin)
        self.assertIsNone(facts.highest_scoring_draw)
        self.assertIsNone(facts.most_goals_by_one_team_match)

    def test_highest_scoring_ties_use_kickoff_then_id(self):
        self.match(home_score=4, away_score=1, kickoff=KICKOFF + timedelta(hours=1))
        expected = self.match(home_score=3, away_score=2, kickoff=KICKOFF)
        self.match(home_score=2, away_score=3, kickoff=KICKOFF)

        self.assertEqual(self.facts().highest_scoring_match.match, expected)

    def test_biggest_margin_ties_use_total_goals_then_kickoff_then_id(self):
        self.match(home_score=3, away_score=0, kickoff=KICKOFF - timedelta(hours=1))
        self.match(home_score=5, away_score=2, kickoff=KICKOFF + timedelta(hours=1))
        expected = self.match(home_score=2, away_score=5, kickoff=KICKOFF)
        self.match(home_score=5, away_score=2, kickoff=KICKOFF)

        self.assertEqual(self.facts().biggest_winning_margin.match, expected)

    def test_highest_scoring_draw_ties_use_kickoff_then_id(self):
        self.match(home_score=3, away_score=3, kickoff=KICKOFF + timedelta(hours=1))
        expected = self.match(home_score=3, away_score=3, kickoff=KICKOFF)
        self.match(home_score=3, away_score=3, kickoff=KICKOFF)

        self.assertEqual(self.facts().highest_scoring_draw.match, expected)

    def test_team_goal_maximum_ties_use_total_goals_then_kickoff_then_id(self):
        self.match(home_score=4, away_score=0, kickoff=KICKOFF - timedelta(hours=1))
        self.match(home_score=4, away_score=2, kickoff=KICKOFF + timedelta(hours=1))
        expected = self.match(home_score=3, away_score=4, kickoff=KICKOFF)
        self.match(home_score=4, away_score=3, kickoff=KICKOFF)

        self.assertEqual(self.facts().most_goals_by_one_team_match.match, expected)

    def test_postponed_member_is_terminal_counted_and_excluded_from_results(self):
        finished = self.match(home_score=2, away_score=1)
        postponed = self.match(
            status="PST",
            home_score=None,
            away_score=None,
        )

        facts = self.facts()

        self.assertEqual(facts.persisted_member_count, 2)
        self.assertEqual(facts.postponed_count, 1)
        self.assertTrue(facts.closed)
        self.assertEqual(facts.result_match_count, 1)
        self.assertEqual(facts.result_matches[0].match, finished)
        self.assertNotEqual(facts.result_matches[0].match, postponed)
        self.assertEqual(facts.total_goals, 3)


class RoundFactsDataQualityTests(RoundFactsFixtureMixin, TestCase):
    def test_duplicate_team_appearance_is_reported_without_discarding_matches(self):
        repeated_team = self.team("Repeated")
        first = self.match(home_team=repeated_team)
        second = self.match(away_team=repeated_team)

        facts = self.facts()

        self.assertEqual(facts.persisted_member_count, 2)
        self.assertEqual(facts.result_match_count, 2)
        self.assertFalse(facts.data_quality_valid)
        issue = next(
            issue
            for issue in facts.issues
            if issue.code == RoundDataQualityIssueCode.DUPLICATE_TEAM
        )
        self.assertEqual(issue.team_id, repeated_team.pk)
        self.assertEqual(issue.match_ids, tuple(sorted((first.pk, second.pk))))

    def test_exact_duplicate_fixture_identity_is_reported_without_deduplication(self):
        home = self.team("Home")
        away = self.team("Away")
        first = self.match(home_team=home, away_team=away, kickoff=KICKOFF)
        second = self.match(home_team=home, away_team=away, kickoff=KICKOFF)

        facts = self.facts()

        issue = next(
            issue
            for issue in facts.issues
            if issue.code == RoundDataQualityIssueCode.DUPLICATE_FIXTURE
        )
        self.assertEqual(issue.match_ids, tuple(sorted((first.pk, second.pk))))
        self.assertEqual(facts.persisted_member_count, 2)
        self.assertEqual(facts.result_match_count, 2)

    def test_same_team_on_both_sides_is_an_invalid_assignment_issue(self):
        team = self.team("Impossible FC")
        match = self.match(home_team=team, away_team=team)

        facts = self.facts()

        issue = next(
            issue
            for issue in facts.issues
            if issue.code == RoundDataQualityIssueCode.INVALID_TEAM_ASSIGNMENT
        )
        self.assertEqual(issue.team_id, team.pk)
        self.assertEqual(issue.match_ids, (match.pk,))
        self.assertFalse(facts.data_quality_valid)

    def test_more_than_maximum_members_is_a_controlled_failure(self):
        for _ in range(MAX_ROUND_MEMBERS + 1):
            self.match()

        with self.assertRaises(RoundMemberLimitExceeded) as raised:
            self.facts()

        self.assertEqual(raised.exception.maximum, MAX_ROUND_MEMBERS)
