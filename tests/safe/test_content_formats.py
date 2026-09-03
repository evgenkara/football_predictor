from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from content_engine.audio.narration import _stat_spoken_text, build_narration_plan
from content_engine.audio.captions import wrap_caption
from content_engine.formats import (
    ContentFormatDefinition,
    DuplicateContentFormat,
    UnsupportedContentFormat,
    get_content_format,
    registered_content_formats,
    register_content_format,
)
from content_engine.generation.generator import (
    _build_generated_content,
    generate_content_from_opportunity,
)
from content_engine.formats.settlement import settle_selection
from content_engine.models import ContentItem
from content_engine.opportunities.models import (
    OpportunityContentType,
    build_content_key_preview,
)
from content_engine.opportunities.selector import select_content_opportunities
from content_engine.rendering.frames import comparison_bar_widths
from content_engine.rendering.models import RenderStatMetric, SceneType
from content_engine.rendering.presentation import RenderPresentationContext
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import RenderInputError, validate_content_item
from football.models import Match, Season, Team, Tournament
from football.services.recent_form import recent_form_for_match, recent_form_for_targets
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


class FormatRegistryTests(SimpleTestCase):
    def test_required_formats_are_registered(self):
        self.assertEqual(
            set(registered_content_formats()),
            {
                "prediction_of_day",
                "match_preview",
                "stat_battle",
                "post_match_recap",
                "weekend_radar",
                "round_in_60",
            },
        )

    def test_prediction_of_day_maps_to_regression_definition(self):
        definition = get_content_format("prediction_of_day")
        self.assertEqual(definition.display_name, "Prediction of the Day")
        self.assertEqual(definition.lifecycle, "pre_match")

    def test_unsupported_format_is_controlled(self):
        with self.assertRaises(UnsupportedContentFormat):
            get_content_format("top_predictions")

    def test_duplicate_registration_is_rejected(self):
        definition = get_content_format("match_preview")
        with self.assertRaises(DuplicateContentFormat):
            register_content_format(definition)

    def test_definition_rejects_invalid_lifecycle(self):
        handler = lambda *args, **kwargs: None
        with self.assertRaises(ValueError):
            ContentFormatDefinition("x", "X", "during_match", handler, handler, handler)

    def test_unequal_stat_narration_is_compact_and_factual(self):
        cases = (
            ("points_per_match", "Points per match", 2.0, 1.4, "number", "North City average 2 points per match, South United 1.4."),
            ("goals_scored_per_match", "Goals scored per match", 1.6, 1.4, "number", "North City score 1.6 per match, South United 1.4."),
            ("goals_conceded_per_match", "Goals conceded per match", 0.8, 1.0, "number", "North City concede 0.8 per match, South United 1."),
            ("win_rate", "Win rate", 60.0, 40.0, "percent", "North City win rate is 60 percent, South United 40."),
        )
        for key, label, home, away, unit, expected in cases:
            metric = RenderStatMetric(key, label, home, away, unit)
            with self.subTest(metric=key):
                self.assertEqual(
                    _stat_spoken_text(metric, "North City", "South United"),
                    expected,
                )


class SingleMatchFormatFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.kickoff = datetime(2026, 9, 3, 18, 0, tzinfo=timezone.utc)
        cls.home = Team.objects.create(name="North City")
        cls.away = Team.objects.create(name="South United")
        cls.opponents = [Team.objects.create(name=f"History Team {index}") for index in range(12)]
        cls.tournament = Tournament.objects.create(name="Demo League", country_code="GB")
        cls.season = Season.objects.create(tournament=cls.tournament, name="2026/27")

    def create_target(self, *, status="scheduled", home_score=None, away_score=None, kickoff=None):
        return Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=kickoff or self.kickoff,
            status=status,
            home_score=home_score,
            away_score=away_score,
        )

    def create_history(self, team, *, count=5, future=False, unfinished=False):
        scorelines = ((2, 0), (1, 1), (0, 1), (3, 1), (1, 0))
        rows = []
        for index in range(count):
            kickoff = self.kickoff - timedelta(days=index + 1)
            if future and index == 0:
                kickoff = self.kickoff + timedelta(hours=2)
            home_side = index % 2 == 0
            goals_for, goals_against = scorelines[index % len(scorelines)]
            rows.append(
                Match.objects.create(
                    home_team=team if home_side else self.opponents[index],
                    away_team=self.opponents[index] if home_side else team,
                    tournament=self.tournament,
                    season=self.season,
                    start_timestamp=kickoff,
                    status="scheduled" if unfinished and index == 0 else "finished",
                    home_score=goals_for if home_side else goals_against,
                    away_score=goals_against if home_side else goals_for,
                )
            )
        return rows

    def create_snapshot(self, match, *, generated_after=False, publish=True, markets=None):
        generated_at = match.start_timestamp + timedelta(minutes=1) if generated_after else match.start_timestamp - timedelta(hours=2)
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"fc007a:{match.pk}:{generated_at.isoformat()}",
            model_name="fc007a_test",
            model_version="1.0",
            feature_version="test.v1",
            generated_at=generated_at,
            data_cutoff_at=match.start_timestamp - timedelta(hours=3),
            code_revision="fc007a-test",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets=markets or {
                "match_result": {"home": 0.52, "draw": 0.25, "away": 0.23},
                "both_teams_to_score": {"yes": 0.68, "no": 0.32},
                "total_goals": {"3.5": {"over": 0.61, "under": 0.39}},
            },
        )
        if publish:
            publish_prediction_snapshot(snapshot)
        return snapshot


class RecentFormSafetyTests(SingleMatchFormatFixtureMixin, TestCase):
    def test_only_latest_five_finished_matches_before_kickoff_are_used(self):
        target = self.create_target()
        home_rows = self.create_history(self.home, count=6)
        away_rows = self.create_history(self.away, count=6)
        future = Match.objects.create(
            home_team=self.home,
            away_team=self.opponents[10],
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.kickoff + timedelta(hours=1),
            status="finished",
            home_score=9,
            away_score=0,
        )
        unfinished = Match.objects.create(
            home_team=self.away,
            away_team=self.opponents[11],
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.kickoff - timedelta(hours=1),
            status="scheduled",
            home_score=8,
            away_score=0,
        )
        form = recent_form_for_match(target)
        home_ids = [item.match_id for item in form.home.matches]
        away_ids = [item.match_id for item in form.away.matches]
        self.assertEqual(len(home_ids), 5)
        self.assertEqual(len(away_ids), 5)
        self.assertNotIn(target.pk, home_ids + away_ids)
        self.assertNotIn(future.pk, home_ids)
        self.assertNotIn(unfinished.pk, away_ids)
        self.assertNotIn(home_rows[-1].pk, home_ids)
        self.assertNotIn(away_rows[-1].pk, away_ids)

    def test_minimum_three_is_enforced_and_no_division_by_zero_occurs(self):
        target = self.create_target()
        self.create_history(self.home, count=2)
        self.create_history(self.away, count=5)
        self.assertIsNone(recent_form_for_match(target))

    def test_metrics_and_rounding_are_deterministic(self):
        target = self.create_target()
        self.create_history(self.home)
        self.create_history(self.away)
        first = recent_form_for_match(target)
        second = recent_form_for_match(target)
        self.assertEqual(first, second)
        self.assertEqual(first.home.points_per_match, 2.0)
        self.assertEqual(first.home.goals_scored_per_match, 1.4)
        self.assertEqual(first.home.goals_conceded_per_match, 0.6)
        self.assertEqual(first.home.win_rate, 60.0)

    def test_multiple_targets_use_one_history_query(self):
        first = self.create_target()
        second = self.create_target(kickoff=self.kickoff + timedelta(days=1))
        self.create_history(self.home)
        self.create_history(self.away)
        with CaptureQueriesContext(connection) as queries:
            result = recent_form_for_targets((first, second))
        self.assertEqual(set(result), {first.pk, second.pk})
        self.assertEqual(len(queries), 1)


