import ast
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from content_engine.generation import (
    ContentProvenanceConflict,
    GenerationDisposition,
    InvalidGenerationInput,
    InvalidOpportunityProvenance,
    StaleOpportunity,
    UnavailablePrediction,
    UnsupportedContentType,
    generate_content_from_opportunity,
)
from content_engine.generation.generator import (
    GENERATOR_VERSION,
    MAX_SCRIPT_LENGTH,
    MIN_SCRIPT_LENGTH,
    prediction_signal_candidates,
    rank_prediction_signals,
)
from content_engine.generation.templates import DEFAULT_CTA_TEXT
from content_engine.models import (
    CONTENT_PAYLOAD_VERSION,
    ContentItem,
    ContentRender,
    PublicationJob,
)
from content_engine.opportunities.models import (
    ContentOpportunity,
    OpportunityContentType,
    OpportunityFeatures,
    build_content_key_preview,
)
from content_engine.opportunities.selector import select_content_opportunities
from football.models import Match, RawMatchData, Season, Team, Tournament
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


class GenerationFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
        cls.home = Team.objects.create(name="Arsenal")
        cls.away = Team.objects.create(name="Chelsea")
        cls.other = Team.objects.create(name="Fulham")
        cls.tournament = Tournament.objects.create(
            name="Premier League",
            country_code="GB",
        )
        cls.season = Season.objects.create(tournament=cls.tournament, name="2026/27")

    def create_match(self, *, away=None, hours=6, status="scheduled"):
        return Match.objects.create(
            home_team=self.home,
            away_team=away or self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.now + timedelta(hours=hours),
            status=status,
        )

    def create_snapshot(self, match, *, suffix="one", markets=None, publish=True):
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"magicscore:generation:{match.pk}:{suffix}",
            model_name="generation_test",
            model_version="1.0",
            feature_version="generation.v1",
            calibration_version=None,
            generated_at=match.start_timestamp - timedelta(hours=2),
            data_cutoff_at=match.start_timestamp - timedelta(hours=3),
            training_cutoff_at=None,
            training_dataset_id="",
            code_revision="generation-test-revision",
            artifact_version="",
            artifact_hash="",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets=markets
            or {
                "match_result": {"home": 0.63, "draw": 0.22, "away": 0.15},
                "both_teams_to_score": {"yes": 0.57, "no": 0.43},
                "total_goals": {"2.5": {"over": 0.59, "under": 0.41}},
            },
        )
        if publish:
            publish_prediction_snapshot(snapshot)
        return snapshot

    def opportunity(self, match, content_type):
        return select_content_opportunities(
            start_at=self.now,
            end_at=self.now + timedelta(hours=24),
            now=self.now,
            match_queryset=Match.objects.filter(pk=match.pk),
            content_types=(content_type,),
        )[0]


class PredictionSignalSelectionTests(GenerationFixtureMixin, TestCase):
    def candidates(self, markets):
        match = self.create_match()
        snapshot = SimpleNamespace(
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets=markets,
        )
        return prediction_signal_candidates(match, snapshot)

    def test_strongest_distinct_signal_is_primary_deterministically(self):
        candidates = self.candidates(
            {
                "match_result": {"home": 0.60, "draw": 0.25, "away": 0.15},
                "both_teams_to_score": {"yes": 0.75, "no": 0.25},
            }
        )
        first = rank_prediction_signals(candidates)
        second = rank_prediction_signals(candidates)
        self.assertEqual(first, second)
        self.assertEqual(first[0].market, "both_teams_to_score")
        self.assertEqual(first[0].label, "Both teams to score — Yes")

    def test_partial_markets_and_missing_namespaces_work(self):
        signals = rank_prediction_signals(
            self.candidates({"total_goals": {"2.5": {"over": 0.68, "under": 0.32}}})
        )
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].label, "Over 2.5 goals")

    def test_one_signal_per_group_does_not_invent_complement(self):
        signals = self.candidates(
            {"both_teams_to_score": {"yes": 0.62, "no": 0.38}}
        )
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].probability, 0.62)
        self.assertFalse(hasattr(signals[0], "counterpart_probability"))

    def test_supporting_signals_prefer_market_diversity(self):
        ranked = rank_prediction_signals(
            self.candidates(
                {
                    "match_result": {"home": 0.65, "draw": 0.20, "away": 0.15},
                    "both_teams_to_score": {"yes": 0.60, "no": 0.40},
                    "total_goals": {
                        "1.5": {"over": 0.90, "under": 0.10},
                        "2.5": {"over": 0.80, "under": 0.20},
                    },
                }
            )
        )
        self.assertEqual(ranked[0].label, "Over 1.5 goals")
        self.assertEqual(
            [signal.market for signal in ranked],
            ["total_goals", "match_result", "both_teams_to_score"],
        )

    def test_signal_labels_use_actual_team_names(self):
        signals = self.candidates(
            {
                "match_result": {"home": 0.7, "draw": 0.2, "away": 0.1},
                "team_totals": {
                    "away": {"1.5": {"over": 0.3, "under": 0.7}}
                },
            }
        )
        self.assertEqual(signals[0].label, "Arsenal win")
        self.assertEqual(signals[1].label, "Chelsea under 1.5 goals")


