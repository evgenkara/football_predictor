import ast
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from content_engine.models import ContentItem, ContentRender, PublicationJob
from content_engine.opportunities.features import (
    DEFAULT_COMPETITION_PRIORITY,
    competition_priority,
    data_completeness,
    prediction_signal_features,
    time_proximity,
)
from content_engine.opportunities.models import (
    ContentOpportunity,
    OpportunityContentType,
    OpportunityFeatures,
    build_content_key_preview,
)
from content_engine.opportunities.scoring import (
    MATCH_PREVIEW_WEIGHTS,
    PREDICTION_OF_DAY_WEIGHTS,
    WeightProfile,
    score_features,
)
from content_engine.opportunities.selector import (
    rank_opportunities,
    select_content_opportunities,
)
from football.models import Match, Season, Team, Tournament
from predictions.models import (
    ApiFootballPredictionSnapshot,
    PredictionPublication,
    PredictionSnapshot,
    ProspectiveBet,
)
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


class OpportunityFeatureTests(SimpleTestCase):
    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)

    def test_time_proximity_boundaries(self):
        cases = (
            (timedelta(0), 1.0),
            (timedelta(hours=6), 1.0),
            (timedelta(hours=6, microseconds=1), 0.8),
            (timedelta(hours=12), 0.8),
            (timedelta(hours=12, microseconds=1), 0.6),
            (timedelta(hours=24), 0.6),
            (timedelta(hours=24, microseconds=1), 0.3),
        )
        for offset, expected in cases:
            with self.subTest(offset=offset):
                self.assertEqual(time_proximity(self.now + offset, self.now), expected)
        with self.assertRaises(ValueError):
            time_proximity(self.now - timedelta(seconds=1), self.now)

    def test_feature_ranges_and_immutability(self):
        features = OpportunityFeatures(
            time_proximity=0.0,
            prediction_available=1.0,
            prediction_strength=0.5,
            prediction_market_count=2,
            market_coverage=0.5,
            competition_priority=0.5,
            data_completeness=1.0,
        )
        for name in (
            "time_proximity",
            "prediction_available",
            "prediction_strength",
            "market_coverage",
            "competition_priority",
            "data_completeness",
        ):
            self.assertGreaterEqual(getattr(features, name), 0.0)
            self.assertLessEqual(getattr(features, name), 1.0)
        with self.assertRaises(FrozenInstanceError):
            features.time_proximity = 0.5
        with self.assertRaises(ValueError):
            replace(features, prediction_strength=1.01)

    def test_match_result_strength_is_largest_minus_second_largest(self):
        strength, count, coverage = prediction_signal_features(
            {"match_result": {"home": 0.6, "draw": 0.25, "away": 0.15}}
        )
        self.assertAlmostEqual(strength, 0.35)
        self.assertEqual(count, 1)
        self.assertEqual(coverage, 0.25)

    def test_missing_prediction_has_zero_signal_features(self):
        self.assertEqual(prediction_signal_features(None), (0.0, 0, 0.0))

    def test_partial_prediction_markets_are_supported(self):
        strength, count, coverage = prediction_signal_features(
            {"total_goals": {"2.5": {"over": 0.7, "under": 0.3}}}
        )
        self.assertAlmostEqual(strength, 0.4)
        self.assertEqual(count, 1)
        self.assertEqual(coverage, 0.25)

    def test_market_count_and_coverage_are_deterministic(self):
        markets = {
            "match_result": {"home": 0.5, "draw": 0.3, "away": 0.2},
            "total_goals": {
                "1.5": {"over": 0.7, "under": 0.3},
                "2.5": {"over": 0.55, "under": 0.45},
            },
            "both_teams_to_score": {"yes": 0.6, "no": 0.4},
            "team_totals": {
                "home": {"1.5": {"over": 0.4, "under": 0.6}}
            },
        }
        first = prediction_signal_features(markets)
        second = prediction_signal_features(markets)
        self.assertEqual(first, second)
        self.assertEqual(first[1], 5)
        self.assertEqual(first[2], 1.0)

    def test_competition_priority_default_and_canonical_override(self):
        self.assertEqual(competition_priority(7), DEFAULT_COMPETITION_PRIORITY)
        self.assertEqual(competition_priority(7, {7: 0.9}), 0.9)
        with self.assertRaises(ValueError):
            competition_priority(7, {"provider:7": 0.9})

    def test_data_completeness_counts_only_required_canonical_fields(self):
        complete = SimpleNamespace(
            home_team_id=1,
            away_team_id=2,
            tournament_id=3,
            start_timestamp=self.now,
            sofascore_id=None,
        )
        incomplete = SimpleNamespace(
            home_team_id=1,
            away_team_id=None,
            tournament_id=3,
            start_timestamp=self.now,
        )
        self.assertEqual(data_completeness(complete), 1.0)
        self.assertEqual(data_completeness(incomplete), 0.75)

    def test_weight_profiles_are_explicit_and_validated(self):
        self.assertAlmostEqual(sum(MATCH_PREVIEW_WEIGHTS.as_dict().values()), 1.0)
        self.assertAlmostEqual(sum(PREDICTION_OF_DAY_WEIGHTS.as_dict().values()), 1.0)
        with self.assertRaises(ValueError):
            WeightProfile(0.2, 0.2, 0.2, 0.2, 0.2, 0.2)

    def test_score_and_breakdown_stay_in_unit_interval(self):
        features = OpportunityFeatures(1.0, 1.0, 0.4, 3, 0.75, 0.5, 1.0)
        score, components = score_features(
            OpportunityContentType.PREDICTION_OF_DAY,
            features,
        )
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 1.0)
        self.assertAlmostEqual(sum(item.contribution for item in components), score)
        self.assertEqual(
            {item.feature for item in components},
            set(PREDICTION_OF_DAY_WEIGHTS.as_dict()),
        )


class OpportunityFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
        cls.home = Team.objects.create(name="Opportunity Home")
        cls.away = Team.objects.create(name="Opportunity Away")
        cls.tournament = Tournament.objects.create(name="Opportunity League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )

    def create_match(self, *, hours=6, status="scheduled", suffix=""):
        away = self.away
        if suffix:
            away = Team.objects.create(name=f"Opportunity Away {suffix}")
        return Match.objects.create(
            home_team=self.home,
            away_team=away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.now + timedelta(hours=hours),
            status=status,
        )

    def create_snapshot(self, match, *, suffix="one", publish=False, markets=None):
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"magicscore:opportunity-test:{match.pk}:{suffix}",
            model_name="opportunity_test",
            model_version="1.0",
            feature_version="opportunity-test.v1",
            calibration_version=None,
            generated_at=match.start_timestamp - timedelta(hours=3),
            data_cutoff_at=match.start_timestamp - timedelta(hours=4),
            training_cutoff_at=None,
            training_dataset_id="",
            code_revision="opportunity-test-revision",
            artifact_version="",
            artifact_hash="",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets=markets
            or {"match_result": {"home": 0.6, "draw": 0.25, "away": 0.15}},
        )
        if publish:
            publish_prediction_snapshot(snapshot)
        return snapshot

    def select(self, **overrides):
        arguments = {
            "start_at": self.now,
            "end_at": self.now + timedelta(hours=24),
            "now": self.now,
            "match_queryset": Match.objects.all(),
        }
        arguments.update(overrides)
        return select_content_opportunities(**arguments)