class SettlementTests(SimpleTestCase):
    def test_match_result_correct_and_incorrect(self):
        self.assertTrue(settle_selection(market="match_result", selection="home", line=None, home_score=2, away_score=1))
        self.assertFalse(settle_selection(market="match_result", selection="draw", line=None, home_score=2, away_score=1))
        self.assertTrue(settle_selection(market="match_result", selection="draw", line=None, home_score=1, away_score=1))

    def test_btts_settlement(self):
        self.assertTrue(settle_selection(market="both_teams_to_score", selection="yes", line=None, home_score=2, away_score=1))
        self.assertTrue(settle_selection(market="both_teams_to_score", selection="no", line=None, home_score=2, away_score=0))

    def test_half_goal_total_settlement(self):
        self.assertTrue(settle_selection(market="total_goals", selection="under", line="3.5", home_score=2, away_score=1))
        self.assertFalse(settle_selection(market="total_goals", selection="over", line="3.5", home_score=2, away_score=1))

    def test_integer_asian_total_is_rejected(self):
        with self.assertRaises(ValueError):
            settle_selection(market="total_goals", selection="over", line="3.0", home_score=2, away_score=1)


class FormatOpportunityAndGenerationTests(SingleMatchFormatFixtureMixin, TestCase):
    def test_stat_battle_candidate_selection_has_bounded_query_count(self):
        first = self.create_target()
        second = self.create_target(kickoff=self.kickoff + timedelta(days=1))
        self.create_history(self.home)
        self.create_history(self.away)
        with CaptureQueriesContext(connection) as queries:
            opportunities = select_content_opportunities(
                start_at=self.kickoff - timedelta(hours=1),
                end_at=self.kickoff + timedelta(days=1, hours=1),
                now=self.kickoff - timedelta(hours=2),
                match_queryset=Match.objects.filter(pk__in=(first.pk, second.pk)),
                content_types=(OpportunityContentType.STAT_BATTLE,),
            )
        self.assertEqual({item.match_id for item in opportunities}, {first.pk, second.pk})
        self.assertLessEqual(len(queries), 3)

    def test_stat_battle_opportunity_generation_key_payload_and_determinism(self):
        target = self.create_target()
        self.create_history(self.home)
        self.create_history(self.away)
        kwargs = dict(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=self.kickoff - timedelta(hours=2),
            content_types=(OpportunityContentType.STAT_BATTLE,),
        )
        first = select_content_opportunities(**kwargs)
        second = select_content_opportunities(**kwargs)
        self.assertEqual(first, second)
        opportunity = first[0]
        self.assertIsNone(opportunity.prediction_snapshot_id)
        self.assertEqual(build_content_key_preview(opportunity), f"stat-battle:{target.pk}:last5:v1")
        generated = generate_content_from_opportunity(opportunity, now=kwargs["now"]).content_item
        self.assertEqual(generated.structured_payload["stat_battle"]["window"], 5)
        self.assertEqual(len(generated.structured_payload["stat_battle"]["metrics"]), 4)

    def test_stat_battle_ineligible_with_insufficient_history(self):
        self.create_target()
        self.create_history(self.home, count=2)
        self.create_history(self.away)
        opportunities = select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=self.kickoff - timedelta(hours=2),
            content_types=(OpportunityContentType.STAT_BATTLE,),
        )
        self.assertEqual(opportunities, ())

    def post_opportunity(self, match, *, now=None):
        now = now or self.kickoff + timedelta(hours=4)
        return select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=now,
            content_types=(OpportunityContentType.POST_MATCH_REVIEW,),
        )

    def test_post_match_requires_finished_score_official_pre_kickoff_snapshot(self):
        unfinished = self.create_target(status="scheduled", home_score=2, away_score=1)
        self.create_snapshot(unfinished)
        self.assertEqual(self.post_opportunity(unfinished), ())
        unfinished.status = "finished"
        unfinished.home_score = None
        unfinished.save()
        self.assertEqual(self.post_opportunity(unfinished), ())

    def test_post_match_missing_publication_and_late_snapshot_are_rejected(self):
        missing = self.create_target(status="finished", home_score=2, away_score=1)
        self.create_snapshot(missing, publish=False)
        self.assertEqual(self.post_opportunity(missing), ())
        late = self.create_target(status="finished", home_score=2, away_score=1, kickoff=self.kickoff + timedelta(minutes=10))
        self.create_snapshot(late, generated_after=True)
        opportunities = select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=self.kickoff + timedelta(hours=4),
            content_types=(OpportunityContentType.POST_MATCH_REVIEW,),
        )
        self.assertEqual(opportunities, ())

    def test_post_match_pins_exact_snapshot_and_keeps_pre_match_probabilities(self):
        match = self.create_target(status="finished", home_score=2, away_score=1)
        snapshot = self.create_snapshot(match)
        opportunity = self.post_opportunity(match)[0]
        item = generate_content_from_opportunity(
            opportunity, now=self.kickoff + timedelta(hours=4)
        ).content_item
        self.assertEqual(item.prediction_snapshot_id, snapshot.pk)
        self.assertEqual(build_content_key_preview(opportunity), f"post-match-review:{match.pk}:{snapshot.pk}")
        reviewed = item.structured_payload["post_match_review"]["reviewed_signals"]
        self.assertEqual([entry["probability"] for entry in reviewed], [0.68, 0.52, 0.61])
        self.assertEqual(
            [entry["outcome_status"] for entry in reviewed],
            ["correct", "correct", "incorrect"],
        )

    def test_reviewed_signal_selection_is_result_independent(self):
        match = self.create_target(status="finished", home_score=2, away_score=1)
        snapshot = self.create_snapshot(match)
        first = _build_generated_content(
            match, OpportunityContentType.POST_MATCH_REVIEW, snapshot
        ).format_payload["post_match_review"]["reviewed_signals"]
        match.home_score, match.away_score = 0, 2
        second = _build_generated_content(
            match, OpportunityContentType.POST_MATCH_REVIEW, snapshot
        ).format_payload["post_match_review"]["reviewed_signals"]
        identity = lambda rows: [(row["market"], row["label"], row["probability"]) for row in rows]
        self.assertEqual(identity(first), identity(second))
        self.assertNotEqual(
            [row["outcome_status"] for row in first],
            [row["outcome_status"] for row in second],
        )