class StructuredContentGenerationTests(GenerationFixtureMixin, TestCase):
    def test_match_preview_without_prediction_is_deterministic_and_ready(self):
        match = self.create_match()
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)

        first = generate_content_from_opportunity(opportunity, now=self.now)
        second = generate_content_from_opportunity(opportunity, now=self.now)

        self.assertEqual(first.disposition, GenerationDisposition.CREATED)
        self.assertEqual(second.disposition, GenerationDisposition.EXISTING)
        self.assertEqual(first.content_item.pk, second.content_item.pk)
        self.assertEqual(ContentItem.objects.count(), 1)
        item = first.content_item
        self.assertEqual(item.status, ContentItem.Status.READY)
        self.assertEqual(item.title, "Arsenal vs Chelsea — Match Preview")
        self.assertEqual(item.hook, "Arsenal face Chelsea in Premier League.")
        self.assertNotIn("prediction", item.structured_payload)

    def test_prediction_of_day_payload_and_text_are_deterministic(self):
        match = self.create_match()
        snapshot = self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)

        item = generate_content_from_opportunity(opportunity, now=self.now).content_item
        payload = item.structured_payload

        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["version"], CONTENT_PAYLOAD_VERSION)
        self.assertEqual(payload["generator"]["version"], GENERATOR_VERSION)
        self.assertEqual(payload["match"]["id"], match.pk)
        self.assertEqual(payload["prediction"]["snapshot_id"], snapshot.pk)
        self.assertEqual(item.prediction_snapshot_id, snapshot.pk)
        self.assertEqual(item.payload_version, CONTENT_PAYLOAD_VERSION)
        self.assertEqual(item.title, "Arsenal vs Chelsea — Magicscore Prediction")
        self.assertIn("Arsenal win", item.hook)
        self.assertIn("63%", item.script_text)
        self.assertEqual(payload["cta"]["text"], DEFAULT_CTA_TEXT)

    def test_match_preview_with_prediction_pins_and_uses_exact_snapshot(self):
        match = self.create_match()
        snapshot = self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)
        item = generate_content_from_opportunity(opportunity, now=self.now).content_item
        self.assertEqual(item.prediction_snapshot_id, snapshot.pk)
        self.assertEqual(
            item.structured_payload["prediction"]["snapshot_id"],
            snapshot.pk,
        )
        self.assertIn("model probability", item.script_text)

    def test_payload_has_only_canonical_match_identity(self):
        match = self.create_match()
        match.sofascore_id = 987654
        match.save()
        snapshot = self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        payload = generate_content_from_opportunity(
            opportunity,
            now=self.now,
        ).content_item.structured_payload
        serialized = json.dumps(payload).lower()
        self.assertNotIn("sofascore", serialized)
        self.assertNotIn("provider", serialized)
        self.assertNotIn("fixture_id", serialized)
        self.assertNotIn("987654", serialized)
        self.assertIn(str(snapshot.pk), serialized)

    def test_probability_is_unmodified_in_payload_and_consistently_formatted(self):
        match = self.create_match()
        self.create_snapshot(
            match,
            markets={"both_teams_to_score": {"yes": 0.625, "no": 0.375}},
        )
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        item = generate_content_from_opportunity(opportunity, now=self.now).content_item
        signal = item.structured_payload["prediction"]["signals"][0]
        self.assertEqual(signal["probability"], 0.625)
        self.assertIn("63%", item.script_text)
        self.assertNotIn("confidence", json.dumps(item.structured_payload).lower())

    def test_script_has_bounds_sections_primary_and_cta(self):
        match = self.create_match()
        self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        item = generate_content_from_opportunity(opportunity, now=self.now).content_item
        self.assertGreaterEqual(len(item.script_text), MIN_SCRIPT_LENGTH)
        self.assertLessEqual(len(item.script_text), MAX_SCRIPT_LENGTH)
        kinds = [
            section["kind"]
            for section in item.structured_payload["narrative"]["sections"]
        ]
        self.assertIn("primary_signal", kinds)
        self.assertIn("supporting_signals", kinds)
        self.assertTrue(item.script_text.endswith(DEFAULT_CTA_TEXT))

    def test_language_safety_has_no_certainty_or_betting_phrases(self):
        forbidden = (
            "guaranteed",
            "sure bet",
            "lock",
            "certain win",
            "risk-free",
            "100% winner",
            "bet now",
            "place a bet",
            "stake",
            "odds",
            "bookmaker",
        )
        for content_type in (
            OpportunityContentType.MATCH_PREVIEW,
            OpportunityContentType.PREDICTION_OF_DAY,
        ):
            with self.subTest(content_type=content_type):
                away = self.other if content_type.value.endswith("day") else None
                match = self.create_match(away=away)
                if content_type == OpportunityContentType.PREDICTION_OF_DAY:
                    self.create_snapshot(match)
                opportunity = self.opportunity(match, content_type)
                text = generate_content_from_opportunity(
                    opportunity,
                    now=self.now,
                ).content_item.script_text.lower()
                self.assertFalse(any(phrase in text for phrase in forbidden), text)

    def test_generation_creates_no_render_or_publication(self):
        match = self.create_match()
        self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        before = (ContentRender.objects.count(), PublicationJob.objects.count())
        generate_content_from_opportunity(opportunity, now=self.now)
        self.assertEqual(before, (ContentRender.objects.count(), PublicationJob.objects.count()))

    def test_generation_modifies_no_provider_collector_or_prediction_rows(self):
        match = self.create_match()
        snapshot = self.create_snapshot(match)
        ApiFootballPredictionSnapshot.objects.create(
            match=match,
            fixture_id="provider-fixture",
            kickoff=match.start_timestamp,
            hours_to_kickoff=24,
            available=True,
        )
        ProspectiveBet.objects.create(
            match=match,
            kickoff=match.start_timestamp,
            target_decision_time=match.start_timestamp - timedelta(minutes=15),
            decision=ProspectiveBet.Decision.NO_ODDS,
        )
        before = (
            PredictionSnapshot.objects.count(),
            PredictionPublication.objects.count(),
            ApiFootballPredictionSnapshot.objects.count(),
            ProspectiveBet.objects.count(),
            RawMatchData.objects.count(),
        )
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        generate_content_from_opportunity(opportunity, now=self.now)
        self.assertEqual(
            before,
            (
                PredictionSnapshot.objects.count(),
                PredictionPublication.objects.count(),
                ApiFootballPredictionSnapshot.objects.count(),
                ProspectiveBet.objects.count(),
                RawMatchData.objects.count(),
            ),
        )
        self.assertEqual(ContentItem.objects.get().prediction_snapshot_id, snapshot.pk)