class OpportunityEligibilityTests(OpportunityFixtureMixin, TestCase):
    def test_scheduled_future_match_is_preview_eligible(self):
        match = self.create_match(status="notstarted")
        opportunities = self.select(
            content_types=(OpportunityContentType.MATCH_PREVIEW,)
        )
        self.assertEqual([item.match_id for item in opportunities], [match.pk])
        self.assertTrue(opportunities[0].eligible)

    def test_finished_and_cancelled_matches_are_excluded(self):
        self.create_match(status="finished", suffix="finished")
        self.create_match(status="cancelled", suffix="cancelled")
        self.assertEqual(self.select(), ())

    def test_past_kickoff_is_excluded_from_pre_match_content(self):
        self.create_match(hours=-1, status="scheduled")
        self.assertEqual(self.select(), ())

    def test_prediction_of_day_requires_published_official_snapshot(self):
        match = self.create_match()
        unpublished = self.create_snapshot(match)
        self.assertEqual(
            self.select(content_types=(OpportunityContentType.PREDICTION_OF_DAY,)),
            (),
        )
        publish_prediction_snapshot(unpublished)
        opportunities = self.select(
            content_types=(OpportunityContentType.PREDICTION_OF_DAY,)
        )
        self.assertEqual(len(opportunities), 1)
        self.assertEqual(opportunities[0].prediction_snapshot_id, unpublished.pk)

    def test_provider_prediction_does_not_qualify(self):
        match = self.create_match()
        ApiFootballPredictionSnapshot.objects.create(
            match=match,
            fixture_id="provider-fixture",
            kickoff=match.start_timestamp,
            hours_to_kickoff=24.0,
            available=True,
            home_probability=0.5,
            draw_probability=0.3,
            away_probability=0.2,
        )
        self.assertEqual(
            self.select(content_types=(OpportunityContentType.PREDICTION_OF_DAY,)),
            (),
        )

    def test_prospective_bet_does_not_qualify(self):
        match = self.create_match()
        ProspectiveBet.objects.create(
            match=match,
            kickoff=match.start_timestamp,
            target_decision_time=match.start_timestamp - timedelta(minutes=15),
            decision=ProspectiveBet.Decision.NO_ODDS,
        )
        self.assertEqual(
            self.select(content_types=(OpportunityContentType.PREDICTION_OF_DAY,)),
            (),
        )

    def test_preview_can_exist_without_prediction(self):
        match = self.create_match()
        opportunity = self.select(
            content_types=(OpportunityContentType.MATCH_PREVIEW,)
        )[0]
        self.assertEqual(opportunity.match_id, match.pk)
        self.assertEqual(opportunity.features.prediction_available, 0.0)
        self.assertIsNone(opportunity.prediction_snapshot_id)

    def test_official_prediction_features_and_reasons_are_explainable(self):
        match = self.create_match()
        snapshot = self.create_snapshot(
            match,
            publish=True,
            markets={
                "match_result": {"home": 0.6, "draw": 0.25, "away": 0.15},
                "both_teams_to_score": {"yes": 0.7, "no": 0.3},
            },
        )
        opportunity = self.select(
            content_types=(OpportunityContentType.PREDICTION_OF_DAY,),
            competition_priorities={self.tournament.pk: 0.8},
        )[0]
        self.assertEqual(opportunity.prediction_snapshot_id, snapshot.pk)
        self.assertEqual(opportunity.features.prediction_market_count, 2)
        self.assertIn("Multiple prediction signals available", opportunity.reasons)
        self.assertIn("Configured competition priority applied", opportunity.reasons)
        self.assertTrue(opportunity.score_components)

    def test_content_key_preview_uses_only_canonical_provenance(self):
        match = self.create_match()
        snapshot = self.create_snapshot(match, publish=True)
        opportunities = self.select()
        by_type = {item.content_type: item for item in opportunities}
        self.assertEqual(
            build_content_key_preview(by_type[OpportunityContentType.MATCH_PREVIEW]),
            f"match-preview:{match.pk}:20260901",
        )
        self.assertEqual(
            build_content_key_preview(by_type[OpportunityContentType.PREDICTION_OF_DAY]),
            f"prediction-of-day:{match.pk}:{snapshot.pk}",
        )

    def test_invalid_window_and_limit_are_rejected(self):
        with self.assertRaises(ValueError):
            self.select(end_at=self.now)
        with self.assertRaises(ValueError):
            self.select(limit=0)
        with self.assertRaises(ValueError):
            self.select(now=self.now.replace(tzinfo=None))