class FormatRenderAndNarrationTests(SingleMatchFormatFixtureMixin, TestCase):
    def validate(self, item):
        content = validate_content_item(
            item,
            allowed_statuses=(ContentItem.Status.READY, ContentItem.Status.RENDERED),
            presentation_context=RenderPresentationContext("UTC"),
        )
        return content, build_timeline(content)

    def test_match_preview_scene_and_narration_dispatch(self):
        match = self.create_target()
        snapshot = self.create_snapshot(match)
        opportunity = select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=self.kickoff - timedelta(hours=2),
            content_types=(OpportunityContentType.MATCH_PREVIEW,),
        )[0]
        item = generate_content_from_opportunity(opportunity, now=self.kickoff - timedelta(hours=2)).content_item
        content, timeline = self.validate(item)
        self.assertEqual(
            [scene.scene_type for scene in timeline.scenes],
            [SceneType.BRAND_INTRO, SceneType.MATCH_TITLE, SceneType.MATCH_CONTEXT, SceneType.PRIMARY_SIGNAL, SceneType.CTA],
        )
        plan = build_narration_plan(item, content, timeline)
        self.assertEqual([cue.key for cue in plan.cues], ["match", "context", "preview-signal", "cta"])
        self.assertTrue(all(cue.start_ms >= next(scene.start_ms for scene in timeline.scenes if scene.key == cue.scene_key) for cue in plan.cues))
        self.assertTrue(all(wrap_caption(cue.caption_text) for cue in plan.cues))

    def test_stat_battle_typed_scenes_and_narration_are_deterministic(self):
        self.create_target()
        self.create_history(self.home)
        self.create_history(self.away)
        now = self.kickoff - timedelta(hours=2)
        opportunity = select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=now,
            content_types=(OpportunityContentType.STAT_BATTLE,),
        )[0]
        item = generate_content_from_opportunity(opportunity, now=now).content_item
        content, timeline = self.validate(item)
        stat_scenes = [scene for scene in timeline.scenes if scene.scene_type == SceneType.STAT_COMPARISON]
        self.assertEqual(len(stat_scenes), 4)
        self.assertEqual(stat_scenes[2].metric_key, "goals_conceded_per_match")
        self.assertTrue(stat_scenes[2].lower_is_better)
        self.assertEqual(build_timeline(content), timeline)
        first = build_narration_plan(item, content, timeline)
        second = build_narration_plan(item, content, timeline)
        self.assertEqual(first, second)
        self.assertEqual(len(first.cues), 6)
        stat_cues = first.cues[1:5]
        self.assertTrue(all(": both " in cue.text for cue in stat_cues))
        self.assertTrue(all("North City" in cue.caption_text for cue in stat_cues))
        self.assertTrue(all("South United" in cue.caption_text for cue in stat_cues))
        for cue in first.cues:
            with self.subTest(cue=cue.key, caption=cue.caption_text):
                self.assertTrue(wrap_caption(cue.caption_text))

    def test_post_match_final_score_review_status_and_narration(self):
        match = self.create_target(status="finished", home_score=2, away_score=1)
        self.create_snapshot(match)
        now = self.kickoff + timedelta(hours=4)
        opportunity = select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=now,
            content_types=(OpportunityContentType.POST_MATCH_REVIEW,),
        )[0]
        item = generate_content_from_opportunity(opportunity, now=now).content_item
        content, timeline = self.validate(item)
        self.assertEqual(timeline.scenes[1].scene_type, SceneType.FINAL_SCORE)
        self.assertEqual((timeline.scenes[1].home_score, timeline.scenes[1].away_score), (2, 1))
        reviews = [scene for scene in timeline.scenes if scene.scene_type == SceneType.REVIEW_SIGNAL]
        self.assertEqual([scene.outcome_status for scene in reviews], ["correct", "correct", "incorrect"])
        plan = build_narration_plan(item, content, timeline)
        self.assertEqual(plan.cues[0].key, "final-score")
        self.assertIn("Incorrect", plan.cues[3].caption_text)
        self.assertTrue(all(wrap_caption(cue.caption_text) for cue in plan.cues))
        tampered = deepcopy(item.structured_payload)
        tampered["post_match_review"]["reviewed_signals"][0]["outcome_status"] = "incorrect"
        item.structured_payload = tampered
        with self.assertRaises(RenderInputError):
            validate_content_item(item)

    def test_stat_validator_rejects_temporal_leakage_and_nonfinite_values(self):
        self.create_target()
        self.create_history(self.home)
        self.create_history(self.away)
        now = self.kickoff - timedelta(hours=2)
        opportunity = select_content_opportunities(
            start_at=self.kickoff - timedelta(hours=1),
            end_at=self.kickoff + timedelta(hours=1),
            now=now,
            content_types=(OpportunityContentType.STAT_BATTLE,),
        )[0]
        item = generate_content_from_opportunity(opportunity, now=now).content_item
        leaked = deepcopy(item.structured_payload)
        leaked["stat_battle"]["history"]["home"][0]["kickoff_at"] = leaked["match"]["kickoff_at"]
        item.structured_payload = leaked
        with self.assertRaises(RenderInputError):
            validate_content_item(item)
        invalid = deepcopy(leaked)
        invalid["stat_battle"]["history"]["home"][0]["kickoff_at"] = "2026-09-01T18:00:00Z"
        invalid["stat_battle"]["metrics"][0]["home"] = float("nan")
        item.structured_payload = invalid
        with self.assertRaises(RenderInputError):
            validate_content_item(item)

    def test_stat_bars_are_descriptive_and_bounded(self):
        self.assertEqual(comparison_bar_widths(2.2, 1.1, 300), (300, 150))
        self.assertEqual(comparison_bar_widths(0.0, 0.0, 300), (0, 0))
        with self.assertRaises(ValueError):
            comparison_bar_widths(float("inf"), 1.0, 300)