class OpportunityRevalidationTests(GenerationFixtureMixin, TestCase):
    def test_changed_official_publication_is_stale(self):
        match = self.create_match()
        first = self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        replacement = self.create_snapshot(match, suffix="replacement", publish=True)
        self.assertNotEqual(first.pk, replacement.pk)
        with self.assertRaises(StaleOpportunity):
            generate_content_from_opportunity(opportunity, now=self.now)
        self.assertFalse(ContentItem.objects.exists())

    def test_unpublished_snapshot_cannot_generate_prediction_of_day(self):
        match = self.create_match()
        self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        PredictionPublication.objects.filter(match=match).delete()
        with self.assertRaises(UnavailablePrediction):
            generate_content_from_opportunity(opportunity, now=self.now)

    def test_invalid_pre_kickoff_cutoff_is_rejected_without_generation(self):
        match = self.create_match()
        snapshot = self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        PredictionSnapshot.objects.filter(pk=snapshot.pk).update(
            data_cutoff_at=match.start_timestamp,
            generated_at=match.start_timestamp,
        )
        with self.assertRaises(UnavailablePrediction):
            generate_content_from_opportunity(opportunity, now=self.now)
        self.assertFalse(ContentItem.objects.exists())

    def test_snapshot_must_belong_to_opportunity_match(self):
        first_match = self.create_match()
        other_match = self.create_match(away=self.other, hours=7)
        other_snapshot = self.create_snapshot(other_match)
        opportunity = self.opportunity(first_match, OpportunityContentType.MATCH_PREVIEW)
        opportunity = replace(opportunity, prediction_snapshot_id=other_snapshot.pk)
        with self.assertRaises(InvalidOpportunityProvenance):
            generate_content_from_opportunity(opportunity, now=self.now)

    def test_status_kickoff_and_clock_are_revalidated(self):
        match = self.create_match()
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)
        match.status = "finished"
        match.save()
        with self.assertRaises(StaleOpportunity):
            generate_content_from_opportunity(opportunity, now=self.now)

        match.status = "scheduled"
        match.start_timestamp += timedelta(hours=1)
        match.save()
        with self.assertRaises(StaleOpportunity):
            generate_content_from_opportunity(opportunity, now=self.now)
        with self.assertRaises(InvalidGenerationInput):
            generate_content_from_opportunity(opportunity, now=self.now.replace(tzinfo=None))

    def test_unsupported_content_type_is_controlled(self):
        match = self.create_match()
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)
        object.__setattr__(opportunity, "content_type", "post_match_recap")
        with self.assertRaises(UnsupportedContentType):
            generate_content_from_opportunity(opportunity, now=self.now)

    def test_provider_prediction_cannot_substitute_and_no_inference_occurs(self):
        match = self.create_match()
        provider = ApiFootballPredictionSnapshot.objects.create(
            match=match,
            fixture_id="provider-only",
            kickoff=match.start_timestamp,
            hours_to_kickoff=24,
            available=True,
        )
        features = OpportunityFeatures(1.0, 1.0, 1.0, 1, 0.25, 0.5, 1.0)
        opportunity = ContentOpportunity(
            match_id=match.pk,
            content_type=OpportunityContentType.PREDICTION_OF_DAY,
            kickoff_at=match.start_timestamp,
            score=1.0,
            rank=1,
            features=features,
            score_components=(),
            reasons=(),
            prediction_snapshot_id=provider.pk + 10000,
        )
        with patch("predictions.services.snapshots.create_prediction_snapshot") as inference:
            with self.assertRaises(UnavailablePrediction):
                generate_content_from_opportunity(opportunity, now=self.now)
        inference.assert_not_called()