class OpportunityRankingTests(SimpleTestCase):
    kickoff = datetime(2026, 9, 1, 18, 0, tzinfo=timezone.utc)
    features = OpportunityFeatures(1.0, 0.0, 0.0, 0, 0.0, 0.5, 1.0)

    def opportunity(self, match_id, score, *, kickoff=None, content_type=None):
        return ContentOpportunity(
            match_id=match_id,
            content_type=content_type or OpportunityContentType.MATCH_PREVIEW,
            kickoff_at=kickoff or self.kickoff,
            score=score,
            rank=None,
            features=self.features,
            score_components=(),
            reasons=(),
            prediction_snapshot_id=None,
        )

    def test_higher_score_ranks_first(self):
        ranked = rank_opportunities((self.opportunity(1, 0.4), self.opportunity(2, 0.8)))
        self.assertEqual([item.match_id for item in ranked], [2, 1])
        self.assertEqual([item.rank for item in ranked], [1, 2])

    def test_ties_resolve_by_kickoff_then_canonical_match_id(self):
        ranked = rank_opportunities(
            (
                self.opportunity(3, 0.5, kickoff=self.kickoff + timedelta(hours=1)),
                self.opportunity(2, 0.5),
                self.opportunity(1, 0.5),
            )
        )
        self.assertEqual([item.match_id for item in ranked], [1, 2, 3])

    def test_top_n_duplicate_removal_and_repeatability(self):
        candidates = (
            self.opportunity(1, 0.6),
            self.opportunity(1, 0.5),
            self.opportunity(2, 0.4),
            self.opportunity(3, 0.3),
        )
        first = rank_opportunities(candidates, limit=2)
        second = rank_opportunities(candidates, limit=2)
        self.assertEqual(first, second)
        self.assertEqual([(item.match_id, item.score) for item in first], [(1, 0.6), (2, 0.4)])
        with self.assertRaises(ValueError):
            rank_opportunities(candidates, limit=-1)


class OpportunityReadOnlyAndQueryTests(OpportunityFixtureMixin, TestCase):
    def test_selection_does_not_modify_domain_or_content_rows(self):
        match = self.create_match()
        snapshot = self.create_snapshot(match, publish=True)
        before_match = Match.objects.values().get(pk=match.pk)
        before_snapshot = PredictionSnapshot.objects.values().get(pk=snapshot.pk)
        before_counts = (
            ContentItem.objects.count(),
            ContentRender.objects.count(),
            PublicationJob.objects.count(),
            Match.objects.count(),
            PredictionSnapshot.objects.count(),
            PredictionPublication.objects.count(),
        )

        opportunities = self.select()

        self.assertEqual(len(opportunities), 2)
        self.assertEqual(
            before_counts,
            (
                ContentItem.objects.count(),
                ContentRender.objects.count(),
                PublicationJob.objects.count(),
                Match.objects.count(),
                PredictionSnapshot.objects.count(),
                PredictionPublication.objects.count(),
            ),
        )
        self.assertEqual(before_match, Match.objects.values().get(pk=match.pk))
        self.assertEqual(
            before_snapshot,
            PredictionSnapshot.objects.values().get(pk=snapshot.pk),
        )

    def test_bulk_official_selection_has_bounded_query_count(self):
        for index in range(12):
            match = self.create_match(hours=index + 1, suffix=str(index))
            self.create_snapshot(match, suffix=str(index), publish=True)

        with CaptureQueriesContext(connection) as queries:
            opportunities = self.select()

        self.assertEqual(len(opportunities), 24)
        self.assertLessEqual(len(queries), 2)


class OpportunityStructuralBoundaryTests(SimpleTestCase):
    def test_modules_import_no_execution_or_external_client_boundaries(self):
        package = Path(__file__).resolve().parents[2] / "content_engine" / "opportunities"
        forbidden_prefixes = (
            "data_collector",
            "football.services.poisson",
            "football.services.elo",
            "football.services.dixon_coles",
            "content_engine.services.renders",
            "openai",
            "telegram",
        )
        for path in package.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.append(node.module)
            with self.subTest(path=path.name):
                self.assertFalse(
                    any(
                        module.startswith(prefix)
                        for module in imported
                        for prefix in forbidden_prefixes
                    ),
                    imported,
                )