class GenerationIdempotencyConflictTests(GenerationFixtureMixin, TestCase):
    def test_same_opportunity_creates_exactly_one_item(self):
        match = self.create_match()
        self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        results = [
            generate_content_from_opportunity(opportunity, now=self.now),
            generate_content_from_opportunity(opportunity, now=self.now),
        ]
        self.assertEqual(ContentItem.objects.count(), 1)
        self.assertEqual(results[0].content_item.pk, results[1].content_item.pk)
        self.assertEqual(
            [result.disposition for result in results],
            [GenerationDisposition.CREATED, GenerationDisposition.EXISTING],
        )

    def test_same_key_with_incompatible_snapshot_is_conflict(self):
        match = self.create_match()
        expected_snapshot = self.create_snapshot(match)
        opportunity = self.opportunity(match, OpportunityContentType.PREDICTION_OF_DAY)
        other_snapshot = self.create_snapshot(match, suffix="other", publish=False)
        ContentItem.objects.create(
            content_key=build_content_key_preview(opportunity),
            content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            primary_match=match,
            prediction_snapshot=other_snapshot,
        )
        self.assertNotEqual(expected_snapshot.pk, other_snapshot.pk)
        with self.assertRaises(ContentProvenanceConflict):
            generate_content_from_opportunity(opportunity, now=self.now)

    def test_same_key_with_incompatible_match_is_conflict(self):
        match = self.create_match()
        other_match = self.create_match(away=self.other, hours=7)
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)
        ContentItem.objects.create(
            content_key=build_content_key_preview(opportunity),
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
            primary_match=other_match,
        )
        with self.assertRaises(ContentProvenanceConflict):
            generate_content_from_opportunity(opportunity, now=self.now)

    def test_same_key_with_incompatible_payload_version_is_conflict(self):
        match = self.create_match()
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)
        ContentItem.objects.create(
            content_key=build_content_key_preview(opportunity),
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
            primary_match=match,
            payload_version="content.legacy",
        )
        with self.assertRaises(ContentProvenanceConflict):
            generate_content_from_opportunity(opportunity, now=self.now)

    def test_same_key_with_incompatible_content_type_is_conflict(self):
        match = self.create_match()
        opportunity = self.opportunity(match, OpportunityContentType.MATCH_PREVIEW)
        ContentItem.objects.create(
            content_key=build_content_key_preview(opportunity),
            content_type=ContentItem.ContentType.DATA_STORY,
            primary_match=match,
        )
        with self.assertRaises(ContentProvenanceConflict):
            generate_content_from_opportunity(opportunity, now=self.now)


class GenerationStructuralBoundaryTests(SimpleTestCase):
    def test_generation_imports_no_external_or_execution_boundaries(self):
        package = Path(__file__).resolve().parents[2] / "content_engine" / "generation"
        forbidden_prefixes = (
            "data_collector",
            "football.services.poisson",
            "football.services.elo",
            "football.services.dixon_coles",
            "football.services.online_strength",
            "predictions.services.dataset",
            "content_engine.services.renders",
            "content_engine.services.publications",
            "openai",
            "ffmpeg",
            "telegram",
            "boto",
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
